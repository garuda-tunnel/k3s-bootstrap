"""Provide Docker-backed fixtures for the container integration tier.

The tier mirrors a consumer's deployment: pytest is the controller, a
systemd container (base image ``K3SB_CONTAINER_IMAGE``, default
``ubuntu:26.04``; the CI matrix also runs ``debian:13``, always with
``openssh-server``, ``sudo``, ``python3``) is a plain SSH target that
never receives a copy of the repository, and ``run_playbook`` launches
the installed collection's ``infra.k3s.host`` the way ansible-role does
(``tests/launch.py``). Keep these attribute names stable:

    systemd_host.host          testinfra host (docker backend), for arrange and assert steps
    systemd_host.container_id  docker container id
    systemd_host.ssh_port      published SSH port on 127.0.0.1
    systemd_host.key_path      ephemeral ed25519 key authorized for root

``systemd_host`` is the node under test; ``head_host`` is a second container of
the same kind that plays the cluster head. Both are removed at the end of the
session. This module does not test role behavior. Run with ``pytest tests/container``.
"""

from __future__ import annotations

import os
import shlex
import shutil
import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

import pytest
import testinfra

# tests/ is on the pytest pythonpath (pyproject.toml); pylint does not know about it.
import launch  # pylint: disable=import-error

REPO_ROOT = Path(__file__).resolve().parents[2]
# The fixture base image, one supported host per matrix leg; the tag
# carries it so two bases never collide in the local Docker store.
BASE_IMAGE = os.environ.get("K3SB_CONTAINER_IMAGE", "ubuntu:26.04")
IMAGE_TAG = f"k3s-bootstrap-test:{BASE_IMAGE.replace(':', '-')}"
SYSTEMD_WAIT_SECONDS = 60
SSH_WAIT_SECONDS = 30
# Inventory-side inputs in the variable dicts of the tests: ansible-role turns them into
# hostvars of the inventory, so run_playbook moves them there.
INVENTORY_INPUTS = ("ssh_user", "host_key_check")


@dataclass(frozen=True)
class SystemdHost:
    """Expose a running systemd container, reachable over SSH as root, to tests."""

    host: Any
    container_id: str
    ssh_port: int
    key_path: Path


