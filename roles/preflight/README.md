# Role `preflight`

Refuses an unsupported or unsafe node before any role changes it; the role
itself changes nothing.

The `host` entry runs host capability, firewall/peer, and k3s-presence/data
safety checks. The `k3s` entry (playbook `k3s`) contains version, flannel backend,
firewall CIDR, and head identity checks.
`tasks/k3s_state.yml` is shared because host reboot and peer safety also
need the installation classification. No `host` task reads `k3s_config`,
`k3s_version` or `head`.

## Invariants

- A supported host (`vars/main.yml`: Ubuntu 26.04 or Debian 13, matched by
  `ansible_distribution` and `ansible_distribution_release` codename, so
  point releases stay accepted) with systemd; no caller or foreign sysctl
  that conflicts with
  the k3s-owned bridge sysctls; with `firewall_mode: managed` no enabled ufw
  (config or loaded chains, decided by file content and an exit code, never
  by `ufw status` text) and no running firewalld; with `off` no existing
  module firewall.
- k3s safety: embedded etcd is the only datastore. SQLite and layouts the
  module cannot see (custom `data-dir`/`datastore-endpoint` in units,
  environment or k3s config files; a running k3s without recognisable data)
  are refused. The class of the existing install (`none`, `etcd`, `agent`,
  `sqlite`, `unknown`) must match `node_type`; the marker
  `/var/lib/k3s-bootstrap/installed` records the node type and refuses a
  change. In the `k3s` entry, a downgrade is refused. An installed server (`initial` or
  `server`) whose `k3s_config` sets no `flannel-backend` and that does not
  already run `wireguard-native` is refused instead of being switched
  silently to the module default; the backend in force is the last
  `flannel-backend` of `config.yaml` and `config.yaml.d/*` (absent means
  vxlan), and a caller that sets the key always wins, agents are exempt.
- Peer coverage (`firewall_mode: managed`, `node_type: initial` or
  `server`, install class `etcd`): before the firewall role changes the
  table, every OTHER node's InternalIP addresses (v4 and v6) are read from
  the node's own API (`k3s kubectl get nodes`, as root, through the local
  kubeconfig) and must be contained in `node_trusted_cidrs`; an uncovered
  peer is refused by name and address, with the instruction to add the
  addresses peers send from (their node-ip). The kubeconfig itself is only
  read by k3s in-process, never into the run. A fresh install (class
  `none`), agents (no admin kubeconfig) and `off` mode never run the
  check. When the API does not answer, the run continues with a warning
  instead of failing: converge is the way a stopped k3s is restarted, so a
  refusal here would brick that recovery path; the check runs on the next
  converge.
- Pod and service CIDRs (`k3s` entry, managed firewall table present): every
  CIDR of `k3s_config` `cluster-cidr`/`service-cidr`, the append forms
  `cluster-cidr+`/`service-cidr+` included (comma string or list), must lie in
  what the live firewall trusts for cluster traffic: `cluster_cidrs` or
  `node_trusted_cidrs` of the host step. No table (`off`) checks nothing.
- Addon manifests are not an install: `/var/lib/rancher/k3s/server` counts as
  k3s server data only if it holds anything besides a plain `manifests/`
  directory, or `manifests/` holds anything but regular files (a subdirectory,
  a symlink). So the manifest `infra.k3s.kube_vip` writes before k3s leaves a
  pristine node `none`; `tls/`, a token, a datastore or any other entry keep
  today's classification. The exception needs a complete listing of both
  directories: an unreadable one (`find` reports it in `skipped_paths`) is
  refused, since its contents are unknown.
- The module's own unfinished first install (only module-managed units, no
  marker, no datastore) is `none`, so a failed run can be retried. For
  `initial` a server CA keeps it out of that class: `cluster-init` over
  copied bootstrap data would start a second cluster on another's CA.
- `server` and `agent` (`tasks/head.yml`, delegated to the head): the head is
  reachable and an initialised server (its token file is only `stat`ed);
  any local cluster CA must equal the head's.
- Host capability: every kernel module (`br_netfilter`, `overlay`,
  `wireguard`, `kernel_modules`) is loadable (`modinfo`, nothing
  loaded); with `grow_root_filesystem` (the default) the root is ext4 or
  xfs on a direct
  disk partition, otherwise the node is refused.
- Unit and environment files may hold credentials: they are read with
  `no_log`.

## Dependencies

The shared state checks provide the node facts `preflight_k3s_installed_class`,
`preflight_k3s_pristine` (no k3s data and none running: the only state the
`host` role may reboot), and `preflight_installed_marker`. The `k3s` entry
also provides `preflight_k3s_installed_version`; `host` provides
`preflight_kernel_modules` (every one
checked loadable with `modinfo`) and, with `grow_root_filesystem`, the
verified root layout `preflight_root`, `preflight_root_disk` and
`preflight_root_partn`, read by the `host` and `k3s` roles in the
same run. Reads `k3s_owned_sysctls` and `k3s_marker_path` from
`playbooks/group_vars/all.yml`.

## Variables

Inputs, types and allowed values: `meta/argument_specs.yml`, checked by Ansible on role entry (`host`/`k3s`); render with `ansible-doc -t role -r roles preflight`.
