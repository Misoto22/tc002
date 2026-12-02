"""Claude Code's plan limits (5-hour and 7-day, % used), saved where every reader finds them.

Two writers keep this file current:
  - `tc002 statusline`: Claude Code pipes a JSON document to the status line after each
    reply; on a subscription it carries `rate_limits.five_hour` / `seven_day` with
    `used_percentage` and `resets_at`.
  - claude_login.py: asks Anthropic's usage endpoint with Claude Code's own login, for
    sessions that never run a status line (the desktop app).

A window the endpoint sends as `null` has no window open: nothing was used in the last
five hours, so the next message starts a fresh one. Its reply then looks like
`{"five_hour": null, "seven_day": {"utilization": 94.0, ...}}` (seen 2026-12-02), and the
window is saved as 0 % used (`"idle": true`), not left unknown ("--" on the clock). A
window that is merely absent from an input stays unknown: the status line leaves out
what Claude Code was not told.
"""

import json
import os
import time
from datetime import datetime
from pathlib import Path

from .. import paths

PATH = Path(os.environ.get("TC002_LIMITS_FILE", paths.CACHE_DIR / "claude-limits.json"))
WINDOWS = {"five_hour": "limit_5h", "seven_day": "limit_week"}


def _epoch(value):
    """resets_at as a Unix time, whether it arrives as seconds or as an ISO timestamp."""
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _percent(value):
    return round(float(value), 1) if isinstance(value, int | float) else None


def record(status_input, path=None, now=None):
    """Save the rate limits from one status line input; returns False when it has none."""
    return _save((status_input or {}).get("rate_limits"), "used_percentage", path, now)


def record_usage_reply(reply, path=None, now=None):
    """Save the limits from Anthropic's /api/oauth/usage reply (`utilization` per window;
    `null` for a window with none open, saved as idle)."""
    return _save(reply, "utilization", path, now, null_is_idle=True)


def age(path=None, now=None):
    """Seconds since the limits were last saved; infinity when they never were."""
    try:
        at = float(json.loads((path or PATH).read_text())["at"])
    except OSError, ValueError, KeyError, TypeError:
        return float("inf")
    return (time.time() if now is None else now) - at


def saved(path=None):
    """The limits file as saved ({"at", "five_hour", "seven_day"}), or {} when unreadable."""
    try:
        data = json.loads((path or PATH).read_text())
    except OSError, ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _save(limits, field, path, now, null_is_idle=False):
    if not isinstance(limits, dict):
        return False
    saved = {}
    for window in WINDOWS:
        if null_is_idle and window in limits and limits[window] is None:
            saved[window] = {"used": 0.0, "resets_at": None, "idle": True}
            continue
        part = limits.get(window) or {}
        pct = _percent(part.get(field))
        if pct is not None:
            saved[window] = {"used": pct, "resets_at": _epoch(part.get("resets_at"))}
    if all(part.get("idle") for part in saved.values()):
        return False  # no window with a figure: not a reply worth keeping
    path = path or PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"at": time.time() if now is None else now, **saved}))
    tmp.replace(path)
    return True


def latest(path=None, now=None):
    """{"limit_5h": %, "reset_5h": t, "limit_week": %, "reset_week": t}; {} when unknown.

    A window whose reset time has passed since it was saved reads as 0 %: the
    allowance refilled, and the status line has not run since to say so.
    """
    return current(saved(path), now)


def current(data, now=None):
    """`latest` for a document in this file's shape (also how Codex and Gemini are read)."""
    now = time.time() if now is None else now
    out = {}
    for window, name in WINDOWS.items():
        part = data.get(window)
        if not isinstance(part, dict) or _percent(part.get("used")) is None:
            continue
        resets = part.get("resets_at")
        expired = isinstance(resets, int | float) and resets <= now
        out[name] = 0.0 if expired else _percent(part["used"])
        out["reset" + name.removeprefix("limit")] = None if expired else resets
    return out
