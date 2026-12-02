"""Following the clock to a new DHCP address while `tc002 watch` runs.

Every thread of the service talks to one `Device`, which notes when the clock stopped
answering (`failing_since`). Once it has been silent for DOWN_AFTER, this listens for
the clock's own UDP announcement; when the clock with the remembered MAC or serial
announces itself at another address, every later request goes there (`Device.move`),
the address is saved as `tc002 setup` would, and one line is logged. A clock with a
different MAC and serial is never followed.

A service set up before tc002 remembered identities learns its clock's MAC and serial
the first time the clock answers, so the next move can be followed.
"""

import time

from ..clock import discovery

CHECK_EVERY = 5  # seconds between looks at the clock's health
DOWN_AFTER = 60  # silent this long before listening for it elsewhere
LISTEN_FOR = 5.0  # one listen; clocks announce about once a second
LISTEN_EVERY = 60  # between listens while the clock stays lost
LEARN_EVERY = 600  # between tries to learn an identity that could not be learned


class Relocate:
    """`save_host(host)` and `save_identity({"mac", "serial"})` persist what this finds
    (local.json, through the app layer); `identity` is what was remembered at setup."""

    def __init__(
        self,
        device,
        identity,
        save_host,
        save_identity,
        log,
        clock=time.monotonic,
        locate=None,
        identify=None,
    ):
        self.device, self.log, self.clock = device, log, clock
        self.identity = discovery.identity(identity or {})
        self.save_host, self.save_identity = save_host, save_identity
        self._locate = locate or discovery.locate
        self._identify = identify or discovery.identify
        self._listened = self._learned = None

    def _due(self, last, every):
        return last is None or self.clock() - last >= every

    def tick(self):
        """One look; returns the new host when the clock was followed, else None."""
        since = self.device.failing_since
        if since is None:
            if not self.identity and self._due(self._learned, LEARN_EVERY):
                self._learned = self.clock()
                learned = self._identify(self.device.host)
                if learned:
                    self.identity = learned
                    self.save_identity(learned)
            return None
        if not self.identity or self.clock() - since < DOWN_AFTER:
            return None
        if not self._due(self._listened, LISTEN_EVERY):
            return None
        self._listened = self.clock()
        found = self._locate(self.identity, LISTEN_FOR)
        if found is None or found["host"] == self.device.host:
            return None  # not heard, or there and just not answering HTTP yet
        old = self.device.host
        self.device.move(found["host"])
        self.save_host(found["host"])
        self.log(f"clock moved: {old} -> {found['host']} (same MAC/serial); saved to local.json")
        return found["host"]

    def run(self, stop):
        while not stop.is_set():
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001 — must not take the service down
                self.log(f"[relocate] failed: {type(exc).__name__}: {exc}")
            stop.wait(CHECK_EVERY)
