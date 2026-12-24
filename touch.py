"""Taps, swipes and types on a phone.

iOS 27 and later have a service for remote input in the developer image. Older versions need WebDriverAgent:
a test runner that iOS allows to touch other apps. "iphonectl install-wda" signs and installs it. It is
started here through the paired connection, and then takes requests over HTTP on port 8100 of the phone. Our build of it
answers only requests with a key that is new every time it starts.

Positions are percentages of the screen, counted from the top left, so they fit every model.
"""

import asyncio
import http.client
import json
import logging
import os
import secrets
import sys
import time
import warnings
from pathlib import Path

import appstate
import device
from device import explain
from pymobiledevice3.exceptions import InvalidServiceError, StartServiceError
from pymobiledevice3.services.dvt.testmanaged.dtx_services import XCUITestListener
from pymobiledevice3.services.dvt.testmanaged.xcuitest import TestConfig, XCUITestService
from pymobiledevice3.services.installation_proxy import InstallationProxyService

PORT = 8100
IDLE = 900  # seconds after which the dashboard stops an unused WebDriverAgent
FIRST_WITH_INPUT = 27
RUNNER = "WebDriverAgentRunner-Runner"
HOME = (0x0C, 0x40)  # the Home button in the USB standard. Phones without one still understand it
WITH_HOME_BUTTON = ("iPhone12,8", "iPhone14,6")  # iPhone SE, the only ones among those with iOS 27
HOLD_UP = {"kind": "path", "path": [(50, 99.5, 0), (50, 62, 350), (50, 60, 450), (50, 60, 1150)]}


class NotRunning(Exception):
    pass


class AppSilent(RuntimeError):
    """The app on screen does not answer WebDriverAgent: it crashed, hangs, or is just opening or closing."""


class SessionGone(RuntimeError):
    pass


def major(version):
    return int(str(version).split(".")[0])


def check(action):
    """Raises ValueError unless this is a complete action."""
    kind = action.get("kind")
    if kind == "type":
        if not isinstance(action.get("text"), str) or not 0 < len(action["text"]) <= 2000:
            raise ValueError("the text must have 1 to 2000 characters")
        return
    if kind in ("home", "recent"):
        return
    if kind == "path":
        path = action.get("path")
        if not isinstance(path, (list, tuple)) or not 2 <= len(path) <= 2000:
            raise ValueError("a gesture needs 2 to 2000 points")
        before = 0
        for x, y, ms in path:
            if not (0 <= x <= 100 and 0 <= y <= 100 and before <= ms <= 20000):
                raise ValueError("this gesture has a point outside the screen or the time")
            before = ms
        return
    if kind not in ("tap", "swipe"):
        raise ValueError("unknown action")
    for name in ("x", "y") if kind == "tap" else ("x", "y", "x2", "y2"):
        if not isinstance(action.get(name), (int, float)) or not 0 <= action[name] <= 100:
            raise ValueError("positions are percentages of the screen, from 0 to 100")


def path_of(action):
    """Every gesture as the way of one finger: points of (x %, y %, milliseconds since the start)."""
    if action["kind"] == "tap":
        path = [(action["x"], action["y"], 0), (action["x"], action["y"], 60)]
    elif action["kind"] == "swipe":
        path = [(action["x"], action["y"], 0), (action["x2"], action["y2"], 300)]
    else:
        path = [tuple(p) for p in action["path"]]
    start, end = path[0][2], path[-1][2]
    moved = any(p[:2] != path[0][:2] for p in path)
    shortest = 180 if moved else 60  # anything faster can reach the phone as a single jump, which iOS ignores
    if end - start < 1:
        return [(*path[0][:2], 0), (*path[-1][:2], shortest)]
    stretch = max(1.0, shortest / (end - start))
    return [(x, y, (ms - start) * stretch) for x, y, ms in path]


