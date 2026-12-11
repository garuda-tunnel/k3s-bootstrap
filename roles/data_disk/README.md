# Role `data_disk`

Puts the k3s data directory (`data_disk_mount`, default `/var/lib/rancher/k3s`)
on a dedicated disk: creates an ext4 or xfs filesystem on an empty
`data_disk_device` and mounts it by `UUID=` through `/etc/fstab`
(`defaults,nofail,x-systemd.device-timeout=30s`, fsck pass 2 for ext4, 0 for
xfs). It also gives both k3s units (`k3s`, `k3s-agent`) the drop-in
`/etc/systemd/system/<unit>.service.d/20-k3s-bootstrap-data-disk.conf` with
`RequiresMountsFor=<data_disk_mount>`, then reloads systemd. The whole device carries the filesystem; there is no
partition table. Run by `playbooks/data_disk.yml` after `host` and before
`kube_vip` and `k3s`: both write below the mount path, and data there would
make this role refuse.

## Invariants

- Nothing changes before every check passed. In order: the input forms
  (controller), then on the node: `blkid` and `mkfs.<fstype>` exist (else
  "install xfsprogs/e2fsprogs/util-linux via the host playbook's
  extra_packages"); the mount path is absent or a directory;
  an unmounted, non-empty mount path is refused ("data already on the root
  disk; move it first", so a mount never hides existing k3s data), and so is
  one that cannot be listed completely (unreadable entries mean unknown
  contents); the device is a block device; the mount path is unmounted or
  mounted from this device, and the device is mounted nowhere else;
  `blkid --probe` finds nothing, or only a filesystem of `data_disk_fstype`
  that has a UUID (the mount is by UUID; the role never assigns one).
  After creating a filesystem the UUID is read again and must be non-empty and
  resolve to this device alone, before the drop-ins and the mount.
- Never overwrites: a partition table, another filesystem type, a RAID/LVM
  signature or an ambivalent probe is refused, and
  `community.general.filesystem` runs without `force`, so an existing
  filesystem of the requested type is kept as is.
- A re-run on a node with the disk mounted changes nothing.
- A missing disk neither blocks the boot nor lets k3s run without it:
  `nofail` and a 30 s device wait keep the node booting and reachable over
  SSH (no emergency mode), and the drop-in makes the k3s unit fail its
  mount dependency instead of starting on the empty directory below the
  mount point (where it would create a fresh datastore). The drop-in is
  inert for a unit that is not installed; neither change restarts k3s.
- Moving existing data onto the disk is the operator's job; the role never
  copies or deletes data.

## Dependencies

`community.general` and `ansible.posix` from the runner's pinned `ansible`
package; `findmnt`, `lsblk` and `blkid` (util-linux) and the `mkfs` of the
chosen type on the node: `e2fsprogs` for ext4, `xfsprogs` for xfs (not on
every base image; add it to the host step's `extra_packages`). Checked before
any change.
Defaults come from `playbooks/group_vars/all.yml`.

## Variables

Inputs, types and allowed values: [`meta/argument_specs.yml`](meta/argument_specs.yml),
checked by Ansible on role entry; render with `ansible-doc -t role -r roles data_disk`.
