"""Use cases that only read: is everything healthy, what is on the clock, what is set."""

import json
import subprocess
import time
from pathlib import Path

from .. import config
from ..clock import builtins, discovery
from ..clock.device import MIN_FIRMWARE, DeviceError, firmware
from ..host import claude_hooks, connections, executable, launchd, statusline
from ..runtime import freshness, night, watcher
from ..screens import NETWORKED, SCREENS
from ..state import focus as focus_timer
from ..state import hold, sessions
from ..usage import claude, codex, gemini, limits
from . import catalog, clock_report
from .agents import Agents


class Reads:
    # -- summaries ----------------------------------------------------------------

    def status(self):
        """A short summary: clock reachable?, service, screen dark?, focus, live hold."""
        settings = self.settings_or_none()
        clock = {"host": self.host, "online": False}
        if not self.host and not self._device_factory:
            clock["error"] = "no clock configured"
        else:
            try:
                dev = self.device()
                base = dev.base_info()
                clock |= {
                    "online": True,
                    "firmware": base.get("appVer"),
                    "customApps": dev.apps(),
                }
            except DeviceError as exc:
                clock["error"] = str(exc)
        return {
            "clock": clock,
            "config": settings.source if settings else "tc002.toml is invalid",
            "service": launchd.status().splitlines()[0],
            "night": night.status(settings),
            "focus": self.focus_now(),
            "liveHoldSeconds": round(hold.active()),
        }

    def overview(self):
        """Everything the settings UI shows on load: tc002.toml, the clock, this Mac."""
        settings = self.settings()
        return {
            "night": night.status(settings),
            "config": {
                "path": str(self.config_path) if self.config_path else None,
                "shown": _home_relative(self.config_path),
                "data": config.to_data(settings),
                # sent back with a save: a file changed since is not overwritten
                "version": self.config_version(),
            },
            "clock": self.clock_state(settings),
            "integrations": self.integrations(),
            "agents": self.agents(),
            "freshness": freshness.read(),
            "focus": self.focus_now(),
            "connections": self.connections(),
            **catalog.ui(),
        }

    def screens(self):
        """Every live screen tc002 can draw and every built-in app, and which are in use."""
        settings = self.settings_or_none() or config.Settings()
        seconds = {s.screen or s.builtin: s.seconds for s in settings.schedule if s}
        return {
            "screens": [
                {
                    "name": name,
                    "enabled": name in settings.screens,
                    "rotationSeconds": seconds.get(name),
                    "networked": name in NETWORKED,
                }
                for name in SCREENS
            ],
            "builtins": [
                {
                    "name": key,
                    "category": b.category,
                    "kept": key in settings.keep_builtins,
                    "rotationSeconds": seconds.get(key),
                }
                for key, b in builtins.CATALOGUE.items()
            ],
            "rotationMode": settings.rotation_mode,
        }

    def now_showing(self):
        """What tc002 is driving the screen with. The clock itself does not report which
        app is on screen, so this is tc002's side: night, live hold, focus, rotation."""
        settings = self.settings_or_none() or config.Settings()
        dark = night.status(settings)
        held = round(hold.active())
        if dark["dark"]:
            driver = "night: the screen is fully dark"
        elif held:
            driver = f"live preview from the settings UI ({held}s left)"
        else:
            driver = f"rotation ({settings.rotation_mode})"
        return {
            "driver": driver,
            "night": dark,
            "liveHoldSeconds": held,
            "focus": self.focus_now(),
            "rotation": [
                {"screen": s.screen, "builtin": s.builtin, "seconds": s.seconds}
                for s in settings.schedule
                if s
            ],
            "service": launchd.status().splitlines()[0],
        }

    def config_data(self):
        """tc002.toml as a JSON document (what save_config takes back), its path and version."""
        return {
            "path": str(self.config_path) if self.config_path else None,
            "data": config.to_data(self.settings()),
            "version": self.config_version(),
        }

    def clock_state(self, settings=None):
        """Everything the clock reports that tc002 manages, plus drift from tc002.toml.
        Never raises for an offline clock: `{"online": False, "error": ...}`."""
        if not self.host and not self._device_factory:
            return {"online": False, "error": "no clock configured"}
        return clock_report.clock_state(self.device(), self.host, settings or self.settings())

    def integrations(self):
        try:
            exe = executable()
            hooks, wrapped = claude_hooks.status(exe), statusline.status(exe)
        except RuntimeError as exc:
            hooks, wrapped = {"error": str(exc)}, False
        return {"service": launchd.status(), "hooks": hooks, "statusline": wrapped}

    def connections(self):
        """Which connections (Home Assistant, calendars, ...) have their secrets set."""
        try:
            return connections.status(self.settings_or_none())
        except OSError, subprocess.SubprocessError:
            return {}  # no Keychain here (not macOS): the UI says so

    def agents(self):
        """Each coding-agent session's state and each agent's usage and limits."""
        if getattr(self, "_agents", None) is None:
            self._agents = Agents()  # keeps transcript readers between calls
        return self._agents.snapshot()

    def checks(self):
        """`tc002 doctor`: [{"name", "ok": True/False/None (warning), "detail"}]."""
        out = []

        def check(ok, name, detail=""):
            out.append({"name": name, "ok": ok, "detail": detail})

        settings = self.settings_or_none()
        check(settings is not None, "config", settings.source if settings else "invalid")
        if not self.host:
            check(False, "clock", "no host: run `tc002 setup --host <IP>`")
        else:
            try:
                dev = self.device()
                base = dev.info()["base"]
                fw = firmware(base.get("appVer"))
                check(True, "clock", f"{dev.base} firmware {base.get('appVer')}")
                check(
                    fw >= MIN_FIRMWARE or None,
                    "firmware",
                    "screen switching supported" if fw >= MIN_FIRMWARE else "update for switching",
                )
                check(True, "custom apps", ", ".join(dev.apps()) or "(none)")
                if settings is not None:
                    hidden = builtins.hidden(dev)
                    blocked = sorted(clock_report.wanted_builtins(settings) & hidden)
                    check(
                        not blocked or None,
                        "built-in apps",
                        f"{', '.join(blocked)}: this clock's firmware hides it, so it is never "
                        "shown; take it out of keep_builtins and the rotation"
                        if blocked
                        else "every kept app can be shown",
                    )
                    social = dev.category_config("social")
                    check(*_social_accounts(settings, social, hidden))
            except DeviceError as exc:
                check(False, "clock", str(exc) + self._where_now())
        if settings is not None:
            check(*_unshown_screens(settings))
            for name, data in _limit_sources(time.time()):
                check(*_limits_check(name, data, time.time()))
        status = launchd.status()
        check(status.startswith("state: running") or None, "service", status.splitlines()[0])
        try:
            hook_state = claude_hooks.status(executable())
            check(all(hook_state.values()) or None, "hooks", json.dumps(hook_state))
        except RuntimeError as exc:
            check(None, "hooks", str(exc))
        try:
            wrapped = statusline.status(executable())
        except RuntimeError:
            wrapped = False
        check(wrapped or None, "status line", "saves plan limits")
        known = sessions.load()
        if known:
            latest = f"{known[0].project} {known[0].state} {time.time() - known[0].since:.0f}s ago"
            check(True, "sessions", f"{len(known)} known, latest: {latest}")
        else:
            check(True, "sessions", "none yet")
        return out

    def _where_now(self):
        """For a clock that does not answer: where the same clock (MAC or serial in
        local.json) announces itself now, as a sentence to add; "" when not heard."""
        heard = discovery.locate(config.local().get("clock"))
        if heard is None or heard["host"] == self.host:
            return ""
        return (
            f". This clock now announces itself at {heard['host']}: run "
            f"`tc002 setup --host {heard['host']}` (the service follows it by itself "
            "after a minute)"
        )

    # -- the clock ----------------------------------------------------------------

    def base_info(self):
        """Firmware, network and serial: the cheapest call that proves the clock is there."""
        return self.device().base_info()

    def clock_check(self):
        """Ask the clock for its firmware and network now, and time the answer. Never
        raises for an offline clock: `{"ok": False, "error", "ms"}`."""
        started = time.monotonic()
        try:
            base = self.device().base_info()
        except DeviceError as exc:
            ms = round((time.monotonic() - started) * 1000)
            return {"ok": False, "error": str(exc)[:200], "ms": ms}
        return {
            "ok": True,
            "ms": round((time.monotonic() - started) * 1000),
            "facts": [
                ["firmware", str(base.get("appVer", "?"))],
                ["mcu", str(base.get("mcuVer", "?"))],
                ["ip", str(base.get("ip", self.host))],
                ["wifi", str(base.get("ssid", "?"))],
            ],
        }

    def info(self):
        return self.device().info()

    def custom_apps(self):
        return self.device().apps()

    def layout(self):
        dev = self.device()
        return {
            "categories": builtins.snapshot(dev),
            "carouselSpeed": dev.config().get("carouselSpeed"),
            "keepBuiltins": list(self.settings().keep_builtins),
        }

    # -- timers -------------------------------------------------------------------

    def night_status(self):
        return night.status(self.settings_or_none())

    def focus_now(self):
        now = focus_timer.current()
        return {"phase": now[0], "left": round(now[1])} if now else None


