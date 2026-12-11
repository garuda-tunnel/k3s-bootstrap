"""Render the kube-vip manifest of role ``kube_vip`` on the controller and check its contract.

The template runs through Ansible's real ``template`` action in a throwaway local play, with
the defaults of ``playbooks/group_vars/all.yml``, and the result is parsed as YAML. Whether
kube-vip then holds the VIP is proven on VMs by ``molecule/ha``.
Run with ``pytest tests/controller/test_kube_vip_render.py``.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
GROUP_VARS = ROOT / "playbooks/group_vars/all.yml"
TEMPLATE = ROOT / "roles/kube_vip/templates/kube-vip.yaml.j2"


def render(tmp_path: Path, variables: dict[str, str]) -> list[dict]:
    """Render the role template with group_vars plus ``variables``; return its documents."""
    output = tmp_path / "kube-vip.yaml"
    play = tmp_path / "render.yml"
    play.write_text(
        json.dumps(
            [
                {
                    "hosts": "localhost",
                    "connection": "local",
                    "gather_facts": False,
                    "tasks": [
                        {"ansible.builtin.include_vars": str(GROUP_VARS)},
                        {
                            "ansible.builtin.template": {
                                "src": str(TEMPLATE),
                                "dest": str(output),
                                "mode": "0600",
                            }
                        },
                    ],
                }
            ]
        )
    )
    result = subprocess.run(
        [
            str(Path(sys.executable).parent / "ansible-playbook"),
            "-i",
            "localhost,",
            str(play),
            "-e",
            json.dumps(variables),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return [document for document in yaml.safe_load_all(output.read_text()) if document]


def test_kube_vip_manifest_pins_the_vip_on_the_given_interface(tmp_path: Path) -> None:
    """Verify the manifest announces the given VIP on the given interface, control plane only.

    Validates: the static manifest k3s applies on start (spec section 5): kube-vip holds
        ``kube_vip_address`` by ARP on ``kube_vip_interface`` for the API only (no Service
        load balancing), runs only on control-plane nodes, with a digest-pinned image, and
        carries the RBAC its leader election needs.
    Code: roles/kube_vip/templates/kube-vip.yaml.j2; playbooks/group_vars/all.yml
        (``kube_vip_image``)

    Assertion: the DaemonSet's container env has ``address``, ``vip_interface``,
    ``cp_enable: "true"`` and ``svc_enable: "false"`` as strings; its image is the default
    and contains ``@sha256:``; its nodeSelector is the control-plane role; the documents
    include the ServiceAccount, ClusterRole and ClusterRoleBinding named ``kube-vip``.

    Method:
    1. Arrange: VIP 192.0.2.100 on eth1, image left at its default.
    2. Act: render the template and parse every document.
    3. Assert: the fields above, read from the parsed objects.
    """
    default_image = yaml.safe_load(GROUP_VARS.read_text())["kube_vip_image"]

    documents = render(tmp_path, {"kube_vip_address": "192.0.2.100", "kube_vip_interface": "eth1"})

    daemonset = next(document for document in documents if document["kind"] == "DaemonSet")
    pod = daemonset["spec"]["template"]["spec"]
    (container,) = pod["containers"]
    env = {item["name"]: item["value"] for item in container["env"]}
    assert env["address"] == "192.0.2.100"
    assert env["vip_interface"] == "eth1"
    assert env["cp_enable"] == "true"
    assert env["svc_enable"] == "false"
    assert container["image"] == default_image
    assert "@sha256:" in container["image"]
    assert pod["nodeSelector"] == {"node-role.kubernetes.io/control-plane": "true"}
    assert {(document["kind"], document["metadata"]["name"]) for document in documents} >= {
        ("ServiceAccount", "kube-vip"),
        ("ClusterRole", "kube-vip"),
        ("ClusterRoleBinding", "kube-vip"),
    }


def test_kube_vip_leader_election_uses_only_the_local_api_server(tmp_path: Path) -> None:
    """Prevent kube-vip from keeping the VIP on a server whose API server is down.

    Regression: kube-vip used the in-cluster API address (the ``kubernetes`` Service), which
        reaches every server. With ``systemctl stop k3s`` its container keeps running (k3s
        stops with ``KillMode=process``), so it kept renewing its lease through the other
        servers and held the VIP while nothing listened on port 6443 behind it: the API at
        the VIP refused connections and no other server took over (``molecule/ha`` verify,
        failover step).
    Code: roles/kube_vip/templates/kube-vip.yaml.j2

    Assertion: the container overrides the in-cluster API address with the node's own API
    server (``KUBERNETES_SERVICE_HOST`` 127.0.0.1, ``KUBERNETES_SERVICE_PORT`` 6443), so its
    lease renewal fails, and it releases the VIP, once that API server stops.
    """
    documents = render(tmp_path, {"kube_vip_address": "192.0.2.100", "kube_vip_interface": "eth1"})

    daemonset = next(document for document in documents if document["kind"] == "DaemonSet")
    (container,) = daemonset["spec"]["template"]["spec"]["containers"]
    env = {item["name"]: item["value"] for item in container["env"]}
    assert env["KUBERNETES_SERVICE_HOST"] == "127.0.0.1"
    assert env["KUBERNETES_SERVICE_PORT"] == "6443"
