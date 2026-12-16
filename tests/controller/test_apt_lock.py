"""Pin how the collection waits for boot-time package work before and during apt calls.

A cloud image's first boot runs ``apt-get dist-upgrade`` under cloud-init and holds the dpkg
lock for minutes while SSH already answers; apt-daily and unattended-upgrades can hold it at
any time. Two guards cover that: the ``Host`` play waits once for ``cloud-init status --wait``
before any role reaches apt, and every ``ansible.builtin.apt`` task waits for the lock longer
than apt's 60 s default. The wait tasks run in a throwaway local play with a stub
``cloud-init`` first on ``PATH``. Run with ``pytest tests/controller/test_apt_lock.py``.
"""

from __future__ import annotations

import copy
import stat
from pathlib import Path
from typing import Any

import pytest
import yaml

# Pytest puts the test directory on sys.path; pylint does not know about it.
import tasks_runner  # pylint: disable=import-error

ROOT = tasks_runner.ROOT
APT = "ansible.builtin.apt"
HOST_PLAY = next(
    play
    for play in yaml.safe_load((ROOT / "playbooks/host.yml").read_text())
    if play["name"] == "Host"
)
# The binary check and the wait itself, in play order.
WAIT_TASKS = [
    task
    for task in HOST_PLAY["pre_tasks"]
    if task["name"] in ("Look for cloud-init", "Wait for cloud-init to finish its boot-time work")
]
FAILURE = "cloud-init did not finish cleanly"


def apt_tasks(node: Any) -> list[dict[str, Any]]:
    """Return every task dict that calls the apt module anywhere inside ``node``."""
    found = []
    if isinstance(node, dict):
        if APT in node:
            found.append(node)
        for value in node.values():
            found += apt_tasks(value)
    elif isinstance(node, list):
        for item in node:
            found += apt_tasks(item)
    return found


def role_apt_tasks(role: str) -> list[dict[str, Any]]:
    """Return the apt tasks of every task file of ``role``."""
    found = []
    for path in sorted((ROOT / "roles" / role / "tasks").rglob("*.yml")):
        found += apt_tasks(yaml.safe_load(path.read_text()))
    return found


def test_every_apt_task_waits_for_the_dpkg_lock_beyond_the_apt_default() -> None:
    """Verify no apt task of any role falls back to apt's 60 s lock wait.

    Regression: ``extra_packages`` failed after the default ``DPkg::Lock::Timeout=60`` because
        cloud-init's first-boot upgrade held ``/var/lib/dpkg/lock-frontend`` for about five
        minutes; apt-daily and unattended-upgrades hold it at unpredictable times too.
    Code: roles/*/tasks/**/*.yml (every ``ansible.builtin.apt`` task);
        playbooks/group_vars/all.yml (``apt_lock_timeout_seconds``)

    Assertion: every apt task passes ``lock_timeout: "{{ apt_lock_timeout_seconds }}"`` and
    the group_vars value is an integer above 60.

    Method:
    1. Arrange: load every role's task files and group_vars.
    2. Act: collect the apt tasks, nested blocks included.
    3. Assert: some were found (a wrong glob would pass) and each carries the shared value.
    """
    roles = sorted(path.name for path in (ROOT / "roles").iterdir() if path.is_dir())
    tasks = [task for role in roles for task in role_apt_tasks(role)]
    group_vars = yaml.safe_load((ROOT / "playbooks/group_vars/all.yml").read_text())

    assert tasks
    unbounded = [
        task["name"]
        for task in tasks
        if task[APT].get("lock_timeout") != "{{ apt_lock_timeout_seconds }}"
    ]
    assert not unbounded, unbounded
    assert isinstance(group_vars["apt_lock_timeout_seconds"], int)
    assert group_vars["apt_lock_timeout_seconds"] > 60


def test_every_role_of_the_host_play_that_calls_apt_runs_after_the_cloud_init_wait() -> None:
    """Verify any tag selection that reaches an apt role of the Host play also waits.

    Regression: a ``--tags firewall`` run reaches ``apt`` for nftables; a wait tagged only
        ``host`` would be skipped there and the first-boot lock would break that run too.
    Code: playbooks/host.yml (the ``Host`` play: ``pre_tasks`` run before ``roles``)

    Assertion: the wait tasks sit in ``pre_tasks`` and carry the tag of every role of the
    play that has an apt task.
    """
    roles = [entry for entry in HOST_PLAY["roles"] if role_apt_tasks(entry["role"])]
    assert roles

    assert len(WAIT_TASKS) == 2
    for task in WAIT_TASKS:
        for entry in roles:
            assert entry["tags"] in task["tags"], (task["name"], entry["role"])


