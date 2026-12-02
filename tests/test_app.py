"""The application layer: the use cases the CLI, web API and MCP server share."""

import pytest

from tc002 import cli
from tc002.app import App, ClockUnreachable, InvalidRequest, InvalidSettings, NotConfigured
from tc002.clock.device import DeviceError
from tc002.host import launchd
from tc002.runtime import night

TOML = """\
[screens]
enabled = ["claude", "sys"]
[device]
keep_builtins = ["clock"]
[rotation]
slots = [{ screen = "claude", seconds = 30 }]
"""


class Clock:
    """Just enough of a TC002 for the use cases below."""

    base = "http://clock"

    def __init__(self, fail=False):
        self.fail, self.calls, self.installed = fail, [], []

    def _maybe_fail(self):
        if self.fail:
            raise DeviceError("http://clock/getBase: timed out")

    def base_info(self):
        self._maybe_fail()
        return {"appVer": "2.0.4"}

    def info(self):
        return {"base": self.base_info(), "config": {}}

    def apps(self):
        self._maybe_fail()
        return list(self.installed)

    def push(self, app, payload):
        self._maybe_fail()
        self.calls.append(("push", app))
        self.installed.append(app)

    def remove(self, app):
        self.calls.append(("remove", app))

    def switch_custom(self, app):
        self.calls.append(("switch", app))

    def switch_builtin(self, category, index):
        self.calls.append(("builtin", category, index))


@pytest.fixture
def no_service(monkeypatch):
    monkeypatch.setattr(launchd, "status", lambda: "not installed")
    monkeypatch.setattr(launchd, "restart", lambda: False)


def app_with(tmp_path, clock=None, host="192.0.2.1"):
    cfg = tmp_path / "tc002.toml"
    cfg.write_text(TOML)
    return App(host, cfg, tmp_path / "state", device=(lambda: clock) if clock else None)


def test_no_clock_is_not_configured(tmp_path):
    app = app_with(tmp_path, host=None)
    with pytest.raises(NotConfigured):
        app.show("claude")
    assert app.clock_state() == {"online": False, "error": "no clock configured"}


def test_show_checks_names_and_switches(tmp_path):
    clock = Clock()
    app = app_with(tmp_path, clock)
    assert app.show(builtin="clock") == {"ok": True, "builtin": "clock"}
    assert clock.calls == [("builtin", "tools", 1)]
    for bad in ({"screen": "nope"}, {"builtin": "nope"}, {}):
        with pytest.raises(InvalidRequest):
            app.show(**bad)


def test_device_errors_become_clock_unreachable(tmp_path):
    app = app_with(tmp_path, Clock(fail=True))
    with pytest.raises(ClockUnreachable) as caught:
        app.custom_apps()
    assert caught.value.status is None and "timed out" in caught.value.detail
    assert isinstance(caught.value.__cause__, DeviceError)


def test_no_app_method_lets_a_lower_level_error_through(tmp_path):
    bad = tmp_path / "tc002.toml"
    bad.write_text("[screens\n")
    app = App("192.0.2.1", bad, device=lambda: Clock(fail=True))
    with pytest.raises(InvalidSettings) as caught:
        app.overview()
    assert caught.value.title == "Invalid tc002.toml" and str(bad) in caught.value.detail


def test_status_and_now_showing_work_offline(tmp_path, no_service):
    app = app_with(tmp_path, Clock(fail=True))
    status = app.status()
    assert status["clock"]["online"] is False and "timed out" in status["clock"]["error"]
    assert status["service"] == "not installed" and status["night"]["dark"] is False
    shown = app.now_showing()
    assert shown["driver"].startswith("rotation") and shown["rotation"][0]["screen"] == "claude"


def test_screens_list_says_what_is_enabled_and_in_rotation(tmp_path):
    listed = app_with(tmp_path).screens()
    by_name = {s["name"]: s for s in listed["screens"]}
    assert by_name["claude"] == {
        "name": "claude",
        "enabled": True,
        "rotationSeconds": 30,
        "networked": False,
    }
    assert by_name["fire"]["enabled"] is False
    assert {"name": "clock", "category": "tools", "kept": True, "rotationSeconds": None} in (
        listed["builtins"]
    )


def test_save_config_rejects_bad_settings_and_leaves_the_file(tmp_path, no_service):
    app = app_with(tmp_path, host=None)
    before = app.config_path.read_text()
    with pytest.raises(InvalidSettings) as caught:
        app.save_config({"display": {"volume": 99}})
    assert caught.value.errors and app.config_path.read_text() == before
    saved = app.save_config({"display": {"volume": 3}})
    assert saved["applied"] is False and app.settings().display["volume"] == 3


def test_set_display_merges_into_tc002_toml(tmp_path, no_service):
    app = app_with(tmp_path, host=None)
    app.set_display({"volume": 2})
    app.set_display({"showWeek": True})
    assert app.settings().display == {"volume": 2, "showWeek": True}
    with pytest.raises(InvalidRequest):
        app.set_display({})


