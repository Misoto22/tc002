"""Keep tests away from the real ~/.cache/tc002 state files."""

import pytest

from tc002 import config
from tc002.clock import discovery
from tc002.host import statusline
from tc002.runtime import freshness, night
from tc002.state import focus, hold, sessions
from tc002.usage import claude, claude_login, gemini, limits


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setattr(hold, "PATH", tmp_path / "hold.json")
    monkeypatch.setattr(sessions, "DIR", tmp_path / "sessions")
    monkeypatch.setattr(freshness, "PATH", tmp_path / "screens.json")
    monkeypatch.setattr(focus, "PATH", tmp_path / "focus.json")
    monkeypatch.setattr(night, "PATH", tmp_path / "night.json")
    # never read the real ~/.config/tc002 (clock address, path of the user's tc002.toml)
    monkeypatch.setattr(config, "LOCAL_FILE", tmp_path / "local.json")
    monkeypatch.delenv("TC002_CONFIG", raising=False)
    monkeypatch.delenv("TC002_HOST", raising=False)
    monkeypatch.setattr(limits, "PATH", tmp_path / "claude-limits.json")
    monkeypatch.setattr(statusline, "SAVED", tmp_path / "statusline.json")
    monkeypatch.setattr(claude, "PROJECTS", str(tmp_path / "claude-projects"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    # never read the real Claude login or call Anthropic from a test
    monkeypatch.setattr(claude_login, "_logins", lambda: iter(()))
    # never read the real Antigravity port file or ask its language server
    monkeypatch.setattr(gemini, "PATH", tmp_path / "gemini-limits.json")
    monkeypatch.setattr(gemini.paths, "ANTIGRAVITY_DAEMON", tmp_path / "antigravity-daemon")
    # never listen for, or ask, a real clock while learning or finding a clock's identity
    monkeypatch.setattr(discovery, "_listen", lambda seconds=0: [])
    monkeypatch.setattr(discovery, "_base_info", lambda host, timeout: {})
