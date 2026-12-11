"""Exercise the refusals of ``infra.k3s.data_disk``: nothing is formatted or mounted.

The controller (pytest) runs the installed ``infra.k3s.data_disk`` against the node
container as root (the inventory user; the playbook needs no prior ``host`` run for these
refusals). Each case uses its own mount path, never ``/var/lib/rancher/k3s``, which the
preflight cases of the same session read. Formatting and mounting a real disk is proven on
VMs by ``molecule/ha``: the container has no disk of its own to give the playbook. The fstab
line and the k3s unit drop-ins are pinned by ``tests/controller/test_data_disk_units.py``.
Run with ``pytest tests/container/test_data_disk.py``.
"""

from __future__ import annotations

import re
from subprocess import CompletedProcess

import pytest

# Pytest puts the test directory on sys.path; pylint does not know about it.
from conftest import SystemdHost, run_playbook  # pylint: disable=import-error

pytestmark = pytest.mark.container

DROPINS = tuple(
    f"/etc/systemd/system/{unit}.service.d/20-k3s-bootstrap-data-disk.conf"
    for unit in ("k3s", "k3s-agent")
)


def data_disk(node: SystemdHost, device: str, mount: str, fstype: str = "ext4") -> CompletedProcess:
    """Run ``infra.k3s.data_disk`` on ``node`` as root with the given device and mount path."""
    return run_playbook(
        node,
        {
            "ssh_user": "root",
            "data_disk_device": device,
            "data_disk_mount": mount,
            "data_disk_fstype": fstype,
        },
        playbook="infra.k3s.data_disk",
    )


def assert_untouched(node: SystemdHost, fstab_before: str, mount: str) -> None:
    """Assert fstab is unchanged, nothing is mounted at ``mount`` and no k3s drop-in exists."""
    host = node.host
    assert host.run("sha256sum /etc/fstab").stdout == fstab_before
    assert host.run(f"findmnt --mountpoint {mount}").rc == 1
    assert not any(host.file(path).exists for path in DROPINS)


def assert_refused_by(result: CompletedProcess, task: str) -> None:
    """Assert the run failed in ``task`` of the data_disk role with no change on the node."""
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert re.search(
        rf"TASK \[infra\.k3s\.data_disk : {re.escape(task)}\][^\n]*\n"
        r"(?:(?!TASK \[)[\s\S])*?(?:fatal|failed):",
        result.stdout,
    ), output
    assert re.search(r"\bnode\s*:.*\bchanged=0\b.*\bfailed=1\b", result.stdout), output


def test_refuses_a_non_block_device(systemd_host: SystemdHost) -> None:
    """Verify a device that is not a block device is refused before fstab or mounts change.

    Validates: only a block device is ever formatted and mounted; a wrong path (a file, a
        character device) fails the run instead of reaching mkfs.
    Code: roles/data_disk/tasks/main.yml ("Refuse a device that is not a block device")

    Assertion: the run fails in that task with changed=0, /etc/fstab is byte-identical,
    nothing is mounted at the mount path and no k3s unit drop-in was written.

    Method:
    1. Arrange: an absent mount path; /dev/null (a character device) as the device.
    2. Act: run the playbook.
    3. Assert: the refusing task, fstab checksum and findmnt of the mount path.
    """
    host = systemd_host.host
    mount = "/srv/k3sb-data-chardev"
    fstab_before = host.run("sha256sum /etc/fstab").stdout
    try:
        result = data_disk(systemd_host, "/dev/null", mount)

        assert_refused_by(result, "Refuse a device that is not a block device")
        assert_untouched(systemd_host, fstab_before, mount)
    finally:
        host.run(f"rm -rf {mount}")


def test_refuses_when_data_already_sits_on_the_root_disk(systemd_host: SystemdHost) -> None:
    """Verify data under an unmounted mount path is refused, never hidden under a new mount.

    Validates: Review Focus 3. A node whose k3s data directory already holds data on the
        root disk (for example a k3s installed before the data disk) must fail before any
        mkfs or mount: mounting the disk over it would hide the data from k3s.
    Code: roles/data_disk/tasks/main.yml ("Refuse data already on the root disk")

    Assertion: the run fails in that task with changed=0, the seeded file is still there,
    /etc/fstab is byte-identical, nothing is mounted at the mount path and no k3s unit
    drop-in was written.

    Method:
    1. Arrange: a file under the (unmounted) mount path; /dev/null as the device, so a
       device check that ran first would fail in another task.
    2. Act: run the playbook.
    3. Assert: the refusing task, the seeded file, fstab checksum and findmnt.
    """
    host = systemd_host.host
    mount = "/srv/k3sb-data-seeded"
    seeded = f"{mount}/server/db/state.db"
    assert host.run(f"mkdir -p {mount}/server/db && echo data > {seeded}").rc == 0
    fstab_before = host.run("sha256sum /etc/fstab").stdout
    try:
        result = data_disk(systemd_host, "/dev/null", mount)

        assert_refused_by(result, "Refuse data already on the root disk")
        assert "move it first" in result.stdout, result.stdout
        assert host.file(seeded).content_string == "data\n"
        assert_untouched(systemd_host, fstab_before, mount)
    finally:
        host.run(f"rm -rf {mount}")


def test_refuses_xfs_without_mkfs_xfs(systemd_host: SystemdHost) -> None:
    """Verify xfs on a node without xfsprogs is refused up front, naming the package.

    Validates: the tool check runs before any change and tells the operator the fix
        (xfsprogs is missing from some base images; the filesystem module would otherwise
        fail only after the checks, with a less useful message).
    Code: roles/data_disk/tasks/main.yml ("Refuse a missing mkfs or blkid")

    Assertion: the run fails in that task with changed=0, its message says to install
    xfsprogs via the host playbook's extra_packages, and nothing changed.

    Method:
    1. Arrange: the fixture image has e2fsprogs but no xfsprogs (checked); an absent
       mount path; /dev/null as the device (never reached).
    2. Act: run the playbook with data_disk_fstype xfs.
    3. Assert: the refusing task, its message, and the untouched node.
    """
    host = systemd_host.host
    mount = "/srv/k3sb-data-noxfs"
    assert host.run("command -v mkfs.xfs").rc != 0, "the fixture image must lack xfsprogs"
    fstab_before = host.run("sha256sum /etc/fstab").stdout
    try:
        result = data_disk(systemd_host, "/dev/null", mount, fstype="xfs")

        assert_refused_by(result, "Refuse a missing mkfs or blkid")
        assert "install xfsprogs via the host playbook's extra_packages" in result.stdout
        assert_untouched(systemd_host, fstab_before, mount)
    finally:
        host.run(f"rm -rf {mount}")
