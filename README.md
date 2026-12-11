# infra.k3s

Generic Ansible collection for preparing Ubuntu 26.04 and Debian 13 hosts
for k3s over SSH. Ansible runs on the controller, not on the target.
This replaces the former k3s-bootstrap OpenTofu module with separate
playbooks that callers compose through `ansible-role`.

| Playbook | Inputs | Order |
|---|---|---|
| `infra.k3s.host` | `node_type`, `authorized_keys`, firewall CIDRs; optional `extra_packages`, `bootstrap_user` and host tuning ([details](#the-host-operation)) | First, on every node. |
| `infra.k3s.data_disk` | `data_disk_device`; optional `data_disk_fstype`, `data_disk_mount` ([details](#the-data-disk-addon)) | Optional, after `host`, before anything writes k3s data. |
| `infra.k3s.kube_vip` | `kube_vip_address`, `kube_vip_interface`; optional `kube_vip_image` ([details](#the-kube-vip-addon)) | Optional, servers only, after `data_disk` and before `k3s`. |
| `infra.k3s.k3s` | `node_type`, `k3s_version`; joiners need `head`, optionally `join_address`; optional `k3s_config`, `readiness` ([details](#the-k3s-operation)) | Last, initial server before joiners. |

A caller chains one `ansible-role` call per playbook with `depends_on`.
On server types (`initial` and `server`), the kubeconfig is
`/etc/rancher/k3s/k3s.yaml` and its API endpoint is `https://127.0.0.1:6443`.
Agents have neither a local API server nor this kubeconfig.

## Usage

Use [`ansible-role`](https://github.com/garuda-tunnel/ansible-role) v1.0.1.
The examples use the collection's immutable `v1.0.0` tag; for development use
an absolute local collection path without `ref`. Replace the example addresses,
public keys, interface and disk names with your own. Secret values never go in HCL.

### Single node

```hcl
locals {
  collection = {
    source = "git+https://github.com/garuda-tunnel/k3s-bootstrap.git"
    ref    = "v1.0.0"
  }
  node = {
    node = {
      address              = "192.0.2.10"
      user                 = "admin"
      ssh_private_key_file = "/secure/controller.ed25519"
    }
  }
}

module "host" {
  source = "git::https://github.com/garuda-tunnel/ansible-role.git?ref=v1.0.1"

  collection = local.collection
  playbook   = "infra.k3s.host"
  hosts      = local.node
  limit      = ["node"]
  generation = "instance-0001"
  vars = {
    node_type          = "initial"
    authorized_keys    = ["ssh-ed25519 AAAA... admin@example.net"]
    cluster_cidrs      = ["10.42.0.0/16", "10.43.0.0/16"]
    api_trusted_cidrs  = ["203.0.113.10/32"]
    node_trusted_cidrs = [] # Add peer trust before introducing joiners.
  }
}

module "k3s" {
  source = "git::https://github.com/garuda-tunnel/ansible-role.git?ref=v1.0.1"

  collection = local.collection
  playbook   = "infra.k3s.k3s"
  hosts      = local.node
  limit      = ["node"]
  generation = "instance-0001"
  vars = {
    node_type   = "initial"
    k3s_version = "v1.36.5+k3s1"
  }
  depends_on = [module.host]
}
```

### Three servers, API VIP, agent and data disks

This chain prepares all four hosts, mounts their disks, writes kube-vip on the
three servers and installs the initial server, two joining servers, then the
agent. Each call includes only its execution host and, for joins, the head it
delegates to; every call sets `limit`. Changing one host's connection data must
not invalidate unrelated calls.

The example leaves CNI installation to the caller (`flannel-backend: none`,
`readiness: registered`). Nodes become Ready only after a CNI is installed.
Use the same `generation` across the chain and change it when rebuilding hosts.

```hcl
locals {
  collection = {
    source = "git+https://github.com/garuda-tunnel/k3s-bootstrap.git"
    ref    = "v1.0.0"
  }
  addresses = {
    s0 = "192.0.2.10"
    s1 = "192.0.2.11"
    s2 = "192.0.2.12"
    a0 = "192.0.2.13"
  }
  hosts = {
    for name, address in local.addresses : name => {
      address              = address
      user                 = "admin"
      ssh_private_key_file = "/secure/controller.ed25519"
    }
  }
  servers    = toset(["s0", "s1", "s2"])
  vip        = "192.0.2.100"
  generation = "cluster-0001"
  k3s = {
    k3s_version = "v1.36.5+k3s1"
    readiness   = "registered"
  }
  server = merge(local.k3s, {
    k3s_config = {
      tls-san                = [local.vip]
      flannel-backend        = "none"
      disable-network-policy = true
    }
  })
}

module "host" {
  source   = "git::https://github.com/garuda-tunnel/ansible-role.git?ref=v1.0.1"
  for_each = local.hosts

  collection = local.collection
  playbook   = "infra.k3s.host"
  hosts      = { (each.key) = each.value }
  limit      = [each.key]
  generation = local.generation
  vars = {
    node_type          = each.key == "s0" ? "initial" : (contains(local.servers, each.key) ? "server" : "agent")
    authorized_keys    = ["ssh-ed25519 AAAA... admin@example.net"]
    cluster_cidrs      = ["10.42.0.0/16", "10.43.0.0/16"]
    api_trusted_cidrs  = ["203.0.113.10/32"]
    node_trusted_cidrs = [for host in local.hosts : "${host.address}/32"]
  }
}

module "data_disk" {
  source   = "git::https://github.com/garuda-tunnel/ansible-role.git?ref=v1.0.1"
  for_each = local.hosts

  collection = local.collection
  playbook   = "infra.k3s.data_disk"
  hosts      = { (each.key) = each.value }
  limit      = [each.key]
  generation = local.generation
  vars       = { data_disk_device = "/dev/vdb" }
  depends_on = [module.host]
}

module "kube_vip" {
  source   = "git::https://github.com/garuda-tunnel/ansible-role.git?ref=v1.0.1"
  for_each = local.servers

  collection = local.collection
  playbook   = "infra.k3s.kube_vip"
  hosts      = { (each.key) = local.hosts[each.key] }
  limit      = [each.key]
  generation = local.generation
  vars       = { kube_vip_address = local.vip, kube_vip_interface = "eth1" }
  depends_on = [module.data_disk]
}

module "initial" {
  source = "git::https://github.com/garuda-tunnel/ansible-role.git?ref=v1.0.1"

  collection = local.collection
  playbook   = "infra.k3s.k3s"
  hosts      = { s0 = local.hosts.s0 }
  limit      = ["s0"]
  generation = local.generation
  vars       = merge(local.server, { node_type = "initial" })
  depends_on = [module.kube_vip]
}

module "server_1" {
  source = "git::https://github.com/garuda-tunnel/ansible-role.git?ref=v1.0.1"

  collection = local.collection
  playbook   = "infra.k3s.k3s"
  hosts      = { s0 = local.hosts.s0, s1 = local.hosts.s1 }
  limit      = ["s1"]
  generation = local.generation
  vars       = merge(local.server, { node_type = "server", head = "s0", join_address = local.vip })
  depends_on = [module.initial]
}

module "server_2" {
  source = "git::https://github.com/garuda-tunnel/ansible-role.git?ref=v1.0.1"

  collection = local.collection
  playbook   = "infra.k3s.k3s"
  hosts      = { s0 = local.hosts.s0, s2 = local.hosts.s2 }
  limit      = ["s2"]
  generation = local.generation
  vars       = merge(local.server, { node_type = "server", head = "s0", join_address = local.vip })
  depends_on = [module.server_1]
}

module "agent" {
  source = "git::https://github.com/garuda-tunnel/ansible-role.git?ref=v1.0.1"

  collection = local.collection
  playbook   = "infra.k3s.k3s"
  hosts      = { s0 = local.hosts.s0, a0 = local.hosts.a0 }
  limit      = ["a0"]
  generation = local.generation
  vars       = merge(local.k3s, { node_type = "agent", head = "s0", join_address = local.vip })
  depends_on = [module.server_2]
}
```

Connection data belongs to `ansible-role`'s inventory, not playbook vars:
`hosts.<name>.user` is the permanent non-root administrator. `host`, `port`,
`ssh_user`, `ssh_private_key_file`, `host_key_check` and `host_generation`
are no longer collection inputs. The runner owns SSH trust, controller
toolchain pins, inventory, limits, timeout and re-run hashing. It supplies
only implicit `all`/`ungrouped` groups; every collection play targets `all`.
Set `limit` when passing hosts used only for delegation.

The runner has no outputs or destroy action. Removing a call does not undo
host changes. Inputs are public data: pass controller paths to secret files,
never secret values. Join tokens are not inputs, state values or logs.

## The host operation

`Inputs` validates the role arguments and semantic constraints, checks that
the required bundled collections resolve, and probes the inventory user.
It uses that user when already provisioned, otherwise `bootstrap_user`.
`Preflight` refuses unsafe hosts before changes; `Access` creates the
administrator if absent, adds keys without deleting existing distinct keys
and validates passwordless sudo. `Verify new access` requires a fresh
key-only connection and sudo before `Host` hardens SSH, configures kernel
modules/sysctls, grows the root filesystem and manages the firewall.

A requested reboot runs only on a pristine host, before k3s installation.
Nodes with k3s data or a running k3s service are never automatically rebooted.
Root SSH login is disabled only after the new administrator's access works.

### Inputs

Types and required values are enforced by
[`roles/inventory/meta/argument_specs.yml`](roles/inventory/meta/argument_specs.yml)
(`host` entry); defaults live in
[`playbooks/group_vars/all.yml`](playbooks/group_vars/all.yml).
Validation now happens at **apply**, not at OpenTofu plan time.

| Input | Default | Purpose |
|---|---|---|
| `node_type` | Required | `initial`, `server` or `agent`; also selects firewall/peer checks. |
| `authorized_keys` | Required | Nonempty list of nonblank public keys for the inventory user. |
| `bootstrap_user` | `root` | Existing SSH account for a fresh host. |
| `sysctls` | `{}` | Additional persistent sysctls; k3s-owned values cannot be overridden. |
| `kernel_modules` | `[]` | Additional modules besides `br_netfilter`, `overlay` and `wireguard`. |
| `extra_packages` | `[]` | Apt packages to install, not remove; `qemu-guest-agent` also starts its service. |
| `firewall_mode` | `managed` | Isolated nftables table, or `off` to leave host rules untouched. |
| `api_trusted_cidrs` | `[]` | Operator/controller sources allowed to the API and etcd. |
| `node_trusted_cidrs` | `[]` | Peer node source networks; required for managed server/agent nodes. |
| `cluster_cidrs` | `[]` | Pod/service networks; required on every managed node. |
| `grow_root_filesystem` | `true` | Grow ext4/xfs on a direct root disk partition; otherwise set false. |
| `connection_timeout` | `5m` | Positive integer plus `s`, `m` or `h`, for SSH/reboot probes. |

Managed firewall rules and the peer-coverage guard are documented in
[`roles/firewall/README.md`](roles/firewall/README.md) and
[`roles/preflight/README.md`](roles/preflight/README.md).
An initial server also needs peer trust once joiners exist. `off` does not
remove an existing managed firewall: clean it up explicitly first.
The installed-server peer guard uses Ansible network facts; targets need
`ip` (`iproute2` on both supported distributions) to collect local addresses.
The host operation does not read `k3s_config`; k3s-specific checks belong to
the separate k3s operation.

## The k3s operation

`Inputs` validates the `k3s` entry of the `inventory` role (the head is another
inventory host, the pin is exact, reserved `k3s_config` keys are refused) and
selects the connection user as the host operation does. `Preflight` refuses an
unsafe k3s change before anything changes: a conflicting installation, a
downgrade, a silent flannel backend switch, `cluster-cidr`/`service-cidr`
outside the networks the live managed firewall trusts, and a head that is
unreachable, not an initialised server or of another cluster. `K3s` installs
the pin, reads the join token from the head over SSH (`no_log`) and starts the
unit; `Readiness` waits for the node.

| Input | Default | Purpose |
|---|---|---|
| `node_type` | Required | `initial` bootstraps embedded etcd; `server`/`agent` join through `head`. |
| `head` | None | Inventory name of a running server (not the target); required for `server`/`agent`, forbidden for `initial`. |
| `join_address` | head's inventory address | Join URL host (`https://<join_address>:6443`), for example a VIP or a mesh address; IPv6 bracketed. |
| `k3s_version` | Required | Exact pin such as `v1.33.0+k3s1`. |
| `k3s_config` | `{}` | Extra k3s config keys; collection-owned and cluster-reset keys refused. |
| `apparmor_container_profile_fix` | `true` | See [`roles/k3s/README.md`](roles/k3s/README.md). |
| `readiness` | `ready` | `ready` waits for the Ready condition; `registered` only for the Node object (a CNI installed later). |
| `readiness_timeout` | `10m` | Bound of the service start and the readiness checks. |
| `connection_timeout` | `5m` | Bound of the SSH probe and the join-address API wait. |
| `bootstrap_user` | `root` | Fallback connection user when the inventory user does not answer. |

Types: [`roles/inventory/meta/argument_specs.yml`](roles/inventory/meta/argument_specs.yml)
(`k3s` entry). Pass the head as an inventory host of the same `ansible-role`
call and `limit` the run to the target: its tasks are delegated to the head.
Apply the host operation first: with a managed firewall the k3s preflight
refuses a `cluster-cidr`/`service-cidr` of `k3s_config` (also as `key+`) that the
live firewall does not trust, so list them in `cluster_cidrs`. A CIDR covered by
`node_trusted_cidrs` is accepted too: the firewall trusts it the same.

## The data disk addon

`infra.k3s.data_disk` formats an empty disk (no partition table) and mounts it
by UUID at the k3s data directory, between `host` and `k3s`. It refuses, before
any change, a device that is not an empty block device or already holds
anything but a filesystem of the requested type, and a mount path that already
holds data on the root disk: move that data first. The fstab entry uses `nofail`
and `x-systemd.device-timeout=30s` (a node without its disk still boots), and
the k3s units get a drop-in that
`RequiresMountsFor` the mount path, so k3s does not start without the disk. Details:
[`roles/data_disk/README.md`](roles/data_disk/README.md).

| Input | Default | Purpose |
|---|---|---|
| `data_disk_device` | Required | Block device under `/dev/`, preferably `/dev/disk/by-id/...`. |
| `data_disk_fstype` | `ext4` | `ext4` or `xfs`; install `xfsprogs` through the host step's `extra_packages` before choosing `xfs`. |
| `data_disk_mount` | `/var/lib/rancher/k3s` | Mount path (the k3s data directory). |

## The kube-vip addon

`infra.k3s.kube_vip` writes a kube-vip manifest (`kube-vip` v1.3.2, pinned by
digest; ARP, control plane only) into
`/var/lib/rancher/k3s/server/manifests/` of the server nodes, after
`data_disk` and before `k3s`, which applies it on start. It never starts or
restarts k3s. Limit the call to the servers, pass the VIP as `join_address` to
the joiners' `k3s` step and list it in the servers' `tls-san`. A server holds
the VIP only while its own API server answers (kube-vip's leader election talks
to the local API server), so stopping k3s there moves the VIP. Details:
[`roles/kube_vip/README.md`](roles/kube_vip/README.md).

| Input | Default | Purpose |
|---|---|---|
| `kube_vip_address` | Required | IPv4 VIP of the API. |
| `kube_vip_interface` | Required | Interface name (`^[a-zA-Z0-9_.-]{1,15}$`) the VIP is announced on. |
| `kube_vip_image` | the pinned `v1.3.2@sha256:...` | Image; bump tag and digest together. |

## Adoption from v0.4.0

The packaging change preserves on-host contents and identifiers, including
`/var/lib/k3s-bootstrap/installed`, `/etc/k3s-bootstrap/firewall.nft`,
`k3s-bootstrap-firewall.service`, `/etc/sysctl.d/90-k3s-bootstrap.conf`,
the `inet k3s_bootstrap` table, and token description prefix. Existing
administrator accounts keep their UID, home and primary group.
Do not rename or delete these artifacts to migrate packaging.

The first collection host run reconnects as the existing administrator
even when bootstrap root access is already disabled. A converged host must
report `changed=0` for both playbooks; installed-node adoption with the
host/k3s chain still requires the dedicated stand gate before release.

### Flannel migration

Packaging is not permission to change an installed cluster's network backend.
Keep an existing VXLAN backend explicit; see the preserved
[existing-cluster operations](roles/k3s/README.md#existing-cluster-operations)
for coordinated backend changes, token backup and agent recovery.

## Development

The git release tag is the version; `galaxy.yml` deliberately contains
`version: 0.0.0`. Dependencies are supplied by the runner's pinned Ansible
package, not installed from collection dependencies.

See [`playbooks/README.md`](playbooks/README.md) for execution order and
[`tests/README.md`](tests/README.md) for the gates. Lint and the controller
tier run anywhere; the container tier, the firewall verdict gate, Molecule and
the VM tiers run on a dedicated disposable stand host with nested KVM
(garuda-stand or a GCP test VM), never a workstation.