def at(path, ms):
    """Where the finger is at this moment."""
    for (x1, y1, t1), (x2, y2, t2) in zip(path, path[1:]):
        if ms <= t2:
            part = (ms - t1) / (t2 - t1) if t2 > t1 else 1
            return x1 + (x2 - x1) * part, y1 + (y2 - y1) * part
    return path[-1][:2]


def reason(error):
    """What the phone says in an error, with the errors inside it. The library shows only that there was one."""
    found, seen = [], 0
    while error is not None and seen < 5:
        info = getattr(error, "user_info", None) or {}
        for key in ("NSLocalizedDescription", "NSLocalizedFailureReason", "NSLocalizedRecoverySuggestion", "NSDebugDescription"):
            text = str(info.get(key) or "").strip()
            if text and not any(text in other for other in found):
                found.append(text)
        if not info:
            found.append(f"{getattr(error, 'domain', type(error).__name__)} code {getattr(error, 'code', '?')}")
        error, seen = info.get("NSUnderlyingError"), seen + 1
    return " / ".join(found) or "no reason given"


class Refusal(XCUITestListener):
    """Keeps the reason when iOS does not let WebDriverAgent control the phone."""

    def __init__(self):
        self.reason = None

    async def initialization_for_ui_testing_did_fail(self, error):
        self.reason = self.reason or reason(error)

    async def did_fail_to_bootstrap(self, error):
        self.reason = self.reason or reason(error)


