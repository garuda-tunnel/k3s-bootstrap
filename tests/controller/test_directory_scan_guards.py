"""Run the directory-scan guards of roles ``data_disk`` and ``preflight`` on the controller.

The real tasks run in a throwaway local play with only their host paths moved under
``tmp_path``. ``ansible.builtin.find`` exits successfully with no files while naming
unreadable directories in ``skipped_paths``; both guards must read that as unknown contents,
never as an empty directory. A root user reads every directory, so these tests skip there.
Run with ``pytest tests/controller/test_directory_scan_guards.py``.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
import yaml

# Pytest puts the test directory on sys.path; pylint does not know about it.
import tasks_runner  # pylint: disable=import-error

ROOT = tasks_runner.ROOT
K3S = "/var/lib/rancher/k3s"
DATA_DISK_TASKS = yaml.safe_load((ROOT / "roles/data_disk/tasks/main.yml").read_text())
PREFLIGHT_TASKS = yaml.safe_load((ROOT / "roles/preflight/tasks/k3s_state.yml").read_text())

pytestmark = pytest.mark.skipif(os.geteuid() == 0, reason="root reads every directory")


@contextmanager
def unreadable(path: Path) -> Iterator[None]:
    """Make ``path`` unreadable for the test and restore its mode so pytest can clean up."""
    path.chmod(0)
    try:
        yield
    finally:
        path.chmod(0o755)


def test_data_disk_refuses_a_mount_path_it_cannot_list(tmp_path: Path) -> None:
    """Verify an unreadable, non-empty mount path is refused, never read as empty.

    Regression: ``find`` reported ``matched: 0`` with the directory in ``skipped_paths``, so
        the "data already on the root disk" guard passed and a mount would hide the data.
    Code: roles/data_disk/tasks/main.yml ("Refuse a mount path that could not be listed
        completely")

    Assertion: the run fails naming the mount path, after nothing but reads.
    """
    mount = tmp_path / "data"
    (mount / "server").mkdir(parents=True)
    (mount / "server" / "token").write_text("secret\n")
    tasks = tasks_runner.task_slice(
        DATA_DISK_TASKS, "Read the mounted filesystems", "Refuse data already on the root disk"
    )

    with unreadable(mount):
        result = tasks_runner.run_tasks(
            tmp_path, tasks, {"data_disk_mount": str(mount)}, include_vars=()
        )

    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "could not be listed completely" in output and str(mount) in output, output


def test_data_disk_accepts_an_empty_readable_mount_path(tmp_path: Path) -> None:
    """Verify the same tasks still pass for a readable, empty mount path (the guard's control).

    Validates: the refusal above comes from the scan error, not from the arrangement.
    Code: roles/data_disk/tasks/main.yml ("Refuse data already on the root disk")
    """
    mount = tmp_path / "data"
    mount.mkdir()
    tasks = tasks_runner.task_slice(
        DATA_DISK_TASKS, "Read the mounted filesystems", "Refuse data already on the root disk"
    )

    result = tasks_runner.run_tasks(tmp_path, tasks, {"data_disk_mount": str(mount)})

    assert result.returncode == 0, result.stdout + result.stderr


def preflight_server_data(tmp_path: Path, server: Path) -> tuple[Any, str]:
    """Run the real server-listing tasks of preflight on ``server``; return the result and fact.

    The fact is what ``preflight_k3s.server_data`` is afterwards (written to a file because
    the throwaway play prints nothing structured), or ``""`` when the run failed.
    """
    names = [task["name"] for task in PREFLIGHT_TASKS]
    first = names.index("List the k3s server directory")
    last = names.index("Count an addon-only manifests directory as no k3s server data")
    text = yaml.safe_dump(PREFLIGHT_TASKS[first : last + 1]).replace(K3S + "/server", str(server))
    out = tmp_path / "server_data"
    # Seeded by a task: extra vars would outrank the set_fact of the role task.
    seed = {
        "name": "Seed the stat results",
        "ansible.builtin.set_fact": {
            "preflight_k3s": {"server_data": True},
            "preflight_k3s_stat": {
                "results": [{"item": {"key": "server_data"}, "stat": {"isdir": True}}]
            },
        },
    }
    record = {
        "name": "Record the fact",
        "ansible.builtin.copy": {"content": "{{ preflight_k3s.server_data }}", "dest": str(out)},
    }
    tasks = [seed, *yaml.safe_load(text), record]
    variables: dict[str, Any] = {}
    result = tasks_runner.run_tasks(tmp_path, tasks, variables)
    return result, out.read_text() if out.exists() else ""


def test_preflight_refuses_a_server_directory_it_cannot_list(tmp_path: Path) -> None:
    """Verify unreadable k3s server data is refused, never classified as manifests-only.

    Regression: ``find`` returned no files for an unreadable ``server`` directory, so the
        addon-only exception turned real server data into ``server_data: false``.
    Code: roles/preflight/tasks/k3s_state.yml ("Refuse a k3s directory that could not be
        listed completely")

    Assertion: the run fails naming the unreadable directory; no fact is recorded.
    """
    server = tmp_path / "server"
    (server / "tls").mkdir(parents=True)

    with unreadable(server):
        result, fact = preflight_server_data(tmp_path, server)

    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "could not be listed completely" in output and str(server) in output, output
    assert fact == ""


def test_preflight_refuses_a_manifests_directory_it_cannot_list(tmp_path: Path) -> None:
    """Verify an unreadable ``manifests`` directory beside nothing else is refused.

    Regression: same bug one level down; the unreadable directory looked like an empty
        ``manifests`` and the addon-only exception applied.
    Code: roles/preflight/tasks/k3s_state.yml ("List the k3s manifests directory")
    """
    server = tmp_path / "server"
    (server / "manifests").mkdir(parents=True)
    (server / "manifests" / "extra").mkdir()

    with unreadable(server / "manifests"):
        result, fact = preflight_server_data(tmp_path, server)

    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert str(server / "manifests") in output, output
    assert fact == ""


@pytest.mark.parametrize(
    ("manifests", "expected"),
    [(True, "False"), (None, "False")],
    ids=["addon-manifest-only", "empty-server-without-manifests"],
)
def test_preflight_still_accepts_a_completely_listed_addon_only_server(
    tmp_path: Path, manifests: bool | None, expected: str
) -> None:
    """Verify complete listings keep the manifests-only exception, including no manifests dir.

    Validates: the fix demands a complete scan, not a populated ``manifests`` directory; an
        intentionally absent ``manifests`` under an empty ``server`` stays valid.
    Code: roles/preflight/tasks/k3s_state.yml ("Count an addon-only manifests directory as no
        k3s server data")
    """
    server = tmp_path / "server"
    server.mkdir()
    if manifests:
        (server / "manifests").mkdir()
        (server / "manifests" / "kube-vip.yaml").write_text("kind: DaemonSet\n")

    result, fact = preflight_server_data(tmp_path, server)

    assert result.returncode == 0, result.stdout + result.stderr
    assert fact == expected
