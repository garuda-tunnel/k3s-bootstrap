# Tests

Python tiers share the pinned controller toolchain in `requirements.txt`:

```sh
uv venv
uv pip install -r tests/requirements.txt
```

Run from the repository root. Use a private, short pytest base directory:
shared temporary directories may be swept while tests are running.

Where each tier runs: the lint and controller tiers run on any workstation.
The container tier, the privileged firewall gate, Molecule and the VM tiers
run on a dedicated disposable stand host with nested KVM
(garuda-stand or a GCP test VM), never a workstation. Rsync the checkout
there and set up this venv there. The
container fixture loads kernel modules into the Docker host.

```sh
test_tmp=$(mktemp -d)
.venv/bin/ansible-lint
.venv/bin/black --check tests
.venv/bin/pylint tests
.venv/bin/vulture tests
.venv/bin/pytest tests/controller --basetemp="$test_tmp/controller"
```

The Python static checks follow this repository's existing toolchain.
There is no coverage/mutation run over Python test helpers: production
Ansible executes in subprocesses.

## Controller tier (`controller/`)

`test_input_guards.py` launches the installed `infra.k3s.host` against an
unreachable documentation address and reads the JSON callback. Rejections
must fail in `Inputs`, before any later play reaches the target. Accepted
cases must reach the later SSH failure. The former module's host input
validation lives here; Jinja/connection validation and vars transport belong
to `ansible-role`. There is no longer a root OpenTofu interface/output tier.
The addon playbooks have no `Inputs` play: their `test_addon_inputs_*` cases
require the refusal before any task reaches the target.

Other controller tests cover collection resolution, documented role entry
points, and AppArmor policy transformation, validation and ownership.
`launch.py` installs the working tree once per session with
`ansible-galaxy collection install --no-deps`; tests that modify a role install
an isolated copy. It uses the same `ansible.cfg`, inventory shape and
`-i inventory.json --limit @limit -e @vars.json` form as the runner.

### Required firewall packet-verdict gate: dedicated stand only

Ordinary controller runs may skip the namespace-dependent firewall cases.
The privileged required gate must run in a disposable network namespace
on the dedicated disposable stand described above, **not** on a workstation:

```sh
firewall_tmp=$(mktemp -d)
sudo unshare --net -- env K3SB_FIREWALL_REQUIRED=1 \
  "$PWD/.venv/bin/pytest" -q \
  tests/controller/test_firewall_policy.py::test_managed_firewall_packet_verdicts \
  --basetemp="$firewall_tmp/pytest"
```

It renders the production nftables template and checks packet verdicts
for peers, API sources, cluster networks, foreign sources and loopback.
Needs `unshare`, `ip`, `nft` and root network namespace privileges.

## Container tier (`container/`): dedicated stand only

Run on the dedicated disposable stand only (see the top of this file). The controller reaches
disposable systemd containers over SSH; no repository
or Ansible installation is copied to the target. `run_playbook` calls
`infra.k3s.host` through `launch.py`. Tests cover host preflight, additive
access, fresh-login gating, SSH hardening and rollback, kernel modules/sysctls,
extra packages, root-layout refusals and native AppArmor userspace parsing.

`test_chain_apply.py` runs real OpenTofu applies of the selected `ansible-role` release
with this working tree as the collection source. It checks no private-key
contents enter state/output, and a generation-forced reapply reports
`changed=0` with root login already disabled.
Supply the runner source explicitly (a git URL with its release tag, or a
checkout on the stand that has the tag):

```sh
test_tmp=$(mktemp -d)
K3SB_ANSIBLE_ROLE_SOURCE='git::https://github.com/garuda-tunnel/ansible-role.git?ref=v1.0.1' \
  K3SB_CONTAINER_IMAGE=ubuntu:26.04 \
  .venv/bin/pytest -v tests/container --basetemp="$test_tmp/container"
```

Repeat with `K3SB_CONTAINER_IMAGE=debian:13` for the other supported distro.
The fixture needs privileged Docker, OpenTofu, `uv`, SSH, and `/lib/modules`
matching the running kernel, with `br_netfilter`, `overlay` and `wireguard`
available. It loads these host kernel modules in a disposable helper, mounts
the module tree read-only, and sets bridge sysctls in the test network
namespace. Kernel module loading persists on the Docker host.
The fixture includes `iproute2` so Ansible can gather the real local-address
facts needed by the installed-server peer check.

AppArmor tests only parse (`-QTK`); they never load policy into the shared
kernel. The image masks `apparmor.service` to prevent boot-time loading.
Containers and ephemeral controller keys are cleaned up at session end.
`SystemdHost` exposes `host` (testinfra Docker backend), `container_id`,
`ssh_port` (loopback), and `key_path`.

Preflight cases needing `k3s_config`, `k3s_version` or `head` run
`infra.k3s.k3s --tags preflight` (`test_preflight_k3s.py`); the second
container is the inventory host `head`. Its firewall CIDR cases first apply
`infra.k3s.host` with tags `preflight,access,firewall` to load a real managed
firewall, and remove it afterwards.

`test_data_disk.py` runs `infra.k3s.data_disk` as root and checks its
refusals (a non-block device, data under an unmounted mount path, xfs without
`xfsprogs`) leave `/etc/fstab`, the mounts and the k3s units unchanged. The
container has no disk to format; formatting and mounting are proven by
Molecule. The fstab line and the k3s unit drop-ins come from the real role
tasks run on the controller (`controller/test_data_disk_units.py`).

`test_kube_vip_chain.py` runs `host`, `kube_vip`, `k3s` (initial) and `host`
again on a container of its own (the full `host` run disables root SSH); the
`k3s` and `readiness` roles skip themselves in Docker, so it proves the
preflights accept the kube-vip manifest, not k3s applying it (Molecule `ha`
proves that and the VIP failover).

## Molecule and VM tiers

Molecule converges every node as the chain `infra.k3s.host` then
`infra.k3s.k3s` ([molecule/README.md](../molecule/README.md)); the VM tier
applies the same chain through the selected ansible-role release
([vm/README.md](vm/README.md), needs `K3SB_ANSIBLE_ROLE_SOURCE`). They run
only on the dedicated disposable stand with Vagrant/libvirt, never on a
developer laptop; do not enable `K3SB_VM_TESTS`
for local runs. An ordinary whole-suite pytest run leaves VM tests opt-in.
