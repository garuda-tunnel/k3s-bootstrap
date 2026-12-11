"""Run the fstab and k3s drop-in tasks of role ``data_disk`` on the controller.

The real tasks of ``roles/data_disk/tasks/main.yml`` run in a throwaway local play, with
only their host paths moved under ``tmp_path`` (and no root ownership): the mount task
writes a scratch fstab (``state: present`` mounts nothing), the drop-in tasks write into a
scratch ``/etc/systemd/system``. What systemd does with them (boot without the disk, k3s
refusing to start) needs a real node: it was probed on the stand and is covered on VMs by
``molecule/ha``. Run with ``pytest tests/controller/test_data_disk_units.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

# Pytest puts the test directory on sys.path; pylint does not know about it.
import tasks_runner  # pylint: disable=import-error

ROOT = tasks_runner.ROOT
TASKS = yaml.safe_load((ROOT / "roles/data_disk/tasks/main.yml").read_text())
UUID = "0f0e0d0c-0b0a-4908-8706-050403020100"
UNITS_DIR = "/etc/systemd/system"


def role_task(name: str, module: str, **overrides: Any) -> dict[str, Any]:
    """Return the role task ``name`` with ``overrides`` merged into its module arguments.

    ``notify`` is dropped: the throwaway play has no handlers.
    """
    task = next(task for task in TASKS if task["name"] == name)
    return {key: value for key, value in task.items() if key not in ("notify", module)} | {
        module: task[module] | overrides
    }


def run_tasks(tmp_path: Path, tasks: list[dict[str, Any]], variables: dict[str, Any]) -> None:
    """Run ``tasks`` locally after loading the playbook defaults and the role's vars."""
    result = tasks_runner.run_tasks(
        tmp_path,
        tasks,
        variables,
        include_vars=(
            ROOT / "playbooks/group_vars/all.yml",
            ROOT / "roles/data_disk/vars/main.yml",
        ),
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(("fstype", "passno"), [("ext4", "2"), ("xfs", "0")])
def test_fstab_line_boots_without_the_disk(tmp_path: Path, fstype: str, passno: str) -> None:
    """Verify the fstab entry mounts by UUID, lets the node boot without the disk, fscks ext4.

    Validates: a missing data disk must not drop a cloud VM into emergency mode (it would be
        unreachable over SSH): ``nofail`` with a bounded device wait. ext4 gets fsck pass 2;
        xfs has no boot-time fsck, pass 0.
    Code: roles/data_disk/tasks/main.yml ("Mount the data disk by UUID")

    Assertion: the single fstab line is ``UUID=<uuid> <mount> <fstype>
    defaults,nofail,x-systemd.device-timeout=30s 0 <passno>``.

    Method:
    1. Arrange: a scratch fstab; the UUID the role would have read.
    2. Act: run the real mount task with ``state: present`` against the scratch fstab.
    3. Assert: the fields of the written line.
    """
    fstab = tmp_path / "fstab"
    fstab.write_text("")
    task = role_task(
        "Mount the data disk by UUID", "ansible.posix.mount", state="present", fstab=str(fstab)
    )

    run_tasks(tmp_path, [task], {"data_disk_fstype": fstype, "data_disk_uuid": {"stdout": UUID}})

    lines = [line.split() for line in fstab.read_text().splitlines() if line.strip()]
    assert lines == [
        [
            f"UUID={UUID}",
            "/var/lib/rancher/k3s",
            fstype,
            "defaults,nofail,x-systemd.device-timeout=30s",
            "0",
            passno,
        ]
    ]


def test_k3s_units_require_the_data_disk_mount(tmp_path: Path) -> None:
    """Verify both k3s units get a drop-in that requires the data disk mount.

    Validates: with ``nofail`` the node boots without the disk, so k3s itself must refuse to
        start on the empty directory below the mount point (it would create a fresh
        datastore). The node type is unknown to this role, so the server and the agent unit
        both get the drop-in, under the collection's legacy on-host name.
    Code: roles/data_disk/tasks/main.yml ("Create the drop-in directories of the k3s
        units", "Make the k3s units require the data disk mount"); roles/data_disk/vars/main.yml

    Assertion: ``k3s.service.d`` and ``k3s-agent.service.d`` each hold
    ``20-k3s-bootstrap-data-disk.conf`` whose only non-comment lines are ``[Unit]`` and
    ``RequiresMountsFor=<data_disk_mount>`` (a non-default mount path, so the input is used).

    Method:
    1. Arrange: the real tasks with ``/etc/systemd/system`` moved under ``tmp_path`` and no
       root ownership.
    2. Act: run them.
    3. Assert: the files present and their non-comment lines.
    """
    units = tmp_path / "system"
    tasks = []
    for name, module, path_key in (
        ("Create the drop-in directories of the k3s units", "ansible.builtin.file", "path"),
        ("Make the k3s units require the data disk mount", "ansible.builtin.copy", "dest"),
    ):
        task = role_task(name, module)
        arguments = {
            key: value for key, value in task[module].items() if key not in ("owner", "group")
        }
        arguments[path_key] = arguments[path_key].replace(UNITS_DIR, str(units))
        tasks.append(task | {module: arguments})

    run_tasks(tmp_path, tasks, {"data_disk_mount": "/srv/k3s-data"})

    written = sorted(path.relative_to(units).as_posix() for path in units.rglob("*.conf"))
    assert written == [
        "k3s-agent.service.d/20-k3s-bootstrap-data-disk.conf",
        "k3s.service.d/20-k3s-bootstrap-data-disk.conf",
    ]
    for relative in written:
        settings = [
            line
            for line in (units / relative).read_text().splitlines()
            if line.strip() and not line.startswith("#")
        ]
        assert settings == ["[Unit]", "RequiresMountsFor=/srv/k3s-data"], relative
