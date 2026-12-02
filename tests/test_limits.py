"""Plan limits: saved from Claude Code's status line, read from Codex logs, drawn on the clock."""

import json

from tc002.host import statusline
from tc002.render.canvas import rgb
from tc002.render.palette import LED
from tc002.screens import usage
from tc002.usage import limits

EXE = "/Users/me/.local/bin/tc002"
STATUS = {
    "rate_limits": {
        "five_hour": {"used_percentage": 62.4, "resets_at": "2027-01-15T10:00:00Z"},
        "seven_day": {"used_percentage": 38, "resets_at": 1_900_000_000},
    }
}


def test_status_line_limits_are_saved_and_read_back(tmp_path):
    path = tmp_path / "l.json"
    assert limits.record(STATUS, path, now=1_800_000_000)
    got = limits.latest(path, now=1_800_000_100)
    assert got["limit_5h"] == 62.4 and got["limit_week"] == 38.0
    assert got["reset_week"] == 1_900_000_000


def test_a_window_that_has_reset_reads_zero(tmp_path):
    path = tmp_path / "l.json"
    limits.record(STATUS, path, now=1_800_000_000)
    assert limits.latest(path, now=1_950_000_000)["limit_week"] == 0.0


def test_inputs_without_limits_save_nothing(tmp_path):
    assert not limits.record({"model": {"id": "x"}}, tmp_path / "l.json")
    assert limits.latest(tmp_path / "l.json") == {}


def _settings(tmp_path, data):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(data))
    return path


def test_wrapper_keeps_the_previous_status_line_and_restores_it(tmp_path):
    before = {"type": "command", "command": "bash ~/.claude/statusline.sh", "padding": 0}
    path = _settings(tmp_path, {"statusLine": before})
    saved = tmp_path / "saved.json"
    assert statusline.install(EXE, path, saved)
    assert not statusline.install(EXE, path, saved)  # already in front
    now = json.loads(path.read_text())["statusLine"]
    assert now["command"] == f"{EXE} statusline" and now["padding"] == 0
    assert statusline.uninstall(EXE, path, saved)
    assert json.loads(path.read_text())["statusLine"] == before


def test_wrapper_runs_the_previous_command_with_the_same_input(tmp_path):
    saved = tmp_path / "saved.json"
    saved.write_text(json.dumps({"previous": {"type": "command", "command": "cat"}}))
    raw = json.dumps(STATUS).encode()
    assert statusline.run(raw, saved) == raw
    assert limits.latest()["limit_5h"] == 62.4


def test_without_a_previous_status_line_it_prints_the_limits(tmp_path):
    out = statusline.run(json.dumps(STATUS).encode(), tmp_path / "none.json")
    assert out.startswith(b"5h 62%")


def test_usage_screen_marks_unknown_and_high_usage():
    state = usage.State((usage.Row("claude", 85, 40), usage.Row("codex", None, None)))
    still = usage.frame(state.rows)
    assert rgb(LED["amber"]) in still.px  # 85 % is a warning
    assert rgb(LED["teal"]) not in still.px  # Codex unknown: grey mark, empty bar
    assert len(usage.render(state).frames) == usage.FILL_FRAMES


def test_a_row_without_a_5_hour_figure_leads_with_the_week():
    row = usage.Row("claude", None, 94)
    assert usage.headline(row) == 94
    assert usage.headline(usage.Row("claude", 10, 94)) == 10
    assert usage.headline(usage.Row("claude", None, None)) is None
    # 94 % is past the warning line: drawn, it must not read 0 or --
    blank = usage.frame([usage.Row("claude", None, None)])
    weekly = usage.frame([row])
    assert weekly.ansi() != blank.ansi()
    # nearly out by the week alone still blinks
    state = usage.State((usage.Row("claude", None, 97), usage.Row("gemini", 10, 10)))
    assert len(usage.render(state).frames) == usage.FILL_FRAMES + 8


def test_usage_screen_blinks_when_nearly_out():
    state = usage.State((usage.Row("claude", 97, 40), usage.Row("codex", 10, 10)))
    assert len(usage.render(state).frames) == usage.FILL_FRAMES + 8


def test_a_null_window_from_the_usage_endpoint_stays_unknown(tmp_path):
    """A Max 20x login sent `five_hour: null` all evening while busy: the plan reports no
    5-hour figure, which is not the same as 0 % used."""
    path = tmp_path / "l.json"
    reply = {"five_hour": None, "seven_day": {"utilization": 94.0, "resets_at": 1_900_000_000}}
    assert limits.record_usage_reply(reply, path, now=1_800_000_000)
    got = limits.latest(path, now=1_800_000_100)
    assert "limit_5h" not in got and got["limit_week"] == 94.0


def test_a_window_left_out_stays_unknown(tmp_path):
    path = tmp_path / "l.json"
    status = {"rate_limits": {"seven_day": {"used_percentage": 40}}}
    assert limits.record(status, path, now=1_800_000_000)
    assert "limit_5h" not in limits.latest(path, now=1_800_000_100)
    # a null from the status line is unknown too
    assert limits.record(
        {"rate_limits": {"five_hour": None, "seven_day": {"used_percentage": 1}}}, path
    )
    assert "limit_5h" not in limits.latest(path)


def test_a_reply_with_no_figure_at_all_saves_nothing(tmp_path):
    path = tmp_path / "l.json"
    assert not limits.record_usage_reply({"five_hour": None, "seven_day": None}, path)
    assert not path.exists()


def test_codex_latest_limits_are_dated_by_their_log_event(tmp_path):
    import os

    from tc002.usage import codex

    day = tmp_path / "sessions" / "2026" / "12" / "01"
    day.mkdir(parents=True)
    event = {
        "timestamp": "2026-12-01T10:00:00Z",
        "payload": {
            "type": "token_count",
            "rate_limits": {"primary": {"used_percent": 12, "resets_in_seconds": 600}},
        },
    }
    log = day / "rollout-1.jsonl"
    log.write_text(json.dumps(event) + "\n")
    at = 1_796_119_200.0  # 2026-12-01T10:00:00Z
    os.utime(log, (at, at))
    got = codex.latest_limits(str(tmp_path), now=at + 60)
    assert got == {"at": at, "five_hour": {"used": 12.0, "resets_at": at + 600}}
    assert codex.latest_limits(str(tmp_path / "none"), now=at) == {}


def test_an_idle_window_saved_by_an_earlier_version_reads_unknown(tmp_path):
    path = tmp_path / "l.json"
    path.write_text(
        json.dumps(
            {
                "at": 1_800_000_000,
                "five_hour": {"used": 0.0, "resets_at": None, "idle": True},
                "seven_day": {"used": 94.0, "resets_at": 1_900_000_000},
            }
        )
    )
    got = limits.latest(path, now=1_800_000_100)
    assert "limit_5h" not in got and got["limit_week"] == 94.0
