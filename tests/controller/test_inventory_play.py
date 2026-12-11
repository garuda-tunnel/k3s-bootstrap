"""Exercise the ``inventory`` role and the role documentation without any reachable host.

``test_input_guards.py`` covers the input guards of the ``Inputs`` play. Here: the
collection-resolution guard, and that every role documents its inputs. Host-key
handling belongs to ansible-role, which builds the inventory (its interface tests).
Run with ``.venv/bin/pytest tests/controller``.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

# tests/ is on the pytest pythonpath (pyproject.toml); pylint does not know about it.
from launch import (  # pylint: disable=import-error
    ANSIBLE_CONFIG,
    BIN,
    REPO_ROOT,
    install_modified,
    run_playbook,
)
from test_input_guards import BASE_VARS, NODE  # pylint: disable=import-error

COLLECTIONS = "infra.k3s.inventory : Assert the required collections resolve"
PINS = "roles/inventory/vars/main.yml"


def test_unresolvable_collection_fails_before_any_host_task(tmp_path: Path) -> None:
    """Verify a required collection that cannot be resolved fails before host work.

    Validates: CON-004 (required collections available before any change). ansible-role
        installs this collection with ``--no-deps``: its modules must come with the pinned
        ``ansible`` package.
    Code: roles/inventory/tasks/connection.yml (task ``Assert the required collections
        resolve``); roles/inventory/vars/main.yml

    Assertion: with a required module renamed to one that does not exist, the resolve task
    fails, names the module, and no play after ``Inputs`` starts. The unmodified collection
    passes in ``test_input_guards.py``, so the check is positive in both directions.

    Method:
    1. Arrange: an installed copy of the collection requiring ``ansible.posix.nosuch``.
    2. Act: run ``infra.k3s.host`` against an unroutable node.
    3. Assert: non-zero exit, the resolve task failed, no ``Preflight`` play.
    """
    pins = (REPO_ROOT / PINS).read_text().replace("ansible.posix.sysctl", "ansible.posix.nosuch")
    collections = install_modified(tmp_path, {PINS: pins})

    result = run_playbook(
        "infra.k3s.host",
        {"all": {"hosts": {"node": NODE}}},
        ["node"],
        BASE_VARS,
        collections=collections,
    )

    assert result.returncode != 0
    assert re.findall(r"TASK \[(.*?)\]", result.stdout)[-1] == COLLECTIONS, result.stdout
    assert "ansible.posix.nosuch" in result.stdout
    assert "PLAY [Preflight]" not in result.stdout


# Entry points of every role: inventory and preflight serve both playbooks.
ROLES = {
    "inventory": ["host", "k3s"],
    "preflight": ["host", "k3s"],
    "access": ["main"],
    "ssh_hardening": ["main"],
    "host": ["main"],
    "firewall": ["main"],
    "k3s": ["main"],
    "readiness": ["main"],
}


def test_every_role_documents_its_inputs() -> None:
    """Verify each role's argument spec renders through ``ansible-doc``.

    Validates: the role documentation contract (``meta/argument_specs.yml`` next to the role,
    linked from its README) that Ansible also enforces on role entry.
    Code: roles/<role>/meta/argument_specs.yml; roles/<role>/README.md

    Assertion: one ``ansible-doc -t role -j`` run for all roles exits 0 and returns exactly
    each role's entry points, each with a short description, and the role README links the
    spec. A broken or missing spec would also disable the entry validation silently.

    Method:
    1. Arrange: the role names and their entry points.
    2. Act: run ``ansible-doc`` once through the pinned toolchain.
    3. Assert: exit code, entry points and README reference of every role.
    """
    result = subprocess.run(
        [str(BIN / "ansible-doc"), "-t", "role", "-j", "-r", str(REPO_ROOT / "roles"), *ROLES],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
        env=os.environ | {"ANSIBLE_CONFIG": str(ANSIBLE_CONFIG)},
    )

    assert result.returncode == 0, result.stderr
    documented = json.loads(result.stdout)
    assert sorted(documented) == sorted(ROLES)
    for role, entry_points in ROLES.items():
        assert sorted(documented[role]["entry_points"]) == entry_points, role
        for entry_point in entry_points:
            assert documented[role]["entry_points"][entry_point]["short_description"], role
        readme = (REPO_ROOT / "roles" / role / "README.md").read_text()
        assert "meta/argument_specs.yml" in readme, role
