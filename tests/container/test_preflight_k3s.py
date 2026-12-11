"""Exercise the preflight of ``infra.k3s.k3s``: every refusal happens before the node changes.

The controller (pytest) runs ``infra.k3s.k3s --tags preflight`` (preflight entry point
``k3s``: flannel backend, downgrade, firewall CIDRs, head and cluster identity) against the
node container; a second container is the inventory host ``head``. The firewall CIDR cases
first apply part of ``infra.k3s.host`` to load a real managed firewall. Shared helpers come
from ``test_preflight.py``. Run with ``pytest tests/container/test_preflight_k3s.py``.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from subprocess import CompletedProcess
from typing import Any

import pytest

# Pytest puts the test directory on sys.path; pylint does not know about it.
from conftest import SystemdHost, playbook_vars, run_playbook  # pylint: disable=import-error
from test_preflight import (  # pylint: disable=import-error
    CA_A,
    K3S,
    MARKER,
    arranged,
    assert_accepted,
    assert_refused,
    preflight,
    write,
)

pytestmark = pytest.mark.container

CA_B = "-----BEGIN CERTIFICATE-----\nQkJC\n-----END CERTIFICATE-----\n"
TOKEN = "K10secret-token-marker::server:secret-token-marker"
DEAD_HEAD = {
    "ansible_host": "127.0.0.1",
    "ansible_port": 1,
    "ansible_user": "root",
    "ansible_ssh_common_args": "-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null",
}
K3S_VERSION = "v1.33.0+k3s1"
FIREWALL_CLEANUP = (
    "systemctl disable --now k3s-bootstrap-firewall.service; "
    "rm -f /etc/systemd/system/k3s-bootstrap-firewall.service /etc/k3s-bootstrap/firewall.nft; "
    "systemctl daemon-reload; nft delete table inet k3s_bootstrap; true"
)


def head_state(head: SystemdHost, ca: str | None, token: bool) -> AbstractContextManager[None]:
    """Arrange the head container: a cluster CA and/or a server token file."""
    setup = "true"
    if ca is not None:
        setup += f" && {write(f'{K3S}/server/tls/server-ca.crt', ca)}"
    if token:
        setup += f" && {write(f'{K3S}/server/token', TOKEN)}"
    return arranged(head.host, setup, "rm -rf /var/lib/rancher")


def k3s_preflight(
    node: SystemdHost, head: SystemdHost | dict[str, Any] | None = None, **overrides: Any
) -> CompletedProcess:
    """Run only the preflight play (and the always-on Inputs play) of ``infra.k3s.k3s``."""
    return run_playbook(
        node,
        playbook_vars(k3s_version=K3S_VERSION, **overrides),
        head=head,
        playbook="infra.k3s.k3s",
        extra_args=("--tags", "preflight"),
    )


def test_managed_agent_without_marker_keeps_its_cluster_identity(
    systemd_host: SystemdHost, head_host: SystemdHost
) -> None:
    """Existing agent CA data must override the managed-unit first-install shortcut.

    Regression: a managed agent unit without a marker skipped the head identity check.
    Code: roles/preflight/tasks/k3s_state.yml (unfinished first-install recognition)
    Assertion: the different head CA is refused before any change.
    """
    unit = "/etc/systemd/system/k3s-agent.service"
    body = "# Managed by k3s-bootstrap\n[Service]\nExecStart=/usr/local/bin/k3s agent\n"
    setup = f"rm -f {MARKER} && {write(unit, body)}"
    setup += f" && {write(f'{K3S}/agent/server-ca.crt', CA_B)}"
    with (
        head_state(head_host, CA_A, True),
        arranged(systemd_host.host, setup, f"rm -f {unit}; rm -rf /var/lib/rancher"),
    ):
        result = k3s_preflight(systemd_host, head=head_host, node_type="agent")

    assert_refused(result, "belongs to a different cluster")


@pytest.mark.parametrize(
    ("files", "caller", "refused"),
    [
        ((), {}, True),
        ((("config.yaml", "write-kubeconfig-mode: '0640'\n"),), {}, True),
        (
            (("config.yaml", "write-kubeconfig-mode: '0640'\n"),),
            {"flannel-backend": "vxlan"},
            False,
        ),
        (
            (("config.yaml", "write-kubeconfig-mode: '0640'\n"),),
            {"flannel-backend": "wireguard-native"},
            False,
        ),
        ((("config.yaml", "flannel-backend: wireguard-native\n"),), {}, False),
        (
            (
                ("config.yaml", "flannel-backend: vxlan\n"),
                ("config.yaml.d/10-switch.yaml", "flannel-backend: wireguard-native\n"),
            ),
            {},
            False,
        ),
    ],
    ids=[
        "no-config-file",
        "no-key",
        "keep-vxlan",
        "switch-deliberately",
        "already-wireguard-native",
        "fragment-wins",
    ],
)
def test_installed_server_flannel_backend_is_never_switched_silently(
    systemd_host: SystemdHost,
    files: tuple[tuple[str, str], ...],
    caller: dict[str, Any],
    refused: bool,
) -> None:
    """Verify an installed server without an explicit flannel-backend is refused, not switched.

    Validates: the module default for servers is wireguard-native, and converging an
        installed server that runs another backend (an absent key is flannel's vxlan
        default) must stay an explicit caller decision: a silent switch partitions a
        multi-node cluster, because nodes on different backends cannot talk and the old
        flannel.1 routes persist until a reboot.
    Code: roles/preflight/tasks/k3s.yml ("Refuse a silent flannel backend switch
        on an installed server")

    Assertion: with no flannel-backend in k3s_config and the node not on
        wireguard-native, preflight refuses naming the current backend, the module
        default and the fix, changing nothing; a caller that sets the key (either
        backend) is accepted, and so is a node already on wireguard-native. A
        config.yaml.d fragment sorted after config.yaml decides the backend in force
        (k3s merges with the last value winning).

    Method:
    1. Arrange: an installed etcd server whose k3s config files are ``files``.
    2. Act: run preflight with ``caller`` as k3s_config.
    3. Assert: the refusal or the acceptance, with the node unchanged.
    """
    setup = f"mkdir -p {K3S}/server/db/etcd"
    for name, body in files:
        setup += f" && {write(f'/etc/rancher/k3s/{name}', body)}"
    with arranged(systemd_host.host, setup, "rm -rf /var/lib/rancher /etc/rancher/k3s"):
        result = k3s_preflight(systemd_host, k3s_config=caller)

    if refused:
        assert_refused(result, "runs flannel backend 'vxlan'")
        assert 'flannel-backend = "wireguard-native"' in result.stdout + result.stderr
    else:
        assert_accepted(result)


def test_agent_is_never_refused_over_the_flannel_backend(
    systemd_host: SystemdHost, head_host: SystemdHost
) -> None:
    """Verify the flannel backend guard never fires for an agent: no flannel options.

    Validates: flannel options are server-only and agents follow their servers, so an
        agent's configuration must not be judged by the server backend guard.
    Code: roles/preflight/tasks/k3s.yml ("Refuse a silent flannel backend switch
        on an installed server")

    Assertion: an installed agent whose config.yaml sets flannel-backend: vxlan, with no
        k3s_config key, passes preflight unchanged (a server in the same arrangement is
        refused by the test above).
    """
    config = "/etc/rancher/k3s/config.yaml"
    with (
        head_state(head_host, CA_A, True),
        arranged(
            systemd_host.host,
            f"mkdir -p {K3S}/agent && {write(f'{K3S}/agent/server-ca.crt', CA_A)}"
            f" && {write(config, 'flannel-backend: vxlan\n')}",
            "rm -rf /var/lib/rancher /etc/rancher/k3s",
        ),
    ):
        result = k3s_preflight(systemd_host, head=head_host, node_type="agent")

    assert_accepted(result)


@pytest.mark.parametrize(
    ("installed", "message"),
    [("v1.40.0+k3s1", "would downgrade"), ("not a version", "Cannot parse")],
    ids=["downgrade", "unparsable"],
)
def test_rejects_downgrade_and_unreadable_version(
    systemd_host: SystemdHost, installed: str, message: str
) -> None:
    """Verify an older pin or an unreadable installed version is refused before any change.

    Validates: FR-003 (downgrade is refused, never decided blind).
    Code: roles/preflight/tasks/k3s.yml ("Reject a k3s downgrade")

    Method: an etcd layout (a known class) with a stand-in ``k3s`` that prints
        ``installed``; k3s_config pins the flannel backend so the installed-server
        guard stays out of the way and only the version check can refuse.
    """
    script = f"#!/bin/sh\necho 'k3s version {installed} (abc)'\n"
    with arranged(
        systemd_host.host,
        f"mkdir -p {K3S}/server/db/etcd && {write('/usr/local/bin/k3s', script)} "
        "&& chmod 755 /usr/local/bin/k3s",
        "rm -rf /var/lib/rancher /usr/local/bin/k3s",
    ):
        result = k3s_preflight(systemd_host, k3s_config={"flannel-backend": "vxlan"})

    assert_refused(result, message)


def test_head_must_be_reachable(systemd_host: SystemdHost) -> None:
    """Verify an unreachable head fails the run before any change.

    Validates: FR-034 (the head must be reachable).
    Code: roles/preflight/tasks/head.yml ("Require a reachable head")
    """
    result = k3s_preflight(systemd_host, head=DEAD_HEAD, node_type="server")

    assert_refused(result, "is unreachable over SSH")


@pytest.mark.parametrize(
    ("ca", "token"),
    [(CA_A, False), (None, True)],
    ids=["no-token-file", "no-ca"],
)
def test_head_must_be_an_initialised_server(
    systemd_host: SystemdHost, head_host: SystemdHost, ca: str | None, token: bool
) -> None:
    """Verify a head without the cluster CA or without the server token file is refused.

    Validates: FR-034 (the head is initialised as a server; an agent has neither file).
    Code: roles/preflight/tasks/head.yml ("Require an initialised k3s server as the head")

    Assertion: the refusal names the missing initialisation, changes nothing and never prints
    the token the head holds. A head with neither file fails both conditions of the same
    assert, so each condition is tried alone.
    """
    with head_state(head_host, ca, token):
        result = k3s_preflight(systemd_host, head=head_host, node_type="agent")

    assert_refused(result, "is not an initialised k3s server")
    assert "secret-token-marker" not in result.stdout + result.stderr


def test_first_join_checks_only_the_head(systemd_host: SystemdHost, head_host: SystemdHost) -> None:
    """Verify a bare agent passes against a valid head (the CA is compared only when installed).

    Validates: FR-034. The head is the other container: the CA exists on it alone, so the
        run fails if the head resolved to the node. A server differs only in the path of
        the local CA, which a first join does not have.
    Code: roles/preflight/tasks/head.yml
    """
    with head_state(head_host, CA_A, True):
        result = k3s_preflight(systemd_host, head=head_host, node_type="agent")

    assert_accepted(result)
    assert "secret-token-marker" not in result.stdout + result.stderr


@pytest.mark.parametrize(
    ("node_type", "local_ca", "refusal"),
    [
        ("server", CA_A, None),
        ("server", CA_B, "belongs to a different cluster"),
        ("agent", CA_B, "belongs to a different cluster"),
        ("server", None, "Cannot verify the cluster identity"),
    ],
    ids=["match-server", "mismatch-server", "mismatch-agent", "missing-server"],
)
def test_installed_node_ca_is_compared_with_the_head(
    systemd_host: SystemdHost,
    head_host: SystemdHost,
    node_type: str,
    local_ca: str | None,
    refusal: str | None,
) -> None:
    """Verify an installed node must hold the same cluster CA as its head.

    Validates: FR-034 (identity through the head), replacing the unauthenticated /cacerts probe.
    Code: roles/preflight/tasks/head.yml ("Reject a head from a different cluster")

    Assertion: equal CA passes; a different CA and a missing local CA are refused (fail closed);
    every case leaves the node untouched. The server cases read the CA under ``server/tls``
    and the agent case the one under ``agent/``, so both paths are exercised.
    """
    # A server holds the CA under server/tls, an agent under agent/ (its own data directory).
    ca_path, layout = (
        (f"{K3S}/server/tls/server-ca.crt", f"{K3S}/server/db/etcd")
        if node_type == "server"
        else (f"{K3S}/agent/server-ca.crt", f"{K3S}/agent")
    )
    setup = f"mkdir -p {layout}" + (f" && {write(ca_path, local_ca)}" if local_ca else "")
    with (
        head_state(head_host, CA_A, True),
        arranged(systemd_host.host, setup, "rm -rf /var/lib/rancher"),
    ):
        # The flannel key keeps the installed-server backend guard out of the way.
        result = k3s_preflight(
            systemd_host,
            head=head_host,
            node_type=node_type,
            k3s_config={"flannel-backend": "vxlan"},
        )

    if refusal is None:
        assert_accepted(result)
    else:
        assert_refused(result, refusal)


CIDR_CASES: dict[str, tuple[dict[str, Any], dict[str, Any], str | None]] = {
    # case: (host step overrides, k3s step overrides, CIDR named by the refusal or None)
    "accepts_custom_cidrs_listed_in_cluster_cidrs": (
        {"cluster_cidrs": ["10.44.0.0/16", "10.45.0.0/16"]},
        {"k3s_config": {"cluster-cidr": "10.44.0.0/16", "service-cidr": "10.45.0.0/16"}},
        None,
    ),
    "accepts_dual_stack_cidr_string_and_list": (
        {"cluster_cidrs": ["10.44.0.0/16", "fd00:44::/56", "10.45.0.0/16"]},
        {
            "k3s_config": {
                "cluster-cidr": "10.44.0.0/16,fd00:44::/56",
                "service-cidr": ["10.45.0.0/16"],
            }
        },
        None,
    ),
    "accepts_unlisted_custom_cidr_when_firewall_off": (
        {"firewall_mode": "off"},
        {"k3s_config": {"cluster-cidr": "10.44.0.0/16"}},
        None,
    ),
    "rejects_cluster_cidr_missing_from_cluster_cidrs": (
        {},
        {"k3s_config": {"cluster-cidr": "10.44.0.0/16"}},
        "10.44.0.0/16",
    ),
    "rejects_service_cidr_missing_from_cluster_cidrs": (
        {},
        {"k3s_config": {"service-cidr": ["10.45.0.0/16"]}},
        "10.45.0.0/16",
    ),
    "rejects_dual_stack_cidr_with_one_unlisted": (
        {"cluster_cidrs": ["10.44.0.0/16"]},
        {"k3s_config": {"cluster-cidr": "10.44.0.0/16,fd00:44::/56"}},
        "fd00:44::/56",
    ),
    "rejects_unlisted_custom_cidr_on_agent": (
        {"node_type": "agent"},
        {"node_type": "agent", "k3s_config": {"cluster-cidr": "10.44.0.0/16"}},
        "10.44.0.0/16",
    ),
    "accepts_custom_cidr_covered_by_node_trusted_cidrs_only": (
        {"node_trusted_cidrs": ["192.0.2.0/24", "10.44.0.0/16"]},
        {"k3s_config": {"cluster-cidr": "10.44.0.0/16"}},
        None,
    ),
    "accepts_append_form_cidrs_listed_in_cluster_cidrs": (
        {"cluster_cidrs": ["10.44.0.0/16", "fd00:44::/56", "10.45.0.0/16"]},
        {
            "k3s_config": {
                "cluster-cidr+": "10.44.0.0/16,fd00:44::/56",
                "service-cidr+": ["10.45.0.0/16"],
            }
        },
        None,
    ),
    "rejects_cluster_cidr_append_form_missing_from_cluster_cidrs": (
        {},
        {"k3s_config": {"cluster-cidr+": "10.44.0.0/16"}},
        "10.44.0.0/16",
    ),
    "rejects_service_cidr_append_form_missing_from_cluster_cidrs": (
        {},
        {"k3s_config": {"service-cidr+": ["10.45.0.0/16"]}},
        "10.45.0.0/16",
    ),
    "rejects_append_form_cidr_next_to_a_covered_plain_cidr": (
        {"cluster_cidrs": ["10.44.0.0/16"]},
        {"k3s_config": {"cluster-cidr": "10.44.0.0/16", "cluster-cidr+": "fd00:44::/56"}},
        "fd00:44::/56",
    ),
}


@pytest.mark.parametrize(
    ("host_overrides", "k3s_overrides", "refused_cidr"), CIDR_CASES.values(), ids=CIDR_CASES.keys()
)
def test_k3s_cidrs_against_the_managed_firewall(
    systemd_host: SystemdHost,
    head_host: SystemdHost,
    host_overrides: dict[str, Any],
    k3s_overrides: dict[str, Any],
    refused_cidr: str | None,
) -> None:
    """Verify k3s refuses pod or service CIDRs the managed firewall of the host step drops.

    Validates: Review Focus 2. ``cluster_cidrs`` (host step) and ``k3s_config``'s
        ``cluster-cidr``/``service-cidr`` (k3s step) are inputs of different playbooks, so the
        former plan-time cross-check reads the live firewall instead: every CIDR, from a comma
        string or a list, of the plain keys and of the append forms ``cluster-cidr+`` and
        ``service-cidr+`` (which k3s merges into the same options) must lie in what the live
        firewall trusts for cluster traffic: ``cluster_cidrs`` or ``node_trusted_cidrs`` (a CIDR
        covered by node trust alone is accepted, as the firewall trusts it the same); off mode
        (no table) checks nothing. A pod CIDR the firewall drops breaks kubelet and API traffic
        of pods.
    Code: roles/preflight/tasks/k3s.yml ("Refuse pod or service CIDRs the managed firewall
        drops")

    Assertion: the cases of the former plan-time runs of the same names: an unlisted CIDR is
    refused naming it and ``cluster_cidrs``, with nothing changed; listed CIDRs and off mode
    pass with nothing changed. The same holds for CIDRs given only through the append keys,
    including an uncovered append value next to a covered plain one.

    Method:
    1. Arrange: apply ``infra.k3s.host`` (tags preflight, access, firewall) with the host
       overrides, so the managed firewall holds the case's ``cluster_cidrs``.
    2. Act: ``infra.k3s.k3s --tags preflight`` with the case's ``k3s_config``.
    3. Assert: refusal naming the CIDR, or acceptance; the firewall is removed afterwards.
    """
    key = systemd_host.key_path.with_suffix(".pub").read_text().strip()
    access = {"ssh_user": "cidruser", "authorized_keys": [key]}
    head = head_host if k3s_overrides.get("node_type") == "agent" else None
    with arranged(systemd_host.host, "true", FIREWALL_CLEANUP):
        applied = run_playbook(
            systemd_host,
            playbook_vars(**access, **host_overrides),
            extra_args=("--tags", "preflight,access,firewall"),
        )
        assert applied.returncode == 0, applied.stdout + applied.stderr
        result = k3s_preflight(systemd_host, head=head, **access, **k3s_overrides)

    if refused_cidr is None:
        assert_accepted(result)
    else:
        assert_refused(result, refused_cidr)
        assert "cluster_cidrs" in result.stdout, result.stdout


MANIFESTS = f"{K3S}/server/manifests"
ADDON_MANIFEST = write(f"{MANIFESTS}/kube-vip.yaml", "kind: DaemonSet\n")
ADDON_LAYOUTS: dict[str, tuple[str, bool]] = {
    # case: (arrange shell, refused as an unknown k3s layout)
    "addon_manifest_only": (ADDON_MANIFEST, False),
    "addon_manifest_and_tls": (f"{ADDON_MANIFEST} && mkdir -p {K3S}/server/tls", True),
    "addon_manifest_and_token": (f"{ADDON_MANIFEST} && {write(f'{K3S}/server/token', 'x')}", True),
    "manifests_subdirectory": (f"{ADDON_MANIFEST} && mkdir -p {MANIFESTS}/extra", True),
    "manifests_symlink": (f"{ADDON_MANIFEST} && ln -s /etc/hostname {MANIFESTS}/link.yaml", True),
    "manifests_directory_symlink": (
        f"mkdir -p /srv/k3sb-manifests {K3S}/server && ln -s /srv/k3sb-manifests {MANIFESTS}",
        True,
    ),
}


@pytest.mark.parametrize(("setup", "refused"), ADDON_LAYOUTS.values(), ids=ADDON_LAYOUTS.keys())
def test_addon_manifests_alone_are_not_a_k3s_install(
    systemd_host: SystemdHost, setup: str, refused: bool
) -> None:
    """Verify an addon's manifest before k3s keeps a pristine node installable.

    Regression: ``infra.k3s.kube_vip`` writes ``server/manifests/kube-vip.yaml`` before k3s
        exists; preflight counted any ``server`` directory as k3s server data, classified the
        node as an unknown layout and refused both the ``k3s`` step and a re-run of ``host``.
    Code: roles/preflight/tasks/k3s_state.yml ("Count an addon-only manifests directory as
        no k3s server data")

    Assertion: with only regular files under ``server/manifests`` both preflights pass with
    nothing changed; with anything else in ``server`` (``tls/``, a token) or anything but
    regular files in ``manifests`` (a subdirectory, a symlink, ``manifests`` itself a symlink)
    both refuse as an unknown layout, as before.

    Method:
    1. Arrange: the case's files on the pristine node container.
    2. Act: ``infra.k3s.k3s --tags preflight`` (initial) and ``infra.k3s.host --tags
       preflight``.
    3. Assert: acceptance, or the unknown-layout refusal, for both.
    """
    with arranged(systemd_host.host, setup, "rm -rf /var/lib/rancher /srv/k3sb-manifests"):
        results = [k3s_preflight(systemd_host), preflight(systemd_host)]

    for result in results:
        if refused:
            assert_refused(result, "layout is unknown")
        else:
            assert_accepted(result)
