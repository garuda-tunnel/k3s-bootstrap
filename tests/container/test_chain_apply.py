"""Exercise ``infra.k3s.host`` end to end through ansible-role and real OpenTofu applies.

One ``initial`` node (tests/container/fixture/main.tf) is applied and re-applied by
ansible-role v1.0.0 with this working tree as a local collection source; this covers the
launch, access, SSH hardening and host phases. ``K3SB_ANSIBLE_ROLE_SOURCE`` must name the
ansible-role module, for example ``git::file:///<checkout>?ref=v1.0.0``.
Run with ``pytest -v tests/container/test_chain_apply.py``.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

# Pytest puts the test directory on sys.path; pylint does not know about it.
from conftest import (  # pylint: disable=import-error
    REPO_ROOT,
    SystemdHost,
    run_docker,
    ssh_as,
    start_host,
)

pytestmark = pytest.mark.container

FIXTURE_DIR = Path(__file__).parent / "fixture"
ANSIBLE_ROLE_SOURCE = os.environ.get("K3SB_ANSIBLE_ROLE_SOURCE", "")


@dataclass(frozen=True)
class ChainApply:
    """Keep the successful apply's state, inputs and output available until destroy."""

    state: Path
    variables: Path
    env: dict[str, str]
    output: str


def tofu(*args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run OpenTofu in the fixture without raising so tests can assert its result."""
    return subprocess.run(
        ["tofu", *args, "-no-color"],
        cwd=FIXTURE_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def apply(state: Path, variables: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Apply the fixture with ``variables`` into ``state``; return the completed process."""
    return tofu("apply", "-auto-approve", f"-state={state}", f"-var-file={variables}", env=env)


@pytest.fixture(scope="module", name="apply_host")
def fixture_apply_host(controller_key: Path) -> Iterator[SystemdHost]:
    """Provide a container of its own: the apply hardens SSH, which would lock root out of
    the session's shared node for every later test."""
    node = start_host(controller_key)
    try:
        yield node
    finally:
        run_docker("rm", "-f", node.container_id, check=False)


@pytest.fixture(scope="module")
def chain_apply(
    apply_host: SystemdHost, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[ChainApply]:
    """Require a successful real ansible-role apply, then destroy even if an assertion fails."""
    if not ANSIBLE_ROLE_SOURCE:
        pytest.fail("set K3SB_ANSIBLE_ROLE_SOURCE to the ansible-role v1.0.0 module source")
    directory = tmp_path_factory.mktemp("chain-apply")
    state = directory / "terraform.tfstate"
    variables = directory / "terraform.tfvars.json"
    variables.write_text(
        json.dumps(
            {
                "ansible_role_source": ANSIBLE_ROLE_SOURCE,
                "collection_source": str(REPO_ROOT),
                "port": apply_host.ssh_port,
                "generation": apply_host.container_id,
                "ssh_private_key_file": str(apply_host.key_path),
                "authorized_keys": [apply_host.key_path.with_suffix(".pub").read_text().strip()],
            }
        )
    )
    env = os.environ | {
        "TF_DATA_DIR": str(directory / "tofu-data"),
        "TF_INPUT": "0",
        "SSH_AUTH_SOCK": "",
    }
    # The module source is a variable: init needs it too.
    init = tofu("init", "-backend=false", f"-var-file={variables}", env=env)
    assert init.returncode == 0, init.stdout + init.stderr
    try:
        first = apply(state, variables, env)
        assert first.returncode == 0, first.stdout + first.stderr
        yield ChainApply(state, variables, env, first.stdout + first.stderr)
    finally:
        destroy = tofu(
            "destroy", "-auto-approve", f"-state={state}", f"-var-file={variables}", env=env
        )
        assert destroy.returncode == 0, destroy.stdout + destroy.stderr


def test_apply_keeps_key_content_out_of_state_and_output(
    chain_apply: ChainApply, apply_host: SystemdHost
) -> None:
    """Verify the private key's content reaches neither the state nor the apply output.

    Validates: NFR-004 (only a key path travels, never key material).
    Code: playbooks/host.yml; ansible-role's inventory (ansible_ssh_private_key_file)

    Assertion: no line of the private key's base64 body occurs in the state or output.
    """
    body = [
        line
        for line in apply_host.key_path.read_text().splitlines()
        if line and not line.startswith("-----")
    ]
    state = chain_apply.state.read_text()

    assert body
    assert not any(line in state or line in chain_apply.output for line in body)


def test_forced_reapply_changes_nothing_on_the_node(
    chain_apply: ChainApply, apply_host: SystemdHost
) -> None:
    """Verify a re-run of the playbook on a converged node reports no change.

    Validates: idempotence of the whole playbook through the real launch.
    Code: playbooks/host.yml; ansible-role (``generation`` in its run hash)

    Assertion: a new ``generation`` re-runs the playbook, which exits 0 with ``changed=0``
    for the node. A changing re-run would mean drift on every apply. The first apply
    disabled root login (checked first), so the re-run also proves the Inputs play connects
    as the inventory user (``Probe the permanent SSH user``).

    Method:
    1. Arrange: change only ``generation`` in the inputs.
    2. Act: apply again.
    3. Assert: exit code and the node's recap row.
    """
    assert ssh_as(apply_host, "root", "true").returncode != 0
    payload = json.loads(chain_apply.variables.read_text())
    payload["generation"] += "-again"
    chain_apply.variables.write_text(json.dumps(payload))

    again = apply(chain_apply.state, chain_apply.variables, chain_apply.env)

    output = again.stdout + again.stderr
    assert again.returncode == 0, output
    assert re.search(r"node\s+: ok=\d+\s+changed=0\s", output), output