class Wda:
    """WebDriverAgent on one phone. The key is saved while it runs, so that "iphonectl tap" can use the one
    that the dashboard started, which is much faster than starting its own."""

    def __init__(self, ip, udid):
        self.ip, self.udid = ip, udid
        self.task = self.key = self.session = None
        self.used = 0.0
        self.adopted = False  # running, but started by a dashboard that has ended since
        self.file = Path.home() / ".iphonectl" / f"wda-{udid}.json"

    def _request(self, method, path, body, limit):
        connection = http.client.HTTPConnection(self.ip, PORT, timeout=limit)
        try:
            data = json.dumps(body).encode() if body is not None else None
            connection.request(method, path, data, {"X-Iphonectl-Key": self.key, "Content-Type": "application/json"})
            answer = connection.getresponse()
            return answer.status, answer.read()
        except (OSError, http.client.HTTPException) as e:
            raise NotRunning(f"WebDriverAgent does not answer at {self.ip}:{PORT} ({explain(e)})") from e
        finally:
            connection.close()

    async def ask(self, method, path, body=None, limit=30):
        status, data = await asyncio.to_thread(self._request, method, path, body, limit)
        try:
            answer = json.loads(data)
        except ValueError:
            raise NotRunning("something else answers on the port of WebDriverAgent") from None
        value = answer.get("value")
        if status >= 400:
            if isinstance(value, dict) and value.get("error") == "invalid session id":
                raise SessionGone("the session with WebDriverAgent ended")
            if isinstance(value, dict) and value.get("error") == "stale element reference":
                raise AppSilent("the app on screen does not answer. It may have crashed or be hanging: close it and open it again")
            raise RuntimeError(str(value.get("message") if isinstance(value, dict) else value).splitlines()[0])
        return answer

    async def _run(self):
        """Keeps the test session open. WebDriverAgent runs for as long as this does."""
        async with device.session(self.ip, self.udid) as lockdown, device.developer(lockdown) as services:
            apps = await appstate.installed_apps(lockdown)
            bundle = next((b for b, info in apps.items() if info.get("CFBundleExecutable") == RUNNER), None)
            if bundle is None:
                raise RuntimeError("WebDriverAgent is not installed on this phone. Run: iphonectl install-wda <name>")
            config = await TestConfig.create_for(services, bundle)
            config.runner_app_env = {"USE_PORT": str(PORT), "IPHONECTL_KEY": self.key}
            refusal = Refusal()
            try:
                await XCUITestService(services).run(config, listener=refusal)
            finally:
                if refusal.reason and not isinstance(sys.exc_info()[1], asyncio.CancelledError):  # says more than whatever happens to the connection after it
                    raise RuntimeError(
                        f"iOS does not let it control the phone ({refusal.reason}). Look at the phone while it starts: it can "
                        "ask for the passcode to enable UI Automation. Settings > Developer > Enable UI Automation must be on")

    async def _on_screen(self):
        async with device.session(self.ip, self.udid) as lockdown, device.developer(lockdown) as services:
            info = await appstate.installed_apps(lockdown)
            async with device.instruments(services) as dvt:
                apps, marked = await appstate.running_apps(services, dvt, info)
                return [apps[pid] for pid in await appstate.front_apps(dvt, apps, marked, info) if apps[pid] in info]

    async def _left_over(self):
        """True if a WebDriverAgent runs whose key is not known here, so that it cannot be asked to stop."""
        if self.key is None:
            self.key = "none"
        try:
            await asyncio.to_thread(self._request, "GET", "/status", None, 4)
            return True
        except NotRunning:
            return False
        finally:
            self.key = None

    async def find(self):
        """True if one is already running and we have its key."""
        if self.key is None:
            try:
                self.key = json.loads(self.file.read_text())["key"]
            except (OSError, ValueError, KeyError):
                return False
        tries = 4 if self.task is not None and not self.task.done() else 1  # ours still runs, so this is only the network
        for n in range(tries):
            try:
                await self.ask("GET", "/status", limit=4)
                return True
            except (NotRunning, RuntimeError):
                if n < tries - 1:
                    await asyncio.sleep(1)
        self.key = self.session = None
        return False

    async def adopt(self):
        """Takes over one that an earlier dashboard left running, so that it does not run forever."""
        if self.task is None and await self.find():
            self.adopted, self.used = True, time.monotonic()

    @property
    def running(self):
        return self.adopted or (self.task is not None and not self.task.done())

    def ending(self):
        """Why the one that was started here is not running anymore."""
        if self.task is None or not self.task.done() or self.task.cancelled():
            return "it was stopped"
        error = self.task.exception()
        return explain(error) if error else "iOS ended it"

    async def active_app(self):
        """The bundle ID of the app on screen."""
        return (await self.ask("GET", "/wda/activeAppInfo", limit=15))["value"].get("bundleId")

    async def app(self, what, bundle):
        """what: activate or terminate."""
        for attempt in range(2):
            if self.session is None:
                await self._open_session()
            try:
                await self.ask("POST", f"/session/{self.session}/wda/apps/{what}", {"bundleId": bundle}, 45)
                return
            except SessionGone:
                self.session = None
                if attempt:
                    raise

    async def start(self):
        await self.stop()
        try:
            front = await device.contained(self._on_screen(), 45)
        except (InvalidServiceError, StartServiceError):
            raise
        except Exception:
            front = []  # then the home screen is what stays
        self.key = secrets.token_urlsafe(32)
        self.task = asyncio.create_task(device.contained(self._run()))
        end = time.monotonic() + 75
        while True:
            await asyncio.sleep(0.5)
            if self.task.done():
                error = None if self.task.cancelled() else self.task.exception()
                self.task = None
                if isinstance(error, (InvalidServiceError, StartServiceError)):
                    raise error
                if isinstance(error, device.DROPPED):
                    self.key = None
                    if await self._left_over():
                        raise RuntimeError("an old WebDriverAgent is still running on the phone and blocks a new one. Close "
                                           "WebDriverAgentRunner in the phone's list of open apps, or restart the phone")
                    raise RuntimeError("the phone's service for app control is not responding, and taps need it. Pictures "
                                       "use another one. If this stays, restart the phone, unlock it, and mount the "
                                       "developer image")
                if "looking up pid" in str(error):  # iOS says that it opened the app, but there is none
                    raise RuntimeError("iOS refused to run WebDriverAgent. Install it again: iphonectl install-wda <name>. If "
                                       "that does not help, open WebDriverAgentRunner on the phone and see what it says")
                raise RuntimeError(f"WebDriverAgent did not start: {explain(error) if error else 'it ended at once'}")
            try:
                await self.ask("GET", "/status", limit=4)
                break
            except (NotRunning, RuntimeError):
                if time.monotonic() > end:
                    await self.stop()
                    raise RuntimeError(
                        "WebDriverAgent did not answer within 75 seconds. Look at the phone: it must be unlocked, Settings > "
                        "Developer > Enable UI Automation must be on, and it may be asking for the passcode or for trust"
                    ) from None
        self.file.parent.mkdir(exist_ok=True)
        self.file.write_text(json.dumps({"key": self.key}))
        if front:  # starting the runner put it in front of the app that was open
            # Not through app control, which iOS 16 and earlier can refuse while WebDriverAgent is running.
            try:
                await self.app("activate", front[0])
            except (NotRunning, RuntimeError):
                pass  # the app then stays in the background, which is no reason to give up
            await asyncio.sleep(1)

    async def _open_session(self):
        answer = await self.ask("POST", "/session", {"capabilities": {"alwaysMatch": {}}}, 60)
        self.session = answer.get("sessionId") or answer["value"]["sessionId"]
        # Do not wait for the app to become quiet, which can take a minute in apps that keep moving.
        settings = {"waitForIdleTimeout": 0, "animationCoolOffTimeout": 0}
        await self.ask("POST", f"/session/{self.session}/appium/settings", {"settings": settings})

    async def do(self, action):
        if not await self.find():
            await self.start()
        try:
            await self._patient(action)
        except SessionGone:  # another iphonectl used the same WebDriverAgent, which knows only one session
            self.session = None
            await self._patient(action)

    async def _measure_by(self, app):
        await self.ask("POST", f"/session/{self.session}/appium/settings", {"settings": {"defaultActiveApplication": app}})

    async def _patient(self, action):
        """WebDriverAgent asks the app on screen how large it is before it touches anything, so an app that crashed or hangs
        would block every tap. Nothing was touched yet when that fails, so trying again cannot tap twice."""
        try:
            await self._do(action)
            return
        except AppSilent:
            await asyncio.sleep(1)  # an app that is just opening or closing
        try:
            await self._do(action)
            return
        except AppSilent:
            pass
        # Ask the home screen instead, which always runs. Not always, because it does not turn with an app in landscape.
        await self._measure_by("com.apple.springboard")
        try:
            await self._do(action)
        finally:
            try:
                await self._measure_by("auto")
            except (NotRunning, RuntimeError):
                self.session = None  # a new session starts with the normal setting

    async def _do(self, action):
        self.used = time.monotonic()
        if self.session is None:
            await self._open_session()
        if action["kind"] == "type":
            await self.ask("POST", f"/session/{self.session}/wda/keys", {"value": list(action["text"])}, 120)
            return
        if action["kind"] in ("home", "recent"):  # pressing it twice shows the open apps
            for _ in range(1 if action["kind"] == "home" else 2):
                body = {"page": HOME[0], "usage": HOME[1], "duration": 0.05}
                await self.ask("POST", f"/session/{self.session}/wda/performIoHidEvent", body)
            return
        size = (await self.ask("GET", f"/session/{self.session}/window/size"))["value"]

        def move(x, y, ms):  # the last point is still on the screen
            return {"type": "pointerMove", "duration": round(ms), "x": min(size["width"] * x / 100, size["width"] - 1),
                    "y": min(size["height"] * y / 100, size["height"] - 1)}

        # The phone itself keeps the time here, so the network cannot disturb the gesture.
        path = path_of(action)
        steps = max(1, round(path[-1][2] / 30))
        every = path[-1][2] / steps
        still = all(p[:2] == path[0][:2] for p in path)
        middle = [{"type": "pause", "duration": round(path[-1][2])}] if still else [
            move(*at(path, every * n), every) for n in range(1, steps + 1)]
        finger = [move(*path[0][:2], 0), {"type": "pointerDown", "button": 0}, *middle, {"type": "pointerUp", "button": 0}]
        body = {"actions": [{"type": "pointer", "id": "finger", "parameters": {"pointerType": "touch"}, "actions": finger}]}
        await self.ask("POST", f"/session/{self.session}/actions", body, 60)

    async def stop(self):
        """Stops only a WebDriverAgent that was started or adopted here."""
        task, self.task = self.task, None
        if task is None and not self.adopted:
            return
        self.adopted = False
        try:
            await self.ask("GET", "/wda/shutdown", limit=4)
        except (NotRunning, RuntimeError):
            pass  # it answers this one in plain text
        if task is not None:
            await asyncio.wait({task}, timeout=5)
            if not task.done():
                task.cancel()
                await asyncio.wait({task}, timeout=5)
            if task.done() and not task.cancelled():
                task.exception()  # it was asked to stop, so how it ended does not matter
        self.key = self.session = None
        self.file.unlink(missing_ok=True)


