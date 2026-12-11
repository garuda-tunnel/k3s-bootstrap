"""Run the filesystem, UUID and mount tasks of role ``data_disk`` against scratch images.

The real tasks from "Probe the device for existing signatures" to "Mount the data disk by
UUID" run in a throwaway local play on a regular-file image: only the drop-in directory and
the fstab move under ``tmp_path`` (the mount uses ``state: present``, so nothing is mounted).
A ``blkid`` stub on ``PATH`` stands in for UUID resolution, which needs a real block device;
it hands every other call to the real ``blkid``. Run with
``pytest tests/controller/test_data_disk_uuid_guards.py``.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

# Pytest puts the test directory on sys.path; pylint does not know about it.
import tasks_runner  # pylint: disable=import-error

ROOT = tasks_runner.ROOT
TASKS = tasks_runner.task_slice(
    yaml.safe_load((ROOT / "roles/data_disk/tasks/main.yml").read_text()),
    "Probe the device for existing signatures",
    "Mount the data disk by UUID",
)
IMAGE_MIB = 16
BLKID = shutil.which("blkid")
MKFS = shutil.which("mkfs.ext4")

pytestmark = pytest.mark.skipif(
    BLKID is None or MKFS is None, reason="needs blkid and mkfs.ext4 on the controller"
)


def blkid_stub(tmp_path: Path, uuid_output: str, resolves_to: str) -> Path:
    """Write a ``blkid`` that fakes the UUID read and resolution; return its directory.

    ``uuid_output`` is printed for ``--match-tag UUID`` (the UUID read of a new filesystem),
    ``resolves_to`` for ``--match-token`` (the lookup of the UUID). Everything else, the
    signature probe and the filesystem module's type probe, runs the real ``blkid``.
    """
    directory = tmp_path / "stub"
    directory.mkdir()
    script = directory / "blkid"
    script.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        f"  *--match-tag*) printf '%s' '{uuid_output}' ;;\n"
        f"  *--match-token*) printf '%s\\n' '{resolves_to}' ;;\n"
        f'  *) exec {BLKID} "$@" ;;\n'
        "esac\n"
    )
    script.chmod(0o755)
    return directory


def arranged_tasks(tmp_path: Path) -> tuple[list[dict[str, Any]], Path, Path]:
    """Return the role tasks with host paths under ``tmp_path``, the fstab and the unit dir."""
    fstab = tmp_path / "fstab"
    fstab.write_text("")
    units = tmp_path / "system"
    tasks = []
    for task in TASKS:
        task = {key: value for key, value in task.items() if key != "notify"}
        for module, arguments in task.items():
            if not module.startswith(("ansible.builtin.file", "ansible.builtin.copy")):
                continue
            arguments = {k: v for k, v in arguments.items() if k not in ("owner", "group")}
            path_key = "path" if module.endswith("file") else "dest"
            arguments[path_key] = arguments[path_key].replace("/etc/systemd/system", str(units))
            task = task | {module: arguments}
        if "ansible.posix.mount" in task:
            task["ansible.posix.mount"] = task["ansible.posix.mount"] | {
                "state": "present",
                "fstab": str(fstab),
            }
        tasks.append(task)
    return tasks, fstab, units


def run_role_tasks(
    tmp_path: Path, image: Path, stub: Path | None = None
) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
    """Run the arranged tasks against ``image``; return the result, the fstab and unit dir."""
    tasks, fstab, units = arranged_tasks(tmp_path)
    null_device = Path("/dev/null").stat().st_rdev
    result = tasks_runner.run_tasks(
        tmp_path,
        tasks,
        {
            "data_disk_device": str(image),
            "data_disk_mount": "/srv/k3s-data",
            "data_disk_device_stat": {"stat": {"device_type": null_device}},
        },
        include_vars=(
            ROOT / "playbooks/group_vars/all.yml",
            ROOT / "roles/data_disk/vars/main.yml",
        ),
        path_prefix=stub,
    )
    return result, fstab, units


def new_image(tmp_path: Path, uuid: str | None = None) -> Path:
    """Create a scratch image: blank, or an ext4 filesystem whose UUID is ``uuid``."""
    image = tmp_path / "disk.img"
    with image.open("wb") as handle:
        handle.truncate(IMAGE_MIB * 1024 * 1024)
    if uuid is not None:
        subprocess.run([MKFS, "-q", "-F", "-U", uuid, str(image)], check=True)
    return image


def assert_nothing_written(fstab: Path, units: Path) -> None:
    """Assert neither fstab nor a k3s drop-in was written."""
    assert fstab.read_text() == ""
    assert not units.exists()


def test_existing_filesystem_without_uuid_is_refused_before_any_change(tmp_path: Path) -> None:
    """Verify an ext4 filesystem whose UUID is cleared is refused, not mounted as ``UUID=``.

    Regression: the type probe still said ``TYPE=ext4``, so the filesystem passed, the drop-ins
        were written and the UUID probe then returned an empty value (rc 0), giving the mount
        ``src: UUID=``.
    Code: roles/data_disk/tasks/main.yml ("Refuse an existing filesystem without a UUID")

    Assertion: the run fails, and neither fstab nor a drop-in directory was written. The
    filesystem is not altered (no UUID is assigned to someone else's filesystem).
    """
    image = new_image(tmp_path, uuid="clear")
    before = image.read_bytes()

    result, fstab, units = run_role_tasks(tmp_path, image)

    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "without a UUID" in output, output
    assert_nothing_written(fstab, units)
    assert image.read_bytes() == before


def test_new_filesystem_without_a_readable_uuid_is_refused_before_any_change(
    tmp_path: Path,
) -> None:
    """Verify an empty UUID after mkfs stops the run before drop-ins and the mount.

    Regression: the UUID was read after the drop-ins were written and never checked.
    Code: roles/data_disk/tasks/main.yml ("Require a UUID that resolves to the data disk")

    Assertion: the run fails, and neither fstab nor a drop-in directory was written.
    """
    image = new_image(tmp_path)

    result, fstab, units = run_role_tasks(
        tmp_path, image, blkid_stub(tmp_path, uuid_output="", resolves_to="/dev/null")
    )

    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "No UUID could be read" in output, output
    assert_nothing_written(fstab, units)


def test_uuid_resolving_to_another_device_is_refused_before_any_change(tmp_path: Path) -> None:
    """Verify a UUID that does not resolve to the data disk is never written to fstab.

    Regression: the UUID was trusted as read from the device; a duplicate or stale blkid
        entry would have mounted another disk at the k3s data directory.
    Code: roles/data_disk/tasks/main.yml ("Refuse a UUID that does not resolve to the data
        disk alone")

    Assertion: with the lookup naming a device other than the data disk, the run fails and
    neither fstab nor a drop-in directory was written.
    """
    image = new_image(tmp_path)

    result, fstab, units = run_role_tasks(
        tmp_path,
        image,
        blkid_stub(
            tmp_path, uuid_output="0f0e0d0c-0b0a-4908-8706-050403020100", resolves_to="/dev/zero"
        ),
    )

    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "does not resolve to the data disk alone" in output, output
    assert_nothing_written(fstab, units)


def test_uuid_resolving_to_the_data_disk_is_mounted_by_uuid(tmp_path: Path) -> None:
    """Verify the guards pass a UUID that resolves to the data disk (the control case).

    Validates: the refusals above come from the checks, not from the arrangement.
    Code: roles/data_disk/tasks/main.yml ("Mount the data disk by UUID")

    Assertion: the drop-ins exist and fstab holds ``UUID=<uuid>`` for the mount path.
    """
    uuid = "0f0e0d0c-0b0a-4908-8706-050403020100"
    image = new_image(tmp_path, uuid=uuid)

    result, fstab, units = run_role_tasks(
        tmp_path, image, blkid_stub(tmp_path, uuid_output=uuid, resolves_to="/dev/null")
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert fstab.read_text().split()[:3] == [f"UUID={uuid}", "/srv/k3s-data", "ext4"]
    assert sorted(path.parent.name for path in units.rglob("*.conf")) == [
        "k3s-agent.service.d",
        "k3s.service.d",
    ]
