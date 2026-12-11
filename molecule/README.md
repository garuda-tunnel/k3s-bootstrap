# Molecule scenarios

Role-level tests on real VMs (Ubuntu 26.04 or Debian 13; Vagrant over
libvirt). Every converge of a node is a caller's chain of two ansible-role
runs: `infra.k3s.host`, then `infra.k3s.k3s` once the host step passed
(`shared/tasks/apply.yml`); `ha` adds the addon runs `infra.k3s.data_disk`
and `infra.k3s.kube_vip` between them. Each run is launched from the controller the way
`tests/launch.py` (and ansible-role) does: the working tree installed with
`ansible-galaxy collection install --no-deps`, then `ansible-playbook <fqcn>`
with a static inventory of every scenario VM (the joining nodes delegate to
their `head` by inventory name), `--limit` on the node and the step's inputs
as `-e @vars.json`. `shared/vars/module_vars.yml` holds one input set per
step. A launch is judged by its own PLAY RECAP
(`shared/tasks/launch.yml`), so Molecule's idempotence step sees every
change. The verifier is Ansible
(`verify.yml` per scenario), not testinfra. Manual, never in CI; for the
module-level tier see `tests/vm/README.md`.

## Scenarios

Each runs `create, prepare, converge, idempotence, verify, destroy`.
`shared/prepare.yml` authorizes one ephemeral controller key on every VM,
so a node and its head share one `ssh_private_key_file`. Refusals use
`shared/tasks/reject.yml`: the failing task (never its message) and an
unchanged scenario snapshot.

Non-empty `cluster_cidrs` is covered by the controller tier
(`tests/controller/test_input_guards.py`); the `cluster-cidr`/`service-cidr`
check against the live managed firewall by the container tier
(`tests/container/test_preflight_k3s.py`). The VM scenarios add no runtime case.