def run_wait(
    tmp_path: Path, *, cloud_init: str | None, seconds: int = 900
) -> tuple[Any, str | None]:
    """Run the cloud-init wait tasks; return the result and the stub's recorded arguments.

    ``cloud_init`` is the shell body of a stub ``cloud-init`` installed on the "node" (the
    stat path), or ``None`` for a node without the binary. A stub is on ``PATH`` either way,
    so a wait that ignored the check would call it. The record is ``None`` if it never ran.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    record = tmp_path / "record"
    stub = bin_dir / "cloud-init"
    stub.write_text(f"#!/bin/sh\nprintf '%s' \"$*\" > {record}\n{cloud_init or 'exit 0'}\n")
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    tasks = copy.deepcopy(WAIT_TASKS)
    tasks[0]["ansible.builtin.stat"]["path"] = str(stub if cloud_init else tmp_path / "absent")
    result = tasks_runner.run_tasks(
        tmp_path, tasks, {"host_cloud_init_seconds": seconds}, path_prefix=bin_dir
    )
    return result, record.read_text() if record.exists() else None


@pytest.mark.parametrize("code", [0, 2], ids=["done", "done-with-recoverable-errors"])
def test_finished_cloud_init_lets_the_play_continue(tmp_path: Path, code: int) -> None:
    """Verify exit 0 (done) and 2 (done, degraded) of ``cloud-init status --wait`` pass.

    Validates: cloud-init finished its boot-time package work, so apt may run; exit 2 means
        recoverable errors only, which must not fail a bootstrap.
    Code: playbooks/host.yml ("Wait for cloud-init to finish its boot-time work")

    Assertion: the run succeeds and cloud-init was called as ``status --wait``.

    Method:
    1. Arrange: a stub ``cloud-init`` that exits with ``code``.
    2. Act: run the wait tasks.
    3. Assert: exit 0 and the recorded arguments.
    """
    result, record = run_wait(tmp_path, cloud_init=f"echo 'status: done'; exit {code}")

    assert result.returncode == 0, result.stdout + result.stderr
    assert record == "status --wait"


def test_wait_that_never_ran_cloud_init_fails(tmp_path: Path) -> None:
    """Verify an exit code without cloud-init's status line does not count as finished.

    Regression: a missing ``timeout`` makes the command module report rc 2 (ENOENT), the
        same code as a degraded but finished boot, so the rc alone would skip the wait.
    Code: playbooks/host.yml ("Require a finished cloud-init")

    Assertion: exit 2 with no ``status:`` line fails the run naming cloud-init.
    """
    result, _ = run_wait(tmp_path, cloud_init="exit 2")

    assert result.returncode != 0
    assert FAILURE in result.stdout + result.stderr


def test_failed_cloud_init_stops_the_play_naming_cloud_init(tmp_path: Path) -> None:
    """Verify exit 1 (error) of ``cloud-init status --wait`` fails with a cloud-init message.

    Validates: a broken first boot is reported before the host is changed on top of it.
    Code: playbooks/host.yml ("Require a finished cloud-init")

    Assertion: the run fails and the message names cloud-init.
    """
    result, _ = run_wait(tmp_path, cloud_init="exit 1")

    assert result.returncode != 0
    assert FAILURE in result.stdout + result.stderr


def test_stuck_cloud_init_is_cut_off_by_the_bound(tmp_path: Path) -> None:
    """Verify a boot that never finishes fails after the bound instead of hanging.

    Regression: an unbounded ``--wait`` would hang the play on a stuck first boot.
    Code: playbooks/host.yml ("Run cloud-init status --wait", the ``timeout`` argument)

    Assertion: with a 1 s bound and a stub that sleeps far longer, the run fails within the
    helper's 60 s limit with the cloud-init message.
    """
    result, _ = run_wait(tmp_path, cloud_init="exec sleep 30", seconds=1)

    assert result.returncode != 0
    assert FAILURE in result.stdout + result.stderr


def test_host_without_cloud_init_is_not_waited_for(tmp_path: Path) -> None:
    """Verify a node without the cloud-init binary skips the wait and passes.

    Validates: BYO hosts and containers have no cloud-init; the wait neither fails on its
        absence nor calls a ``cloud-init`` that is only on ``PATH``.
    Code: playbooks/host.yml ("Look for cloud-init")

    Assertion: the run succeeds and no cloud-init process ran.
    """
    result, record = run_wait(tmp_path, cloud_init=None)

    assert result.returncode == 0, result.stdout + result.stderr
    assert record is None
