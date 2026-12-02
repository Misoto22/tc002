"""HTTP client for the TC002 stock firmware's local API.

Endpoints follow Ulanzi's protocol reference
(github.com/UlanziTechnology/Ulanzi-U-Clock-TC002/tree/main/protocol).
"""

import http.client
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

# The clock is always on the LAN; an HTTP_PROXY (e.g. a local Clash on :7890) cannot
# reach it and makes every request hang, so this client never uses a proxy.
_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# Built-in app categories whose config carries per-app `enable` flags and an order.
CATEGORY_ENDPOINTS = {
    "tools": ("/getToolsConfig", "/setToolsConfig", "toolsInfos", "toolsOrder"),
    "social": ("/getSocial", "/setSocial", "socialInfos", "socialOrder"),
    "calendar": ("/getCalendar", "/setCalendar", "calendarInfos", "calendarOrder"),
}


# Oldest firmware tc002 fully works with: /api/switchDiyApp arrived in V1.1.0.
MIN_FIRMWARE = (1, 1, 0)


def firmware(app_ver):
    """ "V1.1.3" -> (1, 1, 3); (0,) when unreadable."""
    return tuple(int(n) for n in re.findall(r"\d+", app_ver or "")[:3]) or (0,)


class DeviceError(RuntimeError):
    """The clock was unreachable (`status` None) or answered with an HTTP error `status`."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class Device:
    """One TC002 on the LAN, addressed by IP or host name."""

    def __init__(self, host, timeout=5):
        self.base = f"http://{host}"
        self.timeout = timeout
        # monotonic time of the first "no answer" since the last reply, None while the
        # clock answers; runtime/relocate.py reads it to notice a clock that moved
        self.failing_since = None

    @property
    def host(self):
        return self.base.removeprefix("http://")

    def move(self, host):
        """Send every later request to `host` (the same clock at a new DHCP address)."""
        self.base = f"http://{host}"
        self.failing_since = None

    def _request(self, path, body=None, method=None, timeout=None, attempts=2):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(
            self.base + path,
            data=data,
            method=method or ("GET" if body is None else "POST"),
            headers={"Content-Type": "application/json"},
        )
        # The clock's Wi-Fi power saving can drop the first request after idle; retry once.
        for attempt in range(1, attempts + 1):
            try:
                with _DIRECT.open(req, timeout=timeout or self.timeout) as resp:
                    raw = resp.read()
                self.failing_since = None
                break
            except urllib.error.HTTPError as exc:
                self.failing_since = None  # it answered, if only with an error
                raise DeviceError(
                    f"{self.base}{path}: HTTP {exc.code} {exc.reason}", exc.code
                ) from exc
            except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
                # HTTPException: IncompleteRead, BadStatusLine, RemoteDisconnected ... from
                # a clock whose Wi-Fi dropped mid-reply
                if attempt == attempts:
                    if self.failing_since is None:
                        self.failing_since = time.monotonic()
                    raise DeviceError(f"{self.base}{path}: {exc}") from exc
        try:
            reply = json.loads(raw) if raw else {}
        except json.JSONDecodeError as exc:
            raise DeviceError(f"{self.base}{path}: non-JSON reply {raw[:80]!r}") from exc
        if isinstance(reply, dict) and reply.get("code") not in (None, 200):
            raise DeviceError(f"{self.base}{path}: device rejected request: {reply}")
        return reply

    # -- custom (DIY) apps ------------------------------------------------------

    def push(self, app, frame, **request):
        """Create or replace the custom app `app` with `frame` (text/image/draw)."""
        return self._request("/api/custom?name=" + urllib.parse.quote(app), frame, **request)

    def remove(self, app, **request):
        """An empty body deletes the custom app. `request` (timeout, attempts) lets a
        shutdown give up fast on a clock that is off."""
        return self.push(app, {}, **request)

    def apps(self):
        return self._request("/api/customList").get("apps", [])

    def switch_custom(self, app):
        """Bring a custom app to the screen (firmware V1.1.0+)."""
        return self._request("/api/switchDiyApp?name=" + urllib.parse.quote(app), method="POST")

    # -- built-in apps ----------------------------------------------------------

    def switch_builtin(self, category, index):
        return self._request("/switchApp", {"type": category, "index": index})

    def category_config(self, category):
        """Full config of a built-in category, e.g. tools → toolsInfos + toolsOrder."""
        get_path, _, _, _ = CATEGORY_ENDPOINTS[category]
        return self._request(get_path)

    def set_category_config(self, category, body):
        _, set_path, _, _ = CATEGORY_ENDPOINTS[category]
        return self._request(set_path, body)

    # -- device -----------------------------------------------------------------

    def config(self):
        return self._request("/getConfig")

    def set_config(self, **fields):
        """Merge `fields` into the global config (brightness, carouselSpeed, ...)."""
        return self._request("/setConfig", fields)

    def base_info(self):
        """Firmware, network and serial: the cheapest call that proves a TC002 is there."""
        return self._request("/getBase")

    def info(self):
        return {"base": self.base_info(), "config": self.config()}
