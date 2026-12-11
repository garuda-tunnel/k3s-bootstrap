# Role `kube_vip`

Writes the kube-vip manifest to
`/var/lib/rancher/k3s/server/manifests/kube-vip.yaml` (root, `0600`). k3s
applies that directory when it starts and keeps watching it, so the VIP comes
up with the first server and a re-run with changed inputs is picked up live.
Run by `playbooks/kube_vip.yml` on server nodes only (initial and server; the
caller limits it), after `data_disk` and before `k3s`.

## Manifest

The shape of the `kube-vip manifest daemonset`/`rbac` output of the pinned
version: a `kube-system` DaemonSet on host network, ARP mode, control-plane
load balancing only (`cp_enable: "true"`, `svc_enable: "false"`), leader
election with lease 5 s / renew 3 s / retry 1 s, the control-plane
`nodeSelector`, tolerations for every `NoSchedule`/`NoExecute` taint, and a
ServiceAccount, ClusterRole and ClusterRoleBinding named `kube-vip`.

One addition: `KUBERNETES_SERVICE_HOST=127.0.0.1` and `KUBERNETES_SERVICE_PORT=6443`
point kube-vip's in-cluster client at its own node's API server. `systemctl stop k3s`
leaves the containers running, and through the `kubernetes` Service kube-vip would
keep renewing its lease via the other servers, holding the VIP with no API server
behind it. Bound to the local API server, it loses the lease within the renew
deadline and another server takes the VIP.

## Invariants

- Never starts or restarts k3s.
- Writes only regular files into `server/manifests/`: preflight of `host` and
  `k3s` does not count such a directory as an existing k3s install (see
  [`roles/preflight/README.md`](../preflight/README.md)), but a subdirectory or
  symlink there, or anything else under `server/`, would make it refuse the node.
- The image is pinned by digest (`kube_vip_image` in
  `playbooks/group_vars/all.yml`, the OCI index digest of the tag). Bump the tag
  and the digest together; Renovate does not run on this repository.
- The joiners reach the API through the VIP only when the caller passes it as
  `join_address` to `k3s` and lists it in the servers' `tls-san`.

## Variables

Inputs, types and allowed values: [`meta/argument_specs.yml`](meta/argument_specs.yml),
checked by Ansible on role entry; render with `ansible-doc -t role -r roles kube_vip`.
