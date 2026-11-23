"""Who handles a post: the automation, a person, or nobody (retired). Shared by the publisher and notifier."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = json.loads((ROOT / "config" / "automation.json").read_text())
STATE_FILE = ROOT / "app" / "data" / "automation" / "state.json"


def base_id(post_id: str) -> str:
    return post_id.split(".")[0]


def route(post_id: str, channel: str) -> str:
    """Return 'auto', 'human' or 'retired'. Only weekly posts on automatic channels publish by themselves."""
    pid = base_id(post_id)
    if pid in CONFIG["retired_post_ids"] or channel in CONFIG.get("dropped_channels", []):
        return "retired"
    if pid.startswith("weekly-") and channel in CONFIG["auto_channels"] and channel_enabled(channel):
        return "auto"
    return "human"  # includes weekly posts on a channel not switched on yet (LinkedIn), so a person is reminded


def channel_enabled(channel: str) -> bool:
    return channel in CONFIG["enabled_channels"]
