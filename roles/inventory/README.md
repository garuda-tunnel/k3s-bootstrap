# Role `inventory`

Runs in the per-target `Inputs` play, tag `always`. No dynamic inventory:
`ansible-role` supplies target/delegation hosts and their SSH connection data.
Validation and controller helpers change no host.

## Entry points

- `host`: argument-spec types/choices plus asserts for nonblank users/keys,
  package names, parseable CIDRs, and managed firewall trust requirements.
  Then the shared connection checks.
- `k3s`: argument-spec types/choices plus asserts that `head` matches the
  node type and names another inventory host (never the target itself),
  that `k3s_version` is an exact pin, the readiness duration format, and
  that `k3s_config` sets no reserved key (`vars/main.yml`, also as `key+`).
  Derives `inventory_readiness_seconds`, then the shared connection checks.

`tasks/connection.yml` checks that modules from the required collections
resolve in the runner's toolchain, parses `connection_timeout`, and refuses
root as the inventory administrator. It does not duplicate the runner's
requirements pin assertion; `meta/runtime.yml` declares the minimum core.

The read-only SSH probe uses Ansible's connection plugin and the target's
inventory trust/key settings, including inherited SSH arguments. A failed
probe selects `bootstrap_user`; a successful probe keeps the administrator,
so already-hardened nodes do not need root SSH access. No ignore applies
to later host connections or to the fresh-access gate.

## Facts and dependencies

Sets per-target `inventory_ssh_user`, `inventory_connection_seconds` and
`inventory_connection_user`, then `ansible_user` to the selected connection.
Later plays read these facts directly; they are not controller host vars.
The k3s entry also derives `inventory_readiness_seconds`.
Defaults come from `playbooks/group_vars/all.yml`.

## Variables

Inputs, types and allowed values: [`meta/argument_specs.yml`](meta/argument_specs.yml),
enforced by Ansible on role entry (`host`/`k3s`).
Render with `ansible-doc -t role -r roles inventory`.