SOCIAL = {k for k, b in builtins.CATALOGUE.items() if b.category == "social"}
LIMITS_OLD = 86400  # plan-limit figures older than a day are reported as old
WINDOW_NAMES = {"five_hour": "5-hour", "seven_day": "7-day"}


def _social_accounts(settings, social, hidden):
    """(ok, name, detail): social apps tc002.toml keeps or rotates that the clock has no
    account (uid) for, so they show nothing. Hidden ones are the "built-in apps" check's."""
    infos = social.get("socialInfos") or {}
    wanted = clock_report.wanted_builtins(settings) & SOCIAL
    empty = sorted(
        k for k in wanted - hidden if not str((infos.get(k) or {}).get("uid") or "").strip()
    )
    if not empty:
        shown = sorted(wanted - hidden)
        if shown:
            detail = f"{', '.join(shown)}: account set"
        else:
            detail = "none kept that this clock can show" if wanted else "none kept"
        return True, "social apps", detail
    unapplied = [k for k in empty if str(settings.apps.get(k, {}).get("uid") or "").strip()]
    fix = (
        "run `tc002 layout apply` to send the uid in tc002.toml"
        if unapplied == empty
        else "set its uid under [apps.<name>] in tc002.toml (or in `tc002 ui`) and apply, "
        "or take it out of keep_builtins and the rotation"
    )
    return (
        None,
        "social apps",
        f"{', '.join(empty)}: the clock has no account (uid) for it, so it shows nothing; {fix}",
    )