def test_focus_minutes_are_checked(tmp_path):
    app = app_with(tmp_path)
    done = app.focus_start(5)
    assert done["running"] and done["minutes"] == 5 and done["screenEnabled"] is False
    assert app.focus_now()["phase"] == "focus"
    for bad in (0, 181, True, "5"):
        with pytest.raises(InvalidSettings):
            app.focus_start(bad)
    assert app.focus_stop() == {"running": False} and app.focus_now() is None


def test_screen_off_and_on(tmp_path):
    clock = Clock()
    app = app_with(tmp_path, clock)
    assert app.screen_off()["dark"] is True
    assert ("switch", night.APP) in clock.calls
    assert app.screen_on()["dark"] is False and ("remove", night.APP) in clock.calls


def test_start_message_refuses_empty_text_and_unknown_kinds(tmp_path):
    app = app_with(tmp_path, Clock())
    with pytest.raises(InvalidRequest):
        app.start_message("   ")
    with pytest.raises(InvalidRequest):
        app.start_message("hi", "alert", "nope")


def test_cli_reports_application_errors_in_one_line(tmp_path, monkeypatch, capsys):
    cfg = tmp_path / "tc002.toml"
    cfg.write_text(TOML)
    with pytest.raises(SystemExit) as caught:
        cli.main(["--config", str(cfg), "--host", "192.0.2.1", "focus", "start", "--minutes", "0"])
    assert "1 to 180" in str(caught.value)


def test_cli_doctor_prints_the_app_checks(tmp_path, monkeypatch, capsys, no_service):
    cfg = tmp_path / "tc002.toml"
    cfg.write_text(TOML)
    assert cli.main(["--config", str(cfg), "doctor"]) == 1  # no clock configured
    out = capsys.readouterr().out
    assert "[FAIL] clock: no host" in out and "[warn] service: not installed" in out


def test_no_attribute_hides_a_use_case(tmp_path):
    app = App("192.0.2.1", tmp_path / "x.toml", preview_dir=tmp_path, device=Clock)
    app.agents()  # creates the readers it keeps
    hidden = [name for name in vars(app) if callable(getattr(App, name, None))]
    assert not hidden, f"instance attributes named like App methods: {hidden}"


class HidingClock(Clock):
    """A clock whose firmware hides xhs, with timezoneEx following a known zone rule."""

    RULE = "AEST-10AEDT,M10.1.0,M4.1.0/3"

    def info(self):
        return {"base": self.base_info(), "config": self.config()}

    def config(self):
        ex = {"location": "Australia/Sydney", "customPosixEnabled": True, "customPosix": self.RULE}
        return {"carouselSpeed": 0, "timezone": "UTC+0", "timezoneEx": ex}

    def category_config(self, category):
        if category == "social":
            return {
                "socialInfos": {"xhs": {"enable": False, "uid": "1"}, "douyin": {"enable": False}},
                "socialOrder": list(range(1, 10)),
                "hiddenPlatforms": ["xhs", "facebook", "x"],
            }
        if category == "tools":
            return {"toolsInfos": {"clock": {"enable": True}}, "toolsOrder": list(range(1, 11))}
        return {"calendarInfos": {}, "calendarOrder": list(range(1, 7))}


HIDDEN_TOML = TOML.replace('keep_builtins = ["clock"]', 'keep_builtins = ["clock", "xhs"]') + (
    '[display]\ntimezone = "auto"\n'
)


def hiding_app(tmp_path, monkeypatch, rule=HidingClock.RULE):
    from tc002.clock import tz

    monkeypatch.setattr(tz, "mac_zone", lambda: ("Australia/Sydney", rule))
    cfg = tmp_path / "tc002.toml"
    cfg.write_text(HIDDEN_TOML)
    return App("192.0.2.1", cfg, tmp_path / "state", device=HidingClock)


def test_clock_state_marks_hidden_apps_and_leaves_them_out_of_drift(tmp_path, monkeypatch):
    state = hiding_app(tmp_path, monkeypatch).clock_state()
    assert state["builtins"]["xhs"]["hidden"] is True
    assert state["builtins"]["douyin"]["hidden"] is False
    assert state["unavailable"] == ["xhs"]
    assert "builtin.xhs" not in state["drift"]


def test_auto_time_zone_is_drift_only_when_the_clock_does_not_follow_this_mac(
    tmp_path, monkeypatch
):
    assert "display.timezone" not in hiding_app(tmp_path, monkeypatch).clock_state()["drift"]
    moved = hiding_app(tmp_path, monkeypatch, rule="CET-1CEST,M3.5.0,M10.5.0/3")
    assert "display.timezone" in moved.clock_state()["drift"]


def test_doctor_warns_about_a_kept_app_the_firmware_hides(tmp_path, monkeypatch, no_service):
    checks = {c["name"]: c for c in hiding_app(tmp_path, monkeypatch).checks()}
    builtin = checks["built-in apps"]
    assert builtin["ok"] is None and builtin["detail"].startswith("xhs: this clock's firmware")


