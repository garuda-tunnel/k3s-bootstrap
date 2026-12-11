"""Guard that the documented input defaults and the real defaults cannot drift apart.

Argument specs only document defaults (Ansible does not read them into the playbooks'
variables); the values that apply live in ``playbooks/group_vars/all.yml``. Each role
documents the inputs it receives, so one default is written in several specs. Run with
``.venv/bin/pytest tests/controller/test_argument_spec_defaults.py``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
GROUP_VARS = ROOT / "playbooks/group_vars/all.yml"


def canonical(value: Any) -> str:
    """Return a type-strict form of ``value`` (``True`` and ``1`` must not compare equal)."""
    return json.dumps(value, sort_keys=True)


def test_documented_defaults_equal_group_vars() -> None:
    """Verify every default an argument spec documents is the one group_vars applies.

    Regression: a spec saying ``default: 5m`` while group_vars applied another value would
    mislead every caller reading ``ansible-doc``, and nothing else would notice.
    Code: roles/*/meta/argument_specs.yml; playbooks/group_vars/all.yml (single source of truth)

    Assertion: for every top-level option with a ``default`` in any entry of any role spec,
    group_vars defines the same name with an equal value of the same type. Nested suboption
    defaults are not playbook inputs and are not compared.

    Method:
    1. Arrange: load group_vars and every role's argument specs.
    2. Act: collect each documented default whose value is not the group_vars one.
    3. Assert: none, after checking that defaults were found (a wrong glob would pass).
    """
    group_vars = yaml.safe_load(GROUP_VARS.read_text())
    checked = 0
    mismatches = []

    for spec_file in sorted(ROOT.glob("roles/*/meta/argument_specs.yml")):
        entries = yaml.safe_load(spec_file.read_text())["argument_specs"]
        for entry, spec in entries.items():
            for name, option in spec["options"].items():
                if "default" not in option:
                    continue
                checked += 1
                applied = group_vars.get(name, "<absent from group_vars>")
                if canonical(option["default"]) != canonical(applied):
                    mismatches.append(
                        f"{spec_file.relative_to(ROOT)} {entry}.{name}: documents "
                        f"{option['default']!r}, group_vars applies {applied!r}"
                    )

    assert checked > 0
    assert not mismatches, "\n".join(mismatches)
