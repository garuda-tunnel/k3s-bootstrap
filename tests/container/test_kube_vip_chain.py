"""Run the server chain ``host`` -> ``kube_vip`` -> ``k3s`` -> ``host`` on one fresh container.

The playbooks run exactly as a consumer chains them (``tests/launch.py``), on a container of
its own: the full ``host`` run provisions the inventory user and disables root SSH, which the
shared session container must keep. The ``k3s`` and ``readiness`` roles skip themselves in
Docker (AGENTS.md), so this proves that every preflight accepts a node carrying the kube-vip
manifest and that the steps compose; k3s applying the manifest and the VIP are proven on VMs
by ``molecule/ha``. Run with ``pytest tests/container/test_kube_vip_chain.py``.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

# Pytest puts the test directory on sys.path; pylint does not know about it.
from conftest import (  # pylint: disable=import-error
    REPO_ROOT,
    SystemdHost,
    run_docker,
    run_playbook,
    start_host,
)
from test_preflight import node_changed  # pylint: disable=import-error

pytestmark = pytest.mark.container

K3S_VERSION = (REPO_ROOT / "tests/k3s-version.txt").read_text().strip()
MANIFEST = "/var/lib/rancher/k3s/server/manifests/kube-vip.yaml"


@pytest.fixture(scope="module", name="chain_host")
def fixture_chain_host(controller_key: Path) -> Iterator[SystemdHost]:
    """Provide a container of this module only, removed afterwards."""
    node = start_host(controller_key)
    try:
        yield node
    finally:
        run_docker("rm", "-f", node.container_id, check=False)


def test_server_chain_with_kube_vip_converges(chain_host: SystemdHost) -> None:
    """Verify the documented server chain converges with the kube-vip manifest in place.

    Regression: ``kube_vip`` creates ``server/manifests`` before k3s exists, and preflight
        took that for an unknown k3s installation: the ``k3s`` step and every later ``host``
        run refused the node.
    Code: playbooks/{host,kube_vip,k3s}.yml; roles/preflight/tasks/k3s_state.yml

    Assertion: ``host``, ``kube_vip``, ``k3s`` (initial) and ``host`` again all exit 0, the
    manifest is in place (root, 0600), and the second ``host`` run changes nothing.

    Method:
    1. Arrange: a fresh container reachable as root (the bootstrap user).
    2. Act: run the four steps in order with the same inventory (user ``controller``).
    3. Assert: exit codes, the manifest, and the re-run's changed count.
    """
    steps = [
        ("infra.k3s.host", {}),
        ("infra.k3s.kube_vip", {"kube_vip_address": "192.0.2.100", "kube_vip_interface": "eth0"}),
        ("infra.k3s.k3s", {"k3s_version": K3S_VERSION}),
        ("infra.k3s.host", {}),
    ]

    results = [
        run_playbook(chain_host, variables, playbook=playbook) for playbook, variables in steps
    ]

    for (playbook, _), result in zip(steps, results):
        assert result.returncode == 0, f"{playbook}:\n{result.stdout}{result.stderr}"
    manifest = chain_host.host.file(MANIFEST)
    assert manifest.is_file and manifest.user == "root" and manifest.mode == 0o600
    assert node_changed(results[-1]) == 0, results[-1].stdout
