"""Run tasks of a role on the controller, in a throwaway local play.

Shared by the controller tests that execute the real task files of a role with only their
host paths or probe binaries replaced: they prove what the tasks do on given host state
without a node.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]


def task_slice(tasks: list[dict[str, Any]], first: str, last: str) -> list[dict[str, Any]]:
    """Return the tasks from the one named ``first`` to the one named ``last``, inclusive."""
    names = [task["name"] for task in tasks]
    return tasks[names.index(first) : names.index(last) + 1]


def run_tasks(  # pylint: disable=too-many-arguments
    tmp_path: Path,
    tasks: list[dict[str, Any]],
    variables: dict[str, Any],
    *,
    include_vars: tuple[Path, ...] = (),
    path_prefix: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run ``tasks`` locally and return the result without raising on it.

    ``include_vars`` files are loaded first; ``path_prefix`` is put first on ``PATH`` (stub
    probe binaries).
    """
    play = tmp_path / "play.yml"
    play.write_text(
        json.dumps(
            [
                {
                    "hosts": "localhost",
                    "connection": "local",
                    "gather_facts": False,
                    "tasks": [
                        *({"ansible.builtin.include_vars": str(path)} for path in include_vars),
                        *tasks,
                    ],
                }
            ]
        )
    )
    environment = None
    if path_prefix is not None:
        environment = os.environ | {"PATH": f"{path_prefix}:{os.environ['PATH']}"}
    return subprocess.run(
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
        env=environment,
    )