def run_docker(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    """Run Docker and fail with its output unless a test needs the nonzero result."""
    result = subprocess.run(["docker", *args], capture_output=True, text=True, check=False)
    if check and result.returncode != 0:
        raise RuntimeError(
            f"docker {' '.join(args)} failed with code {result.returncode}:\n"
            f"{result.stderr.strip()}"
        )
    return result


def node_vars(node: SystemdHost) -> dict[str, Any]:
    """Return valid ``host`` inputs for ``node`` as an initial node, plus its inventory inputs.

    ``ssh_user`` and ``host_key_check`` are not playbook inputs: ``run_playbook`` turns them
    into the node's inventory entry, as ansible-role does with ``hosts`` and
    ``host_key_check``.
    """
    return {
        "node_type": "initial",
        "bootstrap_user": "root",
        "ssh_user": "controller",
        "host_key_check": False,
        "connection_timeout": "5s",
        "firewall_mode": "managed",
        "authorized_keys": [node.key_path.with_suffix(".pub").read_text().strip()],
        "sysctls": {},
        "kernel_modules": [],
        "extra_packages": [],
        "api_trusted_cidrs": [],
        "node_trusted_cidrs": ["192.0.2.0/24"],
        "cluster_cidrs": ["10.42.0.0/16", "10.43.0.0/16"],
        "grow_root_filesystem": False,
    }


def playbook_vars(**overrides: Any) -> dict[str, Any]:
    """Build the inputs a preflight-style run overrides on top of ``node_vars``.

    ``run_playbook`` merges them over ``node_vars``, which already holds the other valid
    defaults, so each test changes only its target condition.
    """
    return {
        "ssh_user": "preflightuser",
        "authorized_keys": [
            "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFRlc3RLZXlGb3JQcmVmbGlnaHQxMjM0NTY3ODkw test"
        ],
        "connection_timeout": "5m",
    } | overrides


def inventory_entry(node: SystemdHost, user: str, host_key_check: bool) -> dict[str, Any]:
    """Return ``node``'s hostvars exactly as ansible-role's ``local.inventory`` builds them."""
    return {
        "ansible_host": "127.0.0.1",
        "ansible_port": node.ssh_port,
        "ansible_user": user,
        "ansible_ssh_private_key_file": str(node.key_path),
        "ansible_host_key_checking": host_key_check,
        "ansible_ssh_common_args": (
            "-o StrictHostKeyChecking=yes"
            if host_key_check
            else "-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null"
        ),
    }


def ssh_as(
    node: SystemdHost, user: str, *command: str, key_path: Path | None = None
) -> subprocess.CompletedProcess[str]:
    """Run a bounded, key-only, non-interactive SSH command against the node as ``user``."""
    return subprocess.run(
        [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=10",
            "-o",
            "StrictHostKeyChecking=no",
            "-o",
            "UserKnownHostsFile=/dev/null",
            "-i",
            str(key_path or node.key_path),
            "-p",
            str(node.ssh_port),
            f"{user}@127.0.0.1",
            *command,
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def run_playbook(  # pylint: disable=too-many-arguments
    node: SystemdHost,
    variables: dict[str, Any],
    *,
    head: SystemdHost | dict[str, Any] | None = None,
    playbook: str | Path = "infra.k3s.host",
    extra_args: tuple[str, ...] = (),
    collections: Path | None = None,
) -> subprocess.CompletedProcess:
    """Launch ``playbook`` from the controller against ``node`` without raising on its result.

    ``variables`` override ``node_vars``; ``head`` adds that container (with ``root`` as its
    user), or that dict of hostvars, to the inventory as ``head`` and passes ``head: head``;
    ``extra_args`` go to ``ansible-playbook`` (for example ``--tags``); ``collections``
    replaces the session install. Arrange steps on the node use ``node.host`` or ``docker exec``.
    """
    merged = node_vars(node) | ({"head": "head"} if head else {}) | variables
    user, host_key_check = (merged.pop(name) for name in INVENTORY_INPUTS)
    hosts = {"node": inventory_entry(node, user, host_key_check)}
    if isinstance(head, SystemdHost):
        hosts["head"] = inventory_entry(head, "root", host_key_check)
    elif head:
        hosts["head"] = head
    return launch.run_playbook(
        str(playbook),
        {"all": {"hosts": hosts}},
        ["node"],
        merged,
        extra_args=extra_args,
        # Test-only: no SSH agent, so only the controller key can authenticate.
        env={"SSH_AUTH_SOCK": ""},
        collections=collections,
    )


def wait_for_systemd(container_id: str) -> None:
    """Block until systemd reports running or degraded (bounded wait)."""
    deadline = time.monotonic() + SYSTEMD_WAIT_SECONDS
    while True:
        result = run_docker("exec", container_id, "systemctl", "is-system-running", check=False)
        state = (result.stdout + result.stderr).strip()
        if state in ("running", "degraded"):
            return
        if time.monotonic() >= deadline:
            pytest.fail(
                f"systemd did not reach running/degraded within "
                f"{SYSTEMD_WAIT_SECONDS}s (last state: {state!r})"
            )
        time.sleep(1.0)


def wait_for_ssh_port(port: int) -> None:
    """Wait for the published SSH port so subsequent real SSH probes are deterministic."""
    deadline = time.monotonic() + SSH_WAIT_SECONDS
    while True:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1.0):
                return
        except OSError:
            if time.monotonic() >= deadline:
                pytest.fail(f"SSH port {port} not reachable within {SSH_WAIT_SECONDS}s")
            time.sleep(1.0)


def start_host(key_path: Path) -> SystemdHost:
    """Boot one systemd container reachable over SSH as root with ``key_path``."""
    container_id = run_docker(
        "run",
        "-d",
        "--privileged",
        "--cgroupns=host",
        "--sysctl",
        "net.bridge.bridge-nf-call-iptables=1",
        "--sysctl",
        "net.bridge.bridge-nf-call-ip6tables=1",
        "-v",
        "/sys/fs/cgroup:/sys/fs/cgroup:rw",
        "-v",
        "/lib/modules:/lib/modules:ro",
        "--tmpfs",
        "/run",
        "--tmpfs",
        "/run/lock",
        "-p",
        "127.0.0.1::22",
        IMAGE_TAG,
    ).stdout.strip()
    try:
        wait_for_systemd(container_id)
        run_docker(
            "exec",
            container_id,
            "sh",
            "-c",
            "(systemctl disable --now ssh.socket >/dev/null 2>&1 || true) && "
            "mkdir -p /run/sshd && "
            "systemctl enable --now ssh.service >/dev/null 2>&1",
        )
        ssh_port = int(
            run_docker("port", container_id, "22").stdout.strip().splitlines()[0].rsplit(":", 1)[1]
        )
        wait_for_ssh_port(ssh_port)
        public_key = key_path.with_suffix(".pub").read_text().strip()
        run_docker(
            "exec",
            container_id,
            "sh",
            "-c",
            "mkdir -p /root/.ssh && chmod 700 /root/.ssh && "
            f"echo {shlex.quote(public_key)} >> /root/.ssh/authorized_keys && "
            "chmod 600 /root/.ssh/authorized_keys",
        )
    except BaseException:
        run_docker("rm", "-f", container_id, check=False)
        raise
    return SystemdHost(
        host=testinfra.get_host(f"docker://{container_id}"),
        container_id=container_id,
        ssh_port=ssh_port,
        key_path=key_path,
    )


@pytest.fixture(scope="session", name="controller_key")
def fixture_controller_key(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Build the test image, then create the controller's ephemeral key (not copied anywhere)."""
    if shutil.which("ssh") is None:
        pytest.fail("the controller needs the OpenSSH client on PATH")
    run_docker(
        "build",
        "--build-arg",
        f"BASE_IMAGE={BASE_IMAGE}",
        "-t",
        IMAGE_TAG,
        str(REPO_ROOT / "tests" / "container"),
    )
    # Load the real host modules before Docker creates the test network namespace.
    # A privileged helper avoids requiring sudo on the machine running pytest.
    run_docker(
        "run",
        "--rm",
        "--privileged",
        "-v",
        "/lib/modules:/lib/modules:ro",
        "--entrypoint",
        "modprobe",
        IMAGE_TAG,
        "-a",
        "br_netfilter",
        "overlay",
        "wireguard",
    )
    key_path = tmp_path_factory.mktemp("ssh") / "id_ed25519"
    subprocess.run(
        [
            "ssh-keygen",
            "-q",
            "-t",
            "ed25519",
            "-N",
            "",
            "-C",
            "k3s-bootstrap-container-test",
            "-f",
            str(key_path),
        ],
        check=True,
    )
    return key_path


@pytest.fixture(scope="session")
def systemd_host(controller_key: Path) -> Iterator[SystemdHost]:
    """Provide the node under test and remove its container after the session."""
    node = start_host(controller_key)
    try:
        yield node
    finally:
        run_docker("rm", "-f", node.container_id, check=False)


@pytest.fixture(scope="session")
def head_host(controller_key: Path) -> Iterator[SystemdHost]:
    """Provide a second container that plays the cluster head, authorized for the same key."""
    head = start_host(controller_key)
    try:
        yield head
    finally:
        run_docker("rm", "-f", head.container_id, check=False)