async def type_new(services, text):
    from pymobiledevice3.remote.core_device import hid_service as hid

    keys = hid.ASCII_TO_HID
    unknown = sorted({c for c in text if c not in keys})
    if unknown:
        raise ValueError(f"on this iOS version only plain English characters can be typed, not {' '.join(unknown)}")
    async with hid.touch_session(services) as service:
        keyboard = await service.create_keyboard_service()
        for c in text:
            usage, shift = keys[c]
            held = (hid.KEY_LEFT_SHIFT,) if shift else ()
            if shift:
                await service.send_keyboard(keyboard, held)
                await asyncio.sleep(0.04)
            await service.send_keyboard(keyboard, (*held, usage))
            await asyncio.sleep(0.04)
            await service.send_keyboard(keyboard, ())
            await asyncio.sleep(0.02)


def edge_of(path):
    """The screen edge that a swipe comes in from, or None. iOS wants to be told about these: without it, a
    swipe up from the bottom does not go to the home screen, and one from the top opens nothing."""
    (x, y, _), (x2, y2, _) = path[0], path[-1]
    across, down = x2 - x, y2 - y
    if abs(down) >= abs(across):
        return "BOTTOM" if y >= 95 and down < 0 else "TOP" if y <= 5 and down > 0 else None
    return "LEFT" if x <= 5 and across > 0 else "RIGHT" if x >= 95 and across < 0 else None