def _unshown_screens(settings):
    """(ok, name, detail): enabled screens the rotation never shows (the service skips them)."""
    unseen = watcher.unshown(settings)
    if not unseen:
        return True, "screens", f"{len(settings.screens)} enabled, each one shown"
    if settings.rotation_mode == config.SINGLE and settings.pinned:
        why = f'rotation mode "single" shows only {settings.pinned.label}'
    else:
        why = "not in the rotation"
    return (
        None,
        "screens",
        f"{', '.join(unseen)}: enabled but never shown ({why}), so the service does not run "
        "them; add them to the rotation or take them out of [screens] enabled",
    )


def _limit_sources(now):
    """(agent, limits in limits.py's file shape) for each agent this Mac has."""
    if limits.PATH.exists() or Path(claude.PROJECTS).is_dir():
        yield "claude", limits.saved()
    if Path(codex.home()).is_dir():
        yield "codex", codex.latest_limits(now=now)
    if gemini.PATH.exists() or Path(gemini.paths.ANTIGRAVITY_DAEMON).is_dir():
        yield "gemini", limits.saved(gemini.PATH)


def _limits_check(agent, data, now):
    """(ok, name, detail): are the usage screen's 5-hour and 7-day figures known, and how old."""
    name = f"plan limits ({agent})"
    if not isinstance(data.get("at"), int | float):
        return None, name, "none saved yet: the usage screen shows -- for both"
    figures = limits.current(data, now)
    parts, unknown = [], []
    for window, label in WINDOW_NAMES.items():
        key = limits.WINDOWS[window]
        if key not in figures:
            unknown.append(label)
            parts.append(f"{label} unknown")
        else:
            parts.append(f"{label} {figures[key]:g} %")
    age = now - data["at"]
    parts.append(f"saved {_ago(age)} ago")
    detail = ", ".join(parts)
    # One figure is enough: a plan may report only the 7-day one (the screen leads with
    # it), and Antigravity reports only the window that binds now (the 7-day line stays
    # empty). Only when neither is known does the screen show --.
    if unknown == ["5-hour"]:
        detail += "; the usage screen shows the 7-day figure"
    elif unknown == ["7-day"]:
        detail += "; the usage screen leaves the 7-day line empty"
    elif unknown:
        detail += "; the usage screen shows -- for both"
    if age > LIMITS_OLD:
        detail += f"; older than a day: {agent} has not reported since"
    return (len(unknown) < 2 and age <= LIMITS_OLD) or None, name, detail


def _ago(seconds):
    seconds = max(0, seconds)
    for size, unit in ((86400, "days"), (3600, "h"), (60, "min")):
        if seconds >= 1.5 * size:
            return f"{seconds / size:.0f} {unit}"
    return f"{seconds:.0f} s"


def _home_relative(path):
    """The config path as a person reads it: ~/… rather than the home directory."""
    if not path:
        return None
    home = str(Path.home())
    text = str(path)
    return "~" + text[len(home) :] if text.startswith(home + "/") else text
