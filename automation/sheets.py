"""Google Sheets through the gws CLI, always with this project's own config dir and the file keyring."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path


def gws(*args: str, body: dict | None = None, params: dict | None = None) -> dict:
    env = dict(os.environ)
    env.setdefault("GOOGLE_WORKSPACE_CLI_CONFIG_DIR", str(Path("~/.config/gws-claude-dralaseo").expanduser()))
    env.setdefault("GOOGLE_WORKSPACE_CLI_KEYRING_BACKEND", "file")
    cmd = ["gws", *args]
    if params is not None:
        cmd += ["--params", json.dumps(params)]
    if body is not None:
        cmd += ["--json", json.dumps(body, ensure_ascii=False)]
    r = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f"gws {' '.join(args)} failed: {(r.stderr or r.stdout)[-600:]}")
    return json.loads(r.stdout[r.stdout.find("{"):]) if "{" in r.stdout else {}