def input_service(services):
    if major(services.product_version) < FIRST_WITH_INPUT:
        raise RuntimeError("iphonectl can tap on iOS 15, 16, and 27 or later, but not on the versions between")
    from pymobiledevice3.remote.core_device.hid_service import IndigoHIDService

    return IndigoHIDService(services)


async def do_new(services, action, service=None):
    """For iOS 27 and later, through the tunnel. Uses the input service that is already open, if there is one."""
    if action["kind"] == "type":
        input_service(services)  # only to check the version
        await type_new(services, action["text"])
        return
    if service is None:
        async with input_service(services) as service:
            await do_new(services, action, service)
        return
    from pymobiledevice3.remote.core_device import hid_service as hid

    if action["kind"] == "recent" and services.product_type not in WITH_HOME_BUTTON:
        action = HOLD_UP
    if action["kind"] in ("home", "recent"):
        for _ in range(1 if action["kind"] == "home" else 2):
            await service.send_button(*HOME, hid.HID_BUTTON_STATE_DOWN)
            await asyncio.sleep(0.05)
            await service.send_button(*HOME, hid.HID_BUTTON_STATE_UP)
            await asyncio.sleep(0.1)
        return

    path = path_of(action)
    edge = getattr(hid, f"DIGITIZER_EDGE_{edge_of(path) or 'NONE'}")
    x, y = path[0][:2]
    await service.send_digitizer(x / 100, y / 100, hid.DIGITIZER_EVENT_START, edge=edge)
    try:
        # Follow the clock and not a number of steps: timers are coarse on Windows, and slow steps would add up.
        start, end = time.perf_counter(), path[-1][2]
        while (now := (time.perf_counter() - start) * 1000) < end:
            await asyncio.sleep(min(0.012, (end - now) / 1000))
            here = at(path, min(end, (time.perf_counter() - start) * 1000))
            if here != (x, y):
                x, y = here
                await service.send_digitizer(x / 100, y / 100, hid.DIGITIZER_EVENT_POSITION, edge=edge)
    finally:  # never leave a finger on the screen
        await service.send_digitizer(x / 100, y / 100, hid.DIGITIZER_EVENT_END, edge=edge)