SOCIAL_TOML = TOML.replace(
    'keep_builtins = ["clock"]', 'keep_builtins = ["clock", "xhs", "douyin", "bilibili"]'
)


def social_app(tmp_path, toml=SOCIAL_TOML):
    class Clock(HidingClock):
        def category_config(self, category):
            if category == "social":
                return {
                    "socialInfos": {
                        "xhs": {"uid": ""},  # hidden: reported by "built-in apps" only
                        "douyin": {"uid": ""},
                        "bilibili": {"uid": "42"},
                        "tokens": {},
                    },
                    "hiddenPlatforms": ["xhs", "facebook", "x"],
                }
            return super().category_config(category)

    cfg = tmp_path / "tc002.toml"
    cfg.write_text(toml)
    return App("192.0.2.1", cfg, tmp_path / "state", device=Clock)


def test_doctor_warns_about_a_kept_social_app_with_no_account(tmp_path, no_service):
    checks = {c["name"]: c for c in social_app(tmp_path).checks()}
    social = checks["social apps"]
    assert social["ok"] is None
    assert social["detail"].startswith("douyin: the clock has no account (uid)")
    assert "xhs" not in social["detail"] and "bilibili" not in social["detail"]
    assert "set its uid" in social["detail"]


def test_doctor_says_apply_when_tc002_toml_has_the_uid(tmp_path, no_service):
    toml = SOCIAL_TOML + '\n[apps.douyin]\nuid = "7"\n'
    detail = {c["name"]: c for c in social_app(tmp_path, toml).checks()}["social apps"]["detail"]
    assert "tc002 layout apply" in detail


def test_doctor_is_quiet_when_every_kept_social_app_has_an_account(tmp_path, no_service):
    toml = TOML.replace('keep_builtins = ["clock"]', 'keep_builtins = ["clock", "bilibili"]')
    social = {c["name"]: c for c in social_app(tmp_path, toml).checks()}["social apps"]
    assert social["ok"] is True and social["detail"] == "bilibili: account set"


def doctor(tmp_path, toml):
    cfg = tmp_path / "tc002.toml"
    cfg.write_text(toml)
    return {c["name"]: c for c in App(None, cfg, tmp_path / "state").checks()}


def test_doctor_lists_enabled_screens_the_rotation_never_shows(tmp_path, no_service):
    toml = TOML.replace('"claude", "sys"', '"claude", "sys", "usage", "stocks"').replace(
        "[rotation]\n", '[rotation]\nmode = "single"\nshow = { screen = "usage" }\n'
    )
    screens = doctor(tmp_path, toml)["screens"]
    assert screens["ok"] is None
    # claude stays: its alerts take the clock over even though no slot shows it
    assert screens["detail"].startswith("sys, stocks: enabled but never shown")
    assert 'mode "single" shows only usage' in screens["detail"]


def test_doctor_is_quiet_when_every_screen_is_shown(tmp_path, no_service):
    toml = TOML.replace('{ screen = "claude", seconds = 30 }', '{ screen = "sys", seconds = 30 }')
    screens = doctor(tmp_path, toml)["screens"]
    assert screens["ok"] is True and screens["detail"] == "2 enabled, each one shown"


def test_doctor_reports_how_old_each_agents_plan_limits_are(tmp_path, no_service, monkeypatch):
    import json
    import time

    from tc002.usage import gemini, limits

    now = time.time()
    limits.PATH.write_text(
        json.dumps(
            {
                "at": now - 120,
                "seven_day": {"used": 94.0, "resets_at": now + 86400},
            }
        )
    )
    gemini.PATH.write_text(
        json.dumps({"at": now - 2 * 86400, "seven_day": {"used": 100.0, "resets_at": None}})
    )
    checks = doctor(tmp_path, TOML)
    claude = checks["plan limits (claude)"]
    assert claude["ok"] is True
    assert claude["detail"] == (
        "5-hour unknown, 7-day 94 %, saved 2 min ago; the usage screen shows the 7-day figure"
    )
    gem = checks["plan limits (gemini)"]
    assert gem["ok"] is None
    assert gem["detail"].startswith("5-hour unknown, 7-day 100 %, saved 2 days ago")
    assert "shows the 7-day figure" in gem["detail"] and "older than a day" in gem["detail"]
    assert "plan limits (codex)" not in checks  # no Codex home in this test
    # Antigravity reports only the window that binds: a fresh 5-hour figure alone is fine
    gemini.PATH.write_text(
        json.dumps({"at": now - 60, "five_hour": {"used": 22.0, "resets_at": now + 3600}})
    )
    gem = doctor(tmp_path, TOML)["plan limits (gemini)"]
    assert gem["ok"] is True
    assert gem["detail"].endswith("the usage screen leaves the 7-day line empty")
