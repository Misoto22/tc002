"""Following the same clock to a new DHCP address: setup, the service, and doctor."""

import socket

import pytest

from tc002 import config
from tc002.app import App
from tc002.clock import discovery
from tc002.clock.device import Device, DeviceError
from tc002.host import launchd
from tc002.runtime import relocate
from tc002.runtime.relocate import DOWN_AFTER, LISTEN_EVERY, Relocate

MAC, SERIAL = "ccc4b277b9c0", "B0D34I008U3670947"
ME = {"mac": MAC, "serial": SERIAL}


def heard(host, mac=MAC, serial=SERIAL):
    return {"host": host, "mac": mac, "serial": serial}


# -- the clock client notices silence ---------------------------------------------------


def _closed_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_device_notes_when_the_clock_stops_answering_and_moves():
    dev = Device(f"127.0.0.1:{_closed_port()}", timeout=0.5)
    assert dev.failing_since is None
    with pytest.raises(DeviceError):
        dev.base_info()
    first = dev.failing_since
    assert first is not None
    with pytest.raises(DeviceError):
        dev.base_info()
    assert dev.failing_since == first  # since the first failure, not the latest
    dev.move("10.0.0.7")
    assert dev.host == "10.0.0.7" and dev.base == "http://10.0.0.7"
    assert dev.failing_since is None


# -- identities ---------------------------------------------------------------------


def test_same_clock_matches_mac_or_serial_only():
    assert discovery.same_clock(ME, {"mac": "CC:C4:B2:77:B9:C0"})
    assert discovery.same_clock({"serial": SERIAL}, heard("x", mac="000000000000"))
    assert not discovery.same_clock(ME, heard("x", "111111111111", "OTHER"))
    assert not discovery.same_clock({}, heard("x"))


def test_identify_takes_the_serial_from_getbase_and_the_mac_from_the_announcement(
    monkeypatch,
):
    monkeypatch.setattr(discovery, "_base_info", lambda host, timeout: {"devSn": SERIAL})
    others = [heard("10.0.0.5", "111111111111", "OTHER"), heard("10.0.0.7")]
    assert discovery.identify("10.0.0.7", listen=lambda s: others) == ME
    # not heard: the serial alone is still worth remembering
    assert discovery.identify("10.0.0.7", listen=lambda s: []) == {"serial": SERIAL}


def test_locate_never_returns_another_clock():
    other = heard("10.0.0.5", "111111111111", "OTHER")
    assert discovery.locate(ME, listen=lambda s: [other]) is None
    assert discovery.locate(ME, listen=lambda s: [other, heard("10.0.0.9")])["host"] == "10.0.0.9"
    assert discovery.locate({}, listen=lambda s: [heard("10.0.0.9")]) is None


# -- the service --------------------------------------------------------------------


class Clock:
    def __init__(self, host="10.0.0.5"):
        self.host, self.failing_since = host, None

    def move(self, host):
        self.host, self.failing_since = host, None


class Time:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def follower(dev, identity=ME, announced=(), identify=lambda host: {}):
    saved, logged, listens = {}, [], []
    t = Time()

    def locate(known, seconds):
        listens.append(t.now)
        return next((c for c in announced if discovery.same_clock(known, c)), None)

    r = Relocate(
        dev,
        identity,
        save_host=lambda h: saved.__setitem__("host", h),
        save_identity=lambda c: saved.__setitem__("clock", c),
        log=logged.append,
        clock=t,
        locate=locate,
        identify=identify,
    )
    return r, t, saved, logged, listens


def test_service_follows_the_same_clock_after_it_is_silent_a_while():
    dev = Clock()
    r, t, saved, logged, listens = follower(dev, announced=[heard("10.0.0.9")])
    assert r.tick() is None and listens == []  # answering: nothing to do
    dev.failing_since = t.now
    t.now += DOWN_AFTER - 1
    assert r.tick() is None and listens == []  # a blip is not a move
    t.now += 1
    assert r.tick() == "10.0.0.9"
    assert dev.host == "10.0.0.9" and saved == {"host": "10.0.0.9"}
    assert logged == ["clock moved: 10.0.0.5 -> 10.0.0.9 (same MAC/serial); saved to local.json"]