| Scenario | VMs | What it proves |
|---|---|---|
| `default` | 1 | `initial` on embedded etcd: etcd datastore with no `state.db`, collection-owned config (including the `flannel-backend: wireguard-native` default, which a `k3s_config` override wins over) and node-type marker, no token in the collection's files, kubeconfig group (the inventory user reads the node list with it, but not `config.yaml`, and cannot list the `0710` directory), restart survival, no-op reconverge, config-change restart without reinstall, bounded failure with a journal tail and no marker written. Readiness negatives: a world-readable kubeconfig, a stopped unit (bounded by a 30 s timeout) and a foreign CA (fails at once). Preflight refusals are tested in `tests/container`. AppArmor: extended `runc` attachment with the distro ABI/body unchanged, real parser validation and disable symlink, standard boot ordering, service reload and direct package-style parsing preserve our loaded policy (kernel per-profile sha256), disabled input restores stock without changing live containerd policy, obsolete v0.3.1 profile/unit/stamp and wants symlink are removed, AppArmor off removes our files, and an interrupted load is reconciled. On kernels restricting unconfined, a new RuntimeDefault container's init process must run plain `cri-containerd.apparmor.d (enforce)` without `//&`. |
| `firewall` | 1 | The managed nftables gate: SSH stays reachable, the API and etcd ports answer on loopback and from the trusted controller but time out (not refuse) from it once untrusted; node trust alone grants the API, etcd and kubelet ports; API trust alone grants none of kubelet; foreign nft tables survive managed and off mode, an invalid ruleset is refused before replacing the live table, enabled UFW and UFW chains left loaded are rejected, and off mode is refused while the module unit file or table exists, then passes after the manual cleanup (unit, ruleset and table removed). |
| `cluster` | 3 | `initial`, `server` and `agent` joined through the initial node as head, every node behind the managed firewall over the default wireguard-native backend (peers and controller on 192.168.122.0/24; node trust carries the joiners' API traffic), converged at `-vvv`: three Ready nodes, two control-plane; no bootstrap token left on the head; the join token file `0600` root and unreadable to the SSH user; config directory `0710` on the server and `0700` on the agent, which has no `k3s.yaml`; the agent Ready again after a restart with its token deleted; joined re-runs change nothing and run no token task; no token secret in any controller output; re-applying the head with `node_trusted_cidrs` covering no peer is refused by the converge-time peer-coverage guard naming a peer address, and the head converges again after the restore. |
| `host` | 1 | Host role and reboot handler: a seeded `/run/reboot-required` on a first install gives one reboot before k3s is installed (boot id changes, request cleared, the idempotence converge reports no change), the extra package `jq` from `extra_packages` is installed, kernel modules and sysctls effective, persisted and surviving that reboot and a k3s restart, a nonexistent module refused before any change, an installed node never rebooted (an etcd datastore is never pristine, so the reboot gate never depends on the marker), and root filesystem growth without data loss. |
| `ha` | 4 | The documented addon chain on three servers behind a kube-vip VIP plus one agent, every node on its own data disk (`/dev/vdb`): each node runs `host` -> `data_disk` -> `kube_vip` (servers; interface from the node's default route) -> `k3s`, the joiners through the initial node as head at `join_address: <VIP>`, the servers with the VIP in `tls-san`, `flannel-backend: none` and `readiness: registered`. Proves: the k3s data directory is `/dev/vdb ext4` and required by the k3s unit (`RequiresMountsFor`) on every node; four registered nodes, three control-plane, none Ready (no CNI); the joiners' `server` is the VIP; the API answers at the VIP from the controller; stopping k3s on the VIP holder moves the VIP to another server within 60 s, and the controller, the remaining servers and the agent still reach the API through it; a canary written into the data disk after the first converge survives the idempotence converge (no reformat). The VIP is `K3SB_HA_VIP` (default `192.168.122.250`, inside the libvirt default DHCP range); `prepare.yml` refuses it while anything answers ping there. |
| `recovery` | 3 | An agent join that fails after its bootstrap token was minted (unknown pin) still deletes the token on the head, and the converge retries it as a first install; the module adopts a legacy upstream etcd install (`--cluster-init`) without re-running the installer, keeping its CA, datastore, data and flannel backend (the caller pins `vxlan`, as preflight requires for an installed server). |

The `default` AppArmor verifier also probes an explicitly `Unconfined`
pod on **every kernel**: PID 1 must be `runc (unconfined)`. This proves
embedded-runc attachment even on older kernels where RuntimeDefault would
be unstacked without the fix. It reboots once without reconverging, compares
the boot-loaded runc sha256 to the module-loaded policy, and repeats fresh
Unconfined and (when the restriction sysctl is 1) RuntimeDefault probes.

## Prerequisites

- libvirt (`qemu-system-x86`, `libvirt-daemon-system`) with `/dev/kvm`
  and the `default` libvirt network active.
- Run on a dedicated disposable stand host with nested KVM
  (garuda-stand or a GCP test VM), never a workstation. `ha` alone runs four
  2 GB guests and needs about 9 GB of free RAM; plan concurrent scenarios
  accordingly.
- Vagrant 2.4.9 with the `vagrant-libvirt` plugin 0.12.2 and one of the
  boxes below imported. Every scenario reads the box and its pin from
  `K3SB_BOX` / `K3SB_BOX_VERSION` (defaults in `molecule/*/molecule.yml`,
  same variables as `tests/vm`):

  | Host | `K3SB_BOX` | `K3SB_BOX_VERSION` |
  |---|---|---|
  | Ubuntu 26.04 (default) | `cloud-image/ubuntu-26.04` | `20260927.0.0` |
  | Debian 13 | `cloud-image/debian-13` | `20260914.2601.0` |
- Your user in the `libvirt` group. A session opened before joining it
  does not carry the group yet, so run every command through
  `/usr/bin/sg libvirt -c '...'` (the full path; bare `sg` may be shadowed).
- `TMPDIR` and `VAGRANT_HOME` on a disk with room: a small tmpfs `/tmp`
  cannot hold the box images, for example
  `TMPDIR=/var/tmp/k3sb-vm-tmp VAGRANT_HOME=$HOME/.vagrant.d`.
- An activated venv with molecule and Ansible installed:
  `uv venv && uv pip install -r tests/requirements.txt`, then
  `source .venv/bin/activate` inside the `sg` command.
- The `community.vagrant` collection, which the molecule-plugins Vagrant
  driver calls: `ansible-galaxy collection install community.vagrant:1.0.1`.

## Inner loop

Keep the VMs up and iterate on one scenario (replace `<scenario>`):

```sh
/usr/bin/sg libvirt -c 'cd <repo> && source .venv/bin/activate && \
  TMPDIR=/var/tmp/k3sb-vm-tmp VAGRANT_HOME=$HOME/.vagrant.d \
  molecule converge -s <scenario>'
# then, as often as needed:  molecule verify -s <scenario>
# shell into a VM:           molecule login -s <scenario> -h <instance>
```

`molecule converge` creates the VMs on first use and keeps them;
re-running it re-applies both playbooks. Finish with
`molecule destroy -s <scenario>`.

## Full run

```sh
/usr/bin/sg libvirt -c 'cd <repo> && source .venv/bin/activate && \
  TMPDIR=/var/tmp/k3sb-vm-tmp VAGRANT_HOME=$HOME/.vagrant.d \
  timeout -k 120 7200 molecule test -s <scenario>'
```

The scenario runs the whole sequence and destroys its VMs at the end.
Every apply is two playbook runs (each with its own `Inputs` and
`Preflight`), so `default` and `host` need more than the former 45 minutes
on a loaded stand; the timeout only bounds a hung run.
`cluster`, `recovery` and `ha` take the longest (three or four VMs, real joins).

## Manual workload verification on restricted kernels

The default verifier proves runc attachment unconditionally and asserts
that a new RuntimeDefault container has no stacked label when
`kernel.apparmor_restrict_unprivileged_unconfined=1` (stacking affects Ubuntu
7.0.0-41 and later; the sysctl also exists on older kernels). Both probes
run before and after a reboot. It does not exercise every image or recreate existing
pods. After applying the fix and recreating affected pods, also verify
sibling signals and any workload previously attaching to a host profile:

```sh
kubectl exec <pod> -- sh -c 'sleep 30 & kill $!; echo rc=$?'
dmesg | grep -i apparmor | tail
```

Expect `rc=0` and no new denial. Consumer end-to-end tests should cover
their own database, routing and VPN images; the generic module does not
embed consumer-specific workloads.

## Leftover cleanup

An interrupted run can leave VMs behind. Domains are named
`k3sb-molecule-*`. Prefer `molecule destroy -s <scenario>`; if that
cannot find them, remove only those domains:

```sh
/usr/bin/sg libvirt -c 'virsh -c qemu:///system list --all | grep k3sb-molecule'
/usr/bin/sg libvirt -c 'virsh -c qemu:///system destroy <domain>; \
  virsh -c qemu:///system undefine <domain> --remove-all-storage'
```
