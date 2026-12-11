# AGENTS.md

Rules for humans and automated agents working in this repository.

## Ground rules

- Agents must follow the organization-wide coding rules:
  https://github.com/GFN-CIS/coding-agent-public-rules
  (that repository is the source of truth; its text is intentionally
  not copied here).
- Everything in this repository - code, comments, commits, docs and
  test names - is in English.
- This collection is generic: names, charts or profiles of any project that
  consumes it must never appear in code, docs or tests.

- Every Ansible role keeps its documentation next to it: `README.md` (what
  it does and why, invariants, what it reads from other roles) and
  `meta/argument_specs.yml` (its inputs, enforced by Ansible on role entry).
  `playbooks/README.md` only describes the plays and links the roles.

## Architecture rule: Ansible owns the host

- Every host change, check and reboot is an Ansible task reached through
  the collection's `playbooks/`, running on the controller over SSH.
  Ansible itself stays on the controller; its modules execute on the target
  over SSH and manage target packages and files.
- OpenTofu launch glue belongs to the separate `ansible-role` module.
  The ansible-role module launches the playbooks.
  It owns controller toolchain pins, inventory, limits and run hashing.
  Playbooks target `all` and read connection data only from inventory.
  No token variable, input, output, state value or extra-vars entry.
- Preserve legacy on-host names and file contents during migration,
  including the installed marker, firewall files/unit/table, sysctl file
  and token description prefix. A packaging change must not restart or
  reboot installed nodes.

## Documented exceptions

- The `k3s` role and the readiness k3s predicate skip themselves when
  `ansible_virtualization_type == 'docker'`. This deliberately breaks the
  org rule against environment forks in code: k3s cannot run inside the
  container test tier, and no supported host is a Docker container. k3s
  and readiness are proven on VMs by Molecule and `tests/vm`. Do not add
  further environment forks.
- Every host-management play except `Inputs` sets `become: true` at play level, against
  the rule to scope `become` per task: every task of those plays changes or
  reads root-owned host state, so per-task `become` would only repeat it.
  `Inputs` changes no host and never becomes root; controller helpers
  explicitly delegate to localhost without become.
- The readiness role matches `Unauthorized|Forbidden|x509` in kubectl
  stderr: kubectl exits 1 for every error, and these are stable API error
  reasons, not localized prose.

## Review checklist (blocking)

A PR is blocked if it:

- violates coding-agent-public-rules,
- adds consumer-specific code, names or profiles,
- adds host logic to shell instead of Ansible.

## Verification

Use the commands and prerequisites in [tests/README.md](tests/README.md)
and [molecule/README.md](molecule/README.md). The VM tiers are manual and
require dedicated disposable hosts; documentation-only changes do not need
a live infrastructure apply.

Only the controller and lint tiers may run on a developer workstation. The
Docker container tier, the privileged firewall verdict gate, Molecule and the
VM tiers run on a dedicated disposable stand host with nested KVM
(garuda-stand or a GCP test VM), never a workstation. The container
fixture loads `br_netfilter`, `overlay` and `wireguard` into the Docker host's
kernel. Never run them on a workstation, even when Docker is available there.
