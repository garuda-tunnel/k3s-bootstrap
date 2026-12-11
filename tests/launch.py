"""Launch a collection playbook the way ansible-role's ``scripts/run.sh`` does.

ansible-role (the OpenTofu module that runs this collection) installs the collection with
``ansible-galaxy collection install --no-deps -p <dir> <source>``, writes the inventory,
the limit and the variables to files, and runs
``ansible-playbook <playbook> -i inventory.json --limit @limit -e @vars.json`` with
``ANSIBLE_CONFIG`` (``tests/ansible.cfg``, a copy of ansible-role's file) and
``ANSIBLE_COLLECTIONS_PATH`` on the install directory. The controller and container tiers
use this launcher so they exercise the collection exactly as consumers receive it.

The toolchain is the test venv's (``tests/requirements.txt`` pins the same ``ansible`` and
``ansible-core`` as ansible-role's ``requirements.txt``); ansible-role resolves the same
pins through ``uv run``.
"""

from __future__ import annotations

import atexit
import functools
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
ANSIBLE_CONFIG = Path(__file__).resolve().with_name("ansible.cfg")
BIN = Path(sys.executable).parent
PLAYBOOK_TIMEOUT_SECONDS = 900
# What a modified copy needs: the collection content galaxy.yml does not build_ignore.
COLLECTION_TREE = ("galaxy.yml", "README.md", "LICENSE", "meta", "playbooks", "roles")


def install_collection(source: Path, destination: Path) -> Path:
    """Install the collection tree at ``source`` into ``destination`` and return it.

    The result is an ``ANSIBLE_COLLECTIONS_PATH`` entry. Tests that change a role install
    their own modified copy with this instead of editing the shared session install.
    """
    subprocess.run(
        [
            str(BIN / "ansible-galaxy"),
            "collection",
            "install",
            "--no-deps",
            "--force",
            "-p",
            str(destination),
            str(source),
        ],
        check=True,
        capture_output=True,
        text=True,
        env=os.environ | {"ANSIBLE_CONFIG": str(ANSIBLE_CONFIG)},
        timeout=120,
    )
    return destination


@functools.cache
def session_collections() -> Path:
    """Install this repository once per test session; removed when the session exits."""
    directory = Path(tempfile.mkdtemp(prefix="k3sb-collections-"))
    atexit.register(shutil.rmtree, directory, ignore_errors=True)
    return install_collection(REPO_ROOT, directory)


def install_modified(work: Path, changes: dict[str, str]) -> Path:
    """Install a copy of this repository's collection with ``changes`` applied.

    ``changes`` maps repository-relative paths (for example
    ``roles/access/templates/sudoers.j2``) to their new content. The copy and the install
    live under ``work``; the return value is an ``ANSIBLE_COLLECTIONS_PATH`` entry.
    """
    source = work / "source"
    source.mkdir()
    for name in COLLECTION_TREE:
        if (REPO_ROOT / name).is_dir():
            shutil.copytree(REPO_ROOT / name, source / name)
        else:
            shutil.copy(REPO_ROOT / name, source / name)
    for relative, content in changes.items():
        (source / relative).write_text(content)
    return install_collection(source, work / "collections")


def run_playbook(  # pylint: disable=too-many-arguments
    fqcn: str,
    inventory: dict[str, Any],
    limit: list[str],
    extra_vars: dict[str, Any],
    *,
    extra_args: tuple[str, ...] = (),
    env: dict[str, str] | None = None,
    collections: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run ``fqcn`` like ansible-role and return the result without raising on it.

    ``fqcn`` is a FQCN such as ``infra.k3s.host``, or the path of a test helper
    playbook that imports one. ``inventory`` has the shape of ansible-role's
    ``local.inventory`` (``{"all": {"hosts": {name: hostvars}}}``); an empty ``limit``
    runs every host. ``extra_args`` go after ``-e @vars.json`` (test-only: tags or an
    overriding ``-e``; ansible-role passes none). ``env`` is merged over the inherited
    environment. ``collections`` replaces the session install (a modified copy).
    """
    work = Path(tempfile.mkdtemp(prefix="k3sb-run-"))
    try:
        files = {
            "inventory.json": json.dumps(inventory),
            "vars.json": json.dumps(extra_vars),
            "limit": "\n".join(limit),
        }
        for name, content in files.items():
            path = work / name
            path.write_text(content)
            path.chmod(0o600)
        command = [str(BIN / "ansible-playbook"), fqcn, "-i", str(work / "inventory.json")]
        if limit:
            command += ["--limit", f"@{work / 'limit'}"]
        command += ["-e", f"@{work / 'vars.json'}", *extra_args]
        environment = os.environ | {
            "ANSIBLE_CONFIG": str(ANSIBLE_CONFIG),
            "ANSIBLE_COLLECTIONS_PATH": str(collections or session_collections()),
        }
        environment.update(env or {})
        return subprocess.run(
            command,
            cwd=work,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
            timeout=PLAYBOOK_TIMEOUT_SECONDS,
        )
    finally:
        shutil.rmtree(work, ignore_errors=True)