def test_service_never_follows_another_clock_and_listens_sparingly():
    dev = Clock()
    stranger = heard("10.0.0.9", "111111111111", "OTHER")
    r, t, saved, logged, listens = follower(dev, announced=[stranger])
    dev.failing_since = t.now
    t.now += DOWN_AFTER
    assert r.tick() is None
    t.now += LISTEN_EVERY - 1
    assert r.tick() is None and len(listens) == 1  # not again so soon
    t.now += 1
    assert r.tick() is None and len(listens) == 2
    assert dev.host == "10.0.0.5" and saved == {} and logged == []


def test_service_without_an_identity_learns_it_first_and_never_guesses():
    dev = Clock()
    asked = []
    r, t, saved, _, listens = follower(
        dev, identity=None, announced=[heard("10.0.0.9")], identify=lambda h: asked.append(h)
    )
    # nothing learned (identify returned None): stays put, even with a clock announcing
    r.tick()
    dev.failing_since = t.now
    t.now += DOWN_AFTER * 5
    assert r.tick() is None and listens == [] and dev.host == "10.0.0.5"
    assert asked == ["10.0.0.5"]

    dev2 = Clock()
    r, t, saved, _, _ = follower(
        dev2, identity=None, announced=[heard("10.0.0.9")], identify=lambda h: ME
    )
    r.tick()
    assert saved == {"clock": ME}
    dev2.failing_since = t.now
    t.now += DOWN_AFTER
    assert r.tick() == "10.0.0.9"


def test_watch_wires_the_follower_to_local_json(tmp_path, monkeypatch):
    config.save_local(host="10.0.0.5", clock=ME)
    seen = {}

    def fake_watch(dev, settings, preview_dir, once=False, relocate=None):
        seen["relocate"] = relocate

    from tc002.runtime import watcher

    monkeypatch.setattr(watcher, "watch", fake_watch)
    app = App("10.0.0.5", None, tmp_path / "state")
    app.watch()
    follow = seen["relocate"]
    assert isinstance(follow, relocate.Relocate) and follow.identity == ME
    follow.save_host("10.0.0.9")
    assert config.local()["host"] == "10.0.0.9" and app.host == "10.0.0.9"
    assert config.local()["clock"] == ME


# -- setup and doctor ----------------------------------------------------------------


def test_setup_remembers_the_clock_identity(tmp_path, monkeypatch):
    monkeypatch.setattr(discovery, "identify", lambda host: ME if host == "10.0.0.5" else {})
    App().setup_local("10.0.0.5")
    assert config.local()["clock"] == ME
    App().setup_local("10.0.0.5")  # not learnable now, same address: kept
    monkeypatch.setattr(discovery, "identify", lambda host: {})
    App().setup_local("10.0.0.5")
    assert config.local()["clock"] == ME
    App().setup_local("10.0.0.6")  # another address that says nothing: forgotten
    assert config.local()["clock"] == {}


class Silent:
    base = "http://10.0.0.5"

    def info(self):
        raise DeviceError("http://10.0.0.5/getBase: Host is down")


def test_doctor_says_where_the_clock_is_now(tmp_path, monkeypatch):
    monkeypatch.setattr(launchd, "status", lambda: "not installed")
    config.save_local(host="10.0.0.5", clock=ME)
    monkeypatch.setattr(
        discovery, "_listen", lambda seconds=0: [heard("10.0.0.3", "111111111111", "X")]
    )
    app = App("10.0.0.5", None, tmp_path / "state", device=Silent)
    detail = {c["name"]: c for c in app.checks()}["clock"]["detail"]
    assert detail == "http://10.0.0.5/getBase: Host is down"  # another clock: not it

    monkeypatch.setattr(discovery, "_listen", lambda seconds=0: [heard("10.0.0.9")])
    clock = {c["name"]: c for c in app.checks()}["clock"]
    assert clock["ok"] is False
    assert "now announces itself at 10.0.0.9" in clock["detail"]
    assert "tc002 setup --host 10.0.0.9" in clock["detail"]
