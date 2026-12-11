"""Exercise the input guards of the ``infra.k3s`` playbooks with no reachable host.

The ``Inputs`` play (role ``inventory``, entry ``host`` or ``k3s``) validates every input of
its playbook before any host is reached: types and choices through the role's
``meta/argument_specs.yml``, everything else through asserts. Each case runs the
installed collection through ``tests/launch.py`` (the ansible-role launch) against one
unroutable node (TEST-NET-1) and reads the ``json`` stdout callback: a rejected input
fails in a task of ``Inputs`` and no later play reaches the node; an accepted input gets
past ``Inputs`` and the run first fails as ``unreachable`` in a later play. ``k3s`` cases
add a second unroutable inventory host, ``head``, outside ``--limit``. ``data_disk`` and
``kube_vip`` have no ``Inputs`` play: their role validates its inputs on the controller
before its first task that reads the node (``test_addon_inputs_*``).

The case names are those of the former plan-time ``tests/interface.tftest.hcl`` runs for
every input these playbooks own, with their values; the ``head`` cases now name an
inventory host instead of passing SSH coordinates. Not covered here, with their owners:

- Jinja delimiters, ``port``, blank ``host`` and key-path validation, ``host_key_check``
  and the inventory shape: ansible-role's interface tests (it builds the inventory). The
  former ``rejects_blank_head_*``/``rejects_head_port_*`` runs went with the ``head``
  coordinates into the inventory.
- The ``cluster-cidr``/``service-cidr`` cross-check with ``cluster_cidrs``: the two inputs
  live in different playbooks, so ``k3s`` checks the live firewall instead
  (tests/container/test_preflight_k3s.py::test_k3s_cidrs_against_the_managed_firewall).
- Outputs and ``passes_*`` runs (values reaching Ansible unchanged): the collection has no
  outputs, and ansible-role's ``test_vars_arrive_unchanged`` proves the extra-vars
  transport. ``phases.tftest.hcl`` tested the removed OpenTofu module only.

Run with ``.venv/bin/pytest tests/controller/test_input_guards.py``.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

# tests/ is on the pytest pythonpath (pyproject.toml); pylint does not know about it.
from launch import run_playbook  # pylint: disable=import-error

INPUTS_PLAY = "Inputs"
NODE: dict[str, Any] = {
    "ansible_host": "192.0.2.10",
    "ansible_port": 22,
    "ansible_user": "admin",
    "ansible_ssh_private_key_file": "/nonexistent/key",
    "ansible_host_key_checking": True,
    "ansible_ssh_common_args": "-o StrictHostKeyChecking=yes",
}
BASE_VARS: dict[str, Any] = {
    "node_type": "initial",
    "authorized_keys": [
        "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIexamplekeymaterialnotarealkey admin@example"
    ],
    "cluster_cidrs": ["10.42.0.0/16", "10.43.0.0/16"],
    # Peers for the joining node types; initial is also tried with an empty list below.
    "node_trusted_cidrs": ["192.0.2.0/24"],
    "connection_timeout": "1s",
}

REJECTED: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {
    # case: (extra-var overrides, inventory hostvar overrides)
    "rejects_node_type_bogus": ({"node_type": "bogus"}, {}),
    "rejects_root_ssh_user": ({}, {"ansible_user": "root"}),
    "rejects_blank_bootstrap_user": ({"bootstrap_user": " "}, {}),
    "rejects_empty_authorized_keys": ({"authorized_keys": []}, {}),
    "rejects_blank_authorized_key": (
        {"authorized_keys": ["ssh-ed25519 AAAA admin@example", " "]},
        {},
    ),
    "rejects_null_authorized_key": ({"authorized_keys": [None]}, {}),
    "rejects_invalid_extra_package_name": ({"extra_packages": ["jq", "foo bar"]}, {}),
    "rejects_unparsable_connection_timeout": ({"connection_timeout": "5 minutes"}, {}),
    "rejects_unknown_firewall_mode": ({"firewall_mode": "iptables"}, {}),
    "rejects_invalid_api_trusted_cidr": (
        {"api_trusted_cidrs": ["192.0.2.0/24", "not-a-cidr"]},
        {},
    ),
    # Python's ip_network parses these; v0.4.0 (OpenTofu cidrhost) refused them.
    "rejects_netmask_notation_cidr": ({"api_trusted_cidrs": ["192.0.2.0/255.255.255.0"]}, {}),
    "rejects_scoped_cidr": ({"api_trusted_cidrs": ["fe80::1%eth0/64"]}, {}),
    "rejects_invalid_cluster_cidr": ({"cluster_cidrs": ["10.42.0.0/33"]}, {}),
    "rejects_initial_managed_without_cluster_cidrs": ({"cluster_cidrs": []}, {}),
    "rejects_empty_cluster_cidrs_on_agent": ({"node_type": "agent", "cluster_cidrs": []}, {}),
    "rejects_invalid_node_trust": ({"node_trusted_cidrs": ["not-a-cidr"]}, {}),
    "rejects_null_node_trust_element": ({"node_trusted_cidrs": [None]}, {}),
    "rejects_server_managed_without_node_trust": (
        {"node_type": "server", "node_trusted_cidrs": []},
        {},
    ),
    "rejects_agent_managed_without_node_trust": (
        {"node_type": "agent", "node_trusted_cidrs": []},
        {},
    ),
    "rejects_missing_node_type": ({"node_type": None}, {}),
}
ACCEPTED: dict[str, dict[str, Any]] = {
    "accepts_valid_initial": {},
    "accepts_empty_cluster_cidrs_when_firewall_off": {"firewall_mode": "off", "cluster_cidrs": []},
    "accepts_mixed_ipv4_ipv6_cidr_lists": {
        "api_trusted_cidrs": ["192.0.2.0/24", "2001:db8::/32"],
        "cluster_cidrs": ["10.42.0.0/16", "fd00:42::/48"],
    },
    "accepts_initial_managed_without_node_trust": {"node_trusted_cidrs": []},
    "accepts_server_without_node_trust_when_firewall_off": {
        "node_type": "server",
        "firewall_mode": "off",
        "node_trusted_cidrs": [],
    },
    "node_trust_passes_both_families": {"node_trusted_cidrs": ["192.0.2.0/24", "2001:db8::/32"]},
}


K3S_BASE_VARS: dict[str, Any] = {
    "node_type": "initial",
    "k3s_version": "v1.33.0+k3s1",
    "connection_timeout": "1s",
}
HEAD: dict[str, Any] = NODE | {"ansible_host": "192.0.2.11"}
# A head that is the inventory host ``head`` (outside --limit).
WITH_HEAD: dict[str, Any] = {"node_type": "server", "head": "head"}

K3S_REJECTED: dict[str, tuple[dict[str, Any], str]] = {
    # case: (extra-var overrides, text the failure must contain)
    "rejects_server_without_head": ({"node_type": "server"}, "head"),
    "rejects_initial_with_head": ({"head": "head"}, "head"),
    "rejects_head_not_in_inventory": (WITH_HEAD | {"head": "ghost"}, "head"),
    "rejects_head_is_self": (WITH_HEAD | {"head": "node"}, "head"),
    "rejects_unpinned_k3s_version_latest": ({"k3s_version": "latest"}, "k3s_version"),
    "rejects_unpinned_k3s_version_null": ({"k3s_version": None}, "k3s_version"),
    "rejects_unparsable_readiness_timeout": ({"readiness_timeout": "10 minutes"}, "readiness"),
    "rejects_readiness_bogus": ({"readiness": "bogus"}, "readiness"),
    "rejects_node_type_bogus": ({"node_type": "bogus"}, "node_type"),
} | {
    f"rejects_reserved_k3s_config_key_{key.replace('+', '_append')}": (
        {"k3s_config": {key: "x"}},
        "k3s_config",
    )
    for key in (
        "data-dir",
        "token",
        "cluster-reset",
        "token+",
        "token-file",
        "agent-token",
        "agent-token-file",
        "server",
        "cluster-init",
        "write-kubeconfig-mode",
        "write-kubeconfig-group",
        "datastore-endpoint",
        "cluster-reset-restore-path",
        "agent-token+",
    )
}
K3S_ACCEPTED: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {
    # case: (extra-var overrides, node inventory overrides)
    "accepts_valid_initial": ({}, {}),
    "accepts_mixed_k3s_config_values": (
        {"k3s_config": {"node-name": "bootstrap-1", "tls-san": ["192.0.2.10"]}},
        {},
    ),
    "accepts_server_with_head": (WITH_HEAD, {}),
    "accepts_agent_with_head_and_open_host_keys": (
        WITH_HEAD | {"node_type": "agent"},
        {
            "ansible_host_key_checking": False,
            "ansible_ssh_common_args": (
                "-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null"
            ),
        },
    ),
    "accepts_append_form_cidr_keys": (
        {
            "k3s_config": {
                "cluster-cidr+": "10.44.0.0/16,fd00:44::/56",
                "service-cidr+": ["10.45.0.0/16"],
            }
        },
        {},
    ),
    "accepts_registered_readiness_and_join_address": (
        WITH_HEAD | {"readiness": "registered", "join_address": "2001:db8::10"},
        {},
    ),
}


def run_inputs(
    fqcn: str, variables: dict[str, Any], hosts: dict[str, dict[str, Any]]
) -> list[tuple[str, str, dict]]:
    """Run ``fqcn`` limited to ``node`` and return (play, task, node result) per task.

    A ``None`` value in ``variables`` drops that input instead of passing it.
    """
    result = run_playbook(
        fqcn=fqcn,
        inventory={"all": {"hosts": hosts}},
        limit=["node"],
        extra_vars={key: value for key, value in variables.items() if value is not None},
        env={"ANSIBLE_STDOUT_CALLBACK": "json"},
    )
    assert result.returncode != 0, result.stdout + result.stderr
    try:
        report = json.loads(result.stdout)
    except json.JSONDecodeError:
        pytest.fail(f"no json report:\n{result.stdout}\n{result.stderr}")
    return [
        (play["play"]["name"], task["task"]["name"], task["hosts"]["node"])
        for play in report["plays"]
        for task in play["tasks"]
        if "node" in task["hosts"]
    ]


def first_failure(results: list[tuple[str, str, dict]]) -> tuple[int, str, str, dict]:
    """Return the index, play, task and result of the first failed or unreachable task."""
    for index, (play, task, outcome) in enumerate(results):
        if outcome.get("failed") or outcome.get("unreachable"):
            return index, play, task, outcome
    return pytest.fail(f"no task failed: {results}")


@pytest.mark.parametrize(("overrides", "inventory"), REJECTED.values(), ids=REJECTED.keys())
def test_host_inputs_rejected(overrides: dict[str, Any], inventory: dict[str, Any]) -> None:
    """Verify an invalid ``host`` input fails in the ``Inputs`` play, before any host task.

    Validates: D8 (argument specs plus asserts) and the gfn-ansible rule that every input
        check runs before the first task that changes a host.
    Code: roles/inventory/meta/argument_specs.yml (entry ``host``);
        roles/inventory/tasks/host.yml; playbooks/host.yml (play ``Inputs``)

    Assertion: the first failure is a failed (not unreachable) task of ``Inputs``, and no
    later play has a result for the node. A guard that moved behind ``Preflight`` would
    connect to the node first, and one that moved behind ``Access`` would change it.

    Method:
    1. Arrange: the valid base inputs with one case's override.
    2. Act: run the playbook against the unroutable node.
    3. Assert: failing play and task kind, and no later results.
    """
    results = run_inputs("infra.k3s.host", BASE_VARS | overrides, {"node": NODE | inventory})

    index, play, task, outcome = first_failure(results)
    assert play == INPUTS_PLAY, (task, outcome)
    assert outcome.get("failed") and not outcome.get("unreachable"), (task, outcome)
    assert all(later_play == INPUTS_PLAY for later_play, _, _ in results[index:]), results


@pytest.mark.parametrize("overrides", ACCEPTED.values(), ids=ACCEPTED.keys())
def test_host_inputs_accepted(overrides: dict[str, Any]) -> None:
    """Verify a valid ``host`` input combination passes every guard of ``Inputs``.

    Validates: the guards refuse only what they must (an over-strict CIDR, trust or
        node-type rule would block valid callers).
    Code: roles/inventory/tasks/host.yml; playbooks/host.yml

    Assertion: no task of ``Inputs`` failed (its SSH user probe reports the unroutable node
    as an ignored ``unreachable``), and the first result of a later play is ``unreachable``
    (the node is TEST-NET-1).

    Method:
    1. Arrange: the valid base inputs with one case's override.
    2. Act: run the playbook against the unroutable node.
    3. Assert: the first failure's kind and play.
    """
    results = run_inputs("infra.k3s.host", BASE_VARS | overrides, {"node": NODE})

    inputs = [outcome for play, _, outcome in results if play == INPUTS_PLAY]
    later = [(play, task, outcome) for play, task, outcome in results if play != INPUTS_PLAY]
    assert inputs and not any(outcome.get("failed") for outcome in inputs), results
    assert later, results
    play, task, outcome = later[0]
    assert outcome.get("unreachable"), (play, task, outcome)


@pytest.mark.parametrize(("overrides", "named"), K3S_REJECTED.values(), ids=K3S_REJECTED.keys())
def test_k3s_inputs_rejected(overrides: dict[str, Any], named: str) -> None:
    """Verify an invalid ``k3s`` input fails in the ``Inputs`` play, naming the input.

    Validates: D8 and the gfn-ansible rule that every input check runs before the first task
        that changes a host; Review Focus 4 (a ``head`` that is not another inventory host is
        an input error naming ``head``, not a later SSH error on the delegated task).
    Code: roles/inventory/meta/argument_specs.yml (entry ``k3s``);
        roles/inventory/tasks/k3s.yml; playbooks/k3s.yml (play ``Inputs``)

    Assertion: the first failure is a failed (not unreachable) task of ``Inputs`` whose
    message names the input, and no later play has a result for the node.

    Method:
    1. Arrange: the valid base inputs with one case's override; ``node`` and ``head`` in
       the inventory, ``--limit node``.
    2. Act: run ``infra.k3s.k3s`` against the unroutable hosts.
    3. Assert: failing play, task kind, the named input, and no later results.
    """
    results = run_inputs("infra.k3s.k3s", K3S_BASE_VARS | overrides, {"node": NODE, "head": HEAD})

    index, play, task, outcome = first_failure(results)
    assert play == INPUTS_PLAY, (task, outcome)
    assert outcome.get("failed") and not outcome.get("unreachable"), (task, outcome)
    assert named in str(outcome.get("msg")), (task, outcome)
    assert all(later_play == INPUTS_PLAY for later_play, _, _ in results[index:]), results


@pytest.mark.parametrize(("overrides", "inventory"), K3S_ACCEPTED.values(), ids=K3S_ACCEPTED.keys())
def test_k3s_inputs_accepted(overrides: dict[str, Any], inventory: dict[str, Any]) -> None:
    """Verify a valid ``k3s`` input combination passes every guard of ``Inputs``.

    Validates: the guards refuse only what they must: a named head, mixed ``k3s_config``
        values, open host keys, ``readiness: registered`` and an IPv6 ``join_address``.
    Code: roles/inventory/tasks/k3s.yml; playbooks/k3s.yml

    Assertion: no task of ``Inputs`` failed, and the first result of a later play is
    ``unreachable`` (the node is TEST-NET-1).
    """
    results = run_inputs(
        "infra.k3s.k3s", K3S_BASE_VARS | overrides, {"node": NODE | inventory, "head": HEAD}
    )

    inputs = [outcome for play, _, outcome in results if play == INPUTS_PLAY]
    later = [(play, task, outcome) for play, task, outcome in results if play != INPUTS_PLAY]
    assert inputs and not any(outcome.get("failed") for outcome in inputs), results
    assert later, results
    play, task, outcome = later[0]
    assert outcome.get("unreachable"), (play, task, outcome)


ADDON_BASE_VARS: dict[str, dict[str, Any]] = {
    "infra.k3s.data_disk": {"data_disk_device": "/dev/disk/by-id/virtio-data"},
    "infra.k3s.kube_vip": {"kube_vip_address": "192.0.2.100", "kube_vip_interface": "eth1"},
}
ADDON_REJECTED: dict[str, tuple[str, dict[str, Any], str]] = {
    # case: (playbook, extra-var overrides, input the failure must name)
    "rejects_data_disk_device_outside_dev": (
        "infra.k3s.data_disk",
        {"data_disk_device": "/srv/disk.img"},
        "data_disk_device",
    ),
    "rejects_missing_data_disk_device": (
        "infra.k3s.data_disk",
        {"data_disk_device": None},
        "data_disk_device",
    ),
    "rejects_data_disk_fstype_bogus": (
        "infra.k3s.data_disk",
        {"data_disk_fstype": "btrfs"},
        "data_disk_fstype",
    ),
    "rejects_relative_data_disk_mount": (
        "infra.k3s.data_disk",
        {"data_disk_mount": "var/lib/rancher/k3s"},
        "data_disk_mount",
    ),
    "rejects_root_as_data_disk_mount": (
        "infra.k3s.data_disk",
        {"data_disk_mount": "/"},
        "data_disk_mount",
    ),
    "rejects_dotdot_in_data_disk_mount": (
        "infra.k3s.data_disk",
        {"data_disk_mount": "/var/lib/../k3s"},
        "data_disk_mount",
    ),
    "rejects_kube_vip_address_not_ipv4": (
        "infra.k3s.kube_vip",
        {"kube_vip_address": "2001:db8::100"},
        "kube_vip_address",
    ),
    "rejects_kube_vip_address_octet_out_of_range": (
        "infra.k3s.kube_vip",
        {"kube_vip_address": "192.0.2.256"},
        "kube_vip_address",
    ),
    "rejects_kube_vip_interface_too_long": (
        "infra.k3s.kube_vip",
        {"kube_vip_interface": "a" * 16},
        "kube_vip_interface",
    ),
    "rejects_kube_vip_interface_with_space": (
        "infra.k3s.kube_vip",
        {"kube_vip_interface": "eth 1"},
        "kube_vip_interface",
    ),
    "rejects_missing_kube_vip_interface": (
        "infra.k3s.kube_vip",
        {"kube_vip_interface": None},
        "kube_vip_interface",
    ),
}
ADDON_ACCEPTED: dict[str, tuple[str, dict[str, Any]]] = {
    "accepts_data_disk_by_id_and_xfs": ("infra.k3s.data_disk", {"data_disk_fstype": "xfs"}),
    "accepts_data_disk_custom_mount": ("infra.k3s.data_disk", {"data_disk_mount": "/srv/k3s"}),
    "accepts_kube_vip_vlan_interface": ("infra.k3s.kube_vip", {"kube_vip_interface": "eth0.100"}),
}


@pytest.mark.parametrize(
    ("playbook", "overrides", "named"), ADDON_REJECTED.values(), ids=ADDON_REJECTED.keys()
)
def test_addon_inputs_rejected(playbook: str, overrides: dict[str, Any], named: str) -> None:
    """Verify an invalid ``data_disk``/``kube_vip`` input fails before the node is contacted.

    Validates: D8 and the gfn-ansible rule that input checks run before the first task that
        changes a host. These playbooks have no ``Inputs`` play: their role's argument spec
        and first asserts run on the controller before any task reads the node.
    Code: roles/data_disk/{meta/argument_specs.yml,tasks/main.yml};
        roles/kube_vip/{meta/argument_specs.yml,tasks/main.yml}

    Assertion: the first failure is a failed (not unreachable) task whose message names the
    input, and no task before it reached the (unroutable) node.

    Method:
    1. Arrange: the valid base inputs of the playbook with one case's override.
    2. Act: run the playbook against the unroutable node.
    3. Assert: failure kind, the named input, and no earlier unreachable result.
    """
    results = run_inputs(playbook, ADDON_BASE_VARS[playbook] | overrides, {"node": NODE})

    index, _, task, outcome = first_failure(results)
    assert outcome.get("failed") and not outcome.get("unreachable"), (task, outcome)
    assert named in str(outcome.get("msg")), (task, outcome)
    assert not any(earlier.get("unreachable") for _, _, earlier in results[:index]), results


@pytest.mark.parametrize(
    ("playbook", "overrides"), ADDON_ACCEPTED.values(), ids=ADDON_ACCEPTED.keys()
)
def test_addon_inputs_accepted(playbook: str, overrides: dict[str, Any]) -> None:
    """Verify valid ``data_disk``/``kube_vip`` inputs pass every controller-side guard.

    Validates: the guards refuse only what they must (a by-id device path, xfs, a custom
        mount path, a VLAN interface name are valid).
    Code: roles/data_disk/tasks/main.yml; roles/kube_vip/tasks/main.yml

    Assertion: the first failure is ``unreachable`` (the first task that reads the
    TEST-NET-1 node), not a failed guard.
    """
    results = run_inputs(playbook, ADDON_BASE_VARS[playbook] | overrides, {"node": NODE})

    _, play, task, outcome = first_failure(results)
    assert outcome.get("unreachable"), (play, task, outcome)