async def install(ip, udid, name):
    import signing

    async with device.session(ip, udid) as lockdown:
        version = lockdown.product_version
    if major(version) >= FIRST_WITH_INPUT:
        print(f"{name} does not need WebDriverAgent: iOS {version} can already be tapped.")
        return
    if device.needs_tunnel(version):
        raise RuntimeError("iphonectl can tap on iOS 15, 16, and 27 or later, but not on the versions between")
    key, certificates, profile = signing.load()
    if udid.upper() not in [d.upper() for d in profile["ProvisionedDevices"]]:
        raise signing.SigningError(
            f"{name} is not in your provisioning profile. Register its UDID with Apple ({udid}), add it to the profile, "
            "download the profile again, and run: iphonectl signing <file.mobileprovision>")
    print("Signing WebDriverAgent...", flush=True)
    app, bundle, oldest = signing.sign_ipa(signing.APP.read_bytes(), key, certificates, signing.PROFILE.read_bytes())
    if major(version) < major(oldest):
        raise RuntimeError(f"{name} has iOS {version}, and WebDriverAgent needs iOS {oldest} or later")
    print(f"Installing it on {name}...", flush=True)
    async with device.session(ip, udid) as lockdown:
        async with InstallationProxyService(lockdown=lockdown) as proxy:
            await proxy.install_from_bytes(app)
    print(f"installed {bundle} on {name}. No other app was changed.")
    print("On the phone, once: Settings > Developer > turn on Enable UI Automation. Then try: "
          f"iphonectl tap {name} 50 50")


async def main(words):
    command, ip, udid, *rest = words
    if command == "install":
        await install(ip, udid, rest[0])
        return
    if command == "type":
        action = {"kind": "type", "text": os.environ.get("IPHONECTL_TEXT", "")}
    else:
        try:
            action = {"kind": command, **dict(zip(("x", "y", "x2", "y2"), (float(n.rstrip("%")) for n in rest)))}
        except ValueError:
            raise ValueError("positions are numbers from 0 to 100: percentages of the screen") from None
    check(action)
    async with device.session(ip, udid) as lockdown:
        new = device.needs_tunnel(lockdown.product_version)
        if new:
            async with device.developer(lockdown) as services:
                await do_new(services, action)
    if not new:
        wda = Wda(ip, udid)
        if not await wda.find():
            print("Starting WebDriverAgent. This takes a while, and is not needed while the dashboard has it running.", flush=True)
        try:
            await wda.do(action)
        finally:
            await wda.stop()
    print({"tap": "tapped", "swipe": "swiped", "type": "typed", "home": "pressed Home", "recent": "opened the list of open apps"}[command])


if __name__ == "__main__":
    logging.basicConfig(level=logging.ERROR)
    logging.getLogger("pymobiledevice3.services.dvt.testmanaged.dtx_services").setLevel(logging.CRITICAL)  # see Refusal
    if sys.platform == "win32":  # the same event loop that pymobiledevice3 itself uses on Windows
        warnings.simplefilter("ignore", category=DeprecationWarning)
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    device.Shared.keep = True  # one connection from start to end, see there
    try:
        asyncio.run(device.contained(main(sys.argv[1:])))
    except KeyboardInterrupt:
        sys.exit(1)
    except Exception as e:
        print(f"error: {str(e) or type(e).__name__}", file=sys.stderr)
        if isinstance(e, (InvalidServiceError, StartServiceError)):
            print("The developer image may not be mounted. Unlock the phone and run: iphonectl mount <name>", file=sys.stderr)
        sys.exit(1)
