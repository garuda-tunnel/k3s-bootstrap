# Collection playbooks

The supported launcher is `ansible-role` v1.0.0. It installs the collection
with `--no-deps` and launches its FQCN with a static inventory, a limit file
and JSON extra vars:

```sh
ansible-playbook infra.k3s.host -i inventory.json --limit @limit -e @vars.json
ansible-playbook infra.k3s.k3s -i inventory.json --limit @limit -e @vars.json
ansible-playbook infra.k3s.data_disk -i inventory.json --limit @limit -e @vars.json
ansible-playbook infra.k3s.kube_vip -i inventory.json --limit @limit -e @vars.json
```

All plays target `hosts: all`: the inventory has no custom groups. Top-level
extra vars override host vars and cannot be replaced by `set_fact`.
Connection settings come exclusively from the inventory; the permanent
administrator is its `ansible_user`, not an extra var.

## `host`: plays in order

| Play | User | Tags | Responsibilities |
|---|---|---|---|
| `Inputs` | Controller checks, then an SSH probe | `always` | [`inventory`, entry `host`](../roles/inventory/README.md): validate before changes; select the connection user. |
| `Preflight` | Selected existing administrator or bootstrap account | `preflight` | [`preflight`, entry `host`](../roles/preflight/README.md): supported host, firewall conflicts, sysctls, k3s presence, peers, modules and root layout. |
| `Access` | Selected connection user | `access` | [`access`](../roles/access/README.md): administrator account, additive keys, validated sudoers. |
| `Verify new access` | Permanent administrator | `access`, `ssh_hardening` | Reset SSH, require a fresh key-only login and passwordless sudo with the host's own SSH trust settings. |
| `Host` | Permanent administrator | Per role | [`ssh_hardening`](../roles/ssh_hardening/README.md), [`host`](../roles/host/README.md), [`firewall`](../roles/firewall/README.md); flush any pristine-host reboot last. |

`Host` has an `always` pre-task selecting the permanent administrator.
Keep `preflight` in tagged host runs: host roles consume its verified facts.
SSH hardening flushes its own handlers first; the reboot is not queued
until the later host role, so it cannot interrupt that SSH configuration block.

Role input schemas live next to each role in `meta/argument_specs.yml`.
Shared defaults/constants belong to `group_vars/all.yml`. Every play except
`Inputs` uses the documented play-level become exception in `AGENTS.md`.

## `k3s`: plays in order

| Play | User | Tags | Responsibilities |
|---|---|---|---|
| `Inputs` | Controller checks, then an SSH probe | `always` | [`inventory`, entry `k3s`](../roles/inventory/README.md): `head` is another inventory host, exact pin, reserved `k3s_config` keys; select the connection user. |
| `Preflight` | Selected connection user | `preflight` | [`preflight`, entry `k3s`](../roles/preflight/README.md): installation class, flannel backend, downgrade, `k3s_config` CIDRs against the live managed firewall, head and cluster identity. |
| `K3s` | Permanent administrator | `k3s` | [`k3s`](../roles/k3s/README.md): AppArmor, config, join token from the head, install, unit, marker. |
| `Readiness` | Permanent administrator | `readiness` | [`readiness`](../roles/readiness/README.md): unit active, node Ready (or registered), kubeconfig protection. |

Run it after `host` on the same nodes. Tasks for the head are delegated to the
inventory host named by `head` (`delegate_to`) with its own inventory
connection; put it in the inventory and `--limit` the run to the targets.
Keep `preflight` in tagged runs: the `k3s` role asserts its facts.

## `data_disk`

One play, `Data disk` (permanent administrator, no tags, no facts):
[`data_disk`](../roles/data_disk/README.md) validates its inputs on the
controller, refuses an unsafe device or mount path, then formats and mounts the
disk. Run it after `host` and before `kube_vip` and `k3s`.

## `kube_vip`

One play, `Kube-vip` (permanent administrator, no tags, no facts):
[`kube_vip`](../roles/kube_vip/README.md) validates its inputs on the
controller and writes the kube-vip manifest into the k3s server manifests
directory. Limit it to the server nodes; run it after `data_disk` and before
`k3s`, which applies the manifest when it starts.

## Firewall off mode

`firewall_mode: off` never removes rules. Preflight refuses it while
`/etc/systemd/system/k3s-bootstrap-firewall.service` or the
`inet k3s_bootstrap` table exists, and fails if `nft` is missing while that
unit or `/etc/k3s-bootstrap/firewall.nft` exists. Explicit operator cleanup:
`systemctl disable --now k3s-bootstrap-firewall`,
`nft destroy table inet k3s_bootstrap`, delete the unit and ruleset,
then `systemctl daemon-reload`.
