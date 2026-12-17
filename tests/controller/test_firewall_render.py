"""Check the rendered ruleset of the managed firewall without a network namespace.

Packet verdicts are proven in a disposable namespace by
``test_firewall_policy.py`` (privileged, dedicated stand only). This module
only renders the production template on the controller and inspects the
rules, so it runs unprivileged in the ordinary controller tier.
Run with ``pytest tests/controller/test_firewall_render.py``.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).parent
OVERLAY_RULES = [
    "udp dport { 8472, 6081 } ip saddr @node_ipv4 accept;",
    "udp dport { 8472, 6081 } ip6 saddr @node_ipv6 accept;",
    "udp dport { 8472, 6081 } drop;",
]


def render(tmp_path: Path, **variables: object) -> str:
    """Render the production template with extra-vars and return the ruleset."""
    rules = tmp_path / "firewall.nft"
    base = {
        "template_path": str(ROOT / "roles/firewall/templates/firewall.nft.j2"),
        "rules_path": str(rules),
        "api_trusted_cidrs": ["203.0.113.0/24"],
        "cluster_cidrs": ["10.42.0.0/16"],
        "node_trusted_cidrs": ["192.0.2.0/24", "2001:db8:1::/48"],
    }
    varfile = tmp_path / "vars.json"
    varfile.write_text(json.dumps({**base, **variables}), encoding="utf-8")
    subprocess.run(
        [
            str(Path(sys.executable).parent / "ansible-playbook"),
            str(HERE / "render_firewall.yml"),
            "-e",
            f"@{varfile}",
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return rules.read_text(encoding="utf-8")


def test_overlay_underlays_are_trusted_only_from_peers(tmp_path: Path) -> None:
    """Verify both overlay underlays are accepted from peers only and dropped otherwise.

    Validates: Flannel VXLAN (8472) and Kube-OVN Geneve (6081) are gated by the
        ``node`` tier of the managed firewall. Overlay encapsulation is
        unauthenticated: a packet from anywhere can inject frames into the pod
        network, the same reason 8472 is guarded. Kube-OVN adds its own
        accepting iptables rule for 6081; the drop in this separate base chain
        still ends evaluation of the packet.
    Code: roles/firewall/templates/firewall.nft.j2

    Assertion: every rule naming an overlay port is one of the three node-tier
        rules (per-family accept from the node set, then the drop), so no
        other trust tier grants the overlay.
    """
    lines = [line.strip() for line in render(tmp_path).splitlines()]
    gated = [line for line in lines if "8472" in line or "6081" in line]
    assert gated == OVERLAY_RULES, gated


def test_overlay_drop_survives_a_node_without_peers(tmp_path: Path) -> None:
    """Verify the overlay drop is rendered even when no peer is listed.

    Validates: the drop is emitted per tier even when its trust set is empty
        (then no accept rule is rendered), so 8472 and 6081 stay closed rather
        than being left to another base chain.
    Code: roles/firewall/templates/firewall.nft.j2

    Assertion: no node set or accept rule is rendered, and the overlay drop
        rule is still present.
    """
    lines = [line.strip() for line in render(tmp_path, node_trusted_cidrs=[]).splitlines()]
    assert not any("node_ipv4" in line or "node_ipv6" in line for line in lines)
    assert lines[-3:] == ["udp dport { 8472, 6081 } drop;", "}", "}"]
