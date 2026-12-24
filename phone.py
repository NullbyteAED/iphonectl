"""One phone as the dashboard sees it: its latest readings, and the actions on it.

Phone talks to the phone from this process. HelperPhone does the same through a helper process, for iOS
versions that need a tunnel, because a process can hold only one tunnel.
"""

import asyncio
import base64
import json
import os
import subprocess
import sys
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

import appstate
import device
import network
import touch
from live import Live
from device import explain
from pymobiledevice3.exceptions import InvalidServiceError, StartServiceError
from pymobiledevice3.services.diagnostics import DiagnosticsService

CHECK_EVERY = 60  # seconds
APP_CONTROL_EVERY = 300  # iOS 16 and earlier: seconds between looks at the running apps, unless somebody asks
APP_CONTROL_AT_MOST = 1800  # the same while it fails
SILENT_CHECKS = 5  # after which WebDriverAgent counts as gone
READY_AFTER = 60  # seconds before WebDriverAgent is started after mounting, and between the first tries
APPS_EVERY = 600  # the list of installed apps changes rarely and is slow to read


class Phone:
    slots = asyncio.Semaphore(6)  # how many phones are contacted at the same time
    limit = 200  # seconds for one check
    keep_ready = False  # keep WebDriverAgent running all the time, set by the dashboard

    def __init__(self, row):
        self.lock = asyncio.Lock()  # one conversation with the phone at a time
        self.udid = row["Udid"]
        self.update(row)
        self.info = {}  # installed apps, as the phone describes them
        self.info_at = 0.0
        self.screen = None
        self.screen_at = self.checked_at = self.reached_at = None
        self.next_check = 0.0
        self.battery = self.health = self.front = self.network = None
        self.network_key = None  # when and for which address the network was read
        self.running = []
        self.problems = {}  # what could not be read, and why
        self.needs_mount = False
        self.mount_due = 0.0  # when the dashboard may next try to mount the image by itself
        self.mount_failures = 0
        self.mounting = None  # how far that is, while it happens
        self.apps_due = self.ready_due = 0.0
        self.app_problem = self.ready_problem = None
        self.failures = self.ready_failures = 0
        self.front_at = None
        self.checking = False
        self.wda = None  # WebDriverAgent, once something was tapped on an older phone
        self.wda_ran = False  # at the last check
        self.wda_silent = 0  # checks in a row that it did not answer
        self.notes = []  # what happened to it, for the log
        self.live = None  # the open connection while somebody controls the phone

    def stop(self):
        """Lets go of what is left running between checks."""
        if self.live:
            self.live.task.cancel()
            self.live = None
        if self.wda and self.wda.task:
            self.wda.task.cancel()
            self.wda.file.unlink(missing_ok=True)
        self.wda = None
        self.closing = asyncio.ensure_future(device.release(self.udid))

    def update(self, row):
        if getattr(self, "ip", row["Ip"]) != row["Ip"]:
            self.closing = asyncio.ensure_future(device.release(self.udid))
        self.name, self.ip, self.ios = row["Name"], row["Ip"], row["Ios"]

    @asynccontextmanager
    async def connect(self):
        async with device.session(self.ip, self.udid) as lockdown:
            yield lockdown

    def title(self, bundle):
        info = self.info.get(bundle, {})
        return str(info.get("CFBundleDisplayName") or info.get("CFBundleName") or bundle)

    def app(self, bundle):
        return {"bundle": bundle, "title": self.title(bundle)}

    async def check(self):
        if self.live and self.live.active:  # it has the phone, and brings newer pictures than a check would
            self.next_check = time.monotonic() + CHECK_EVERY / 6
            return
        async with self.lock, self.slots:
            if self.wda is None and not device.needs_tunnel(self.ios):
                await self.webdriveragent().adopt()
            if self.wda and self.wda.running and not self.keep_ready and time.monotonic() - self.wda.used > touch.IDLE:
                await self.wda.stop()
                self.wda_ran = False
            self.checking = True
            self.problems = {}
            try:
                await device.contained(self._check(), self.limit)
            except Exception as e:
                self.problems["connection"] = explain(e)
            finally:
                self.checking = False
                self.checked_at = time.time()
                self.next_check = time.monotonic() + CHECK_EVERY

    async def _check(self):
        async with self.connect() as lockdown:
            self.reached_at = time.time()
            await self._part("battery", self._read_battery(lockdown))
            await self._part("battery health", self._read_health(lockdown))
            if not self.info or time.monotonic() - self.info_at > APPS_EVERY:
                await self._part("app list", self._read_installed(lockdown))
            self.needs_mount = False
            await self._part("screen and apps", self._read_developer(lockdown))

    async def _read_developer(self, lockdown):
        if not device.needs_tunnel(self.ios):
            await device.check_developer_mode(lockdown)
            await self._read_older(lockdown)
            return
        self.front, self.running = None, []
        async with device.developer(lockdown) as services:
            try:
                async with device.instruments(services) as dvt:
                    await self._part("screenshot", self._read_screen(services, dvt))
                    await self._part("app on screen", self._read_apps(services, dvt))
                    await self._read_network(lockdown, dvt)
            except (InvalidServiceError, StartServiceError):
                self.needs_mount = True

    async def _read_older(self, lockdown):
        """iOS 16 and earlier. Their service for app control was seen to get stuck after hours of a new session every
        minute, and only a restart of the phone helps then. So screenshots come from another service, and app
        control is used rarely, and even less while it fails."""
        if not await device.image_is_mounted(lockdown):
            self.needs_mount = True
            self.front, self.running, self.apps_due = None, [], 0.0
            # The services in the image need a moment after it is mounted. Starting WebDriverAgent at once failed.
            self.ready_due, self.ready_failures = time.monotonic() + READY_AFTER, 0
            return
        await self._part("screenshot", self._read_screen(lockdown, None))
        if self.wda_ran and not (self.wda and self.wda.running):
            self.notes.append(f"WebDriverAgent ended ({self.wda.ending() if self.wda else 'it was stopped'})")
            self.wda_ran = False
        if self.keep_ready and not self.webdriveragent().running and time.monotonic() >= self.ready_due:
            try:
                await device.contained(self.wda.start(), 110)
                self.notes.append("started WebDriverAgent")
                self.wda_silent = 0
            except Exception as e:
                self.ready_failures += 1
                wait = min(READY_AFTER * 2 ** (self.ready_failures - 1), APP_CONTROL_AT_MOST)
                self.ready_due = time.monotonic() + wait
                why = explain(e).removeprefix("WebDriverAgent did not start: ")
                self.notes.append(f"could not start WebDriverAgent: {why}. Next try in {wait // 60} min")
                self.ready_problem = f"could not be started, so taps may not work: {why}. Next try in {wait // 60} min"
        if self.wda and self.wda.running:  # also when a tap has started it since
            self.ready_failures, self.ready_problem = 0, None
        elif self.ready_failures > 1:  # a single failure is common right after a restart, and the next try follows soon
            self.problems["WebDriverAgent"] = self.ready_problem
        if time.monotonic() >= self.apps_due:
            await self._use_app_control(lockdown)
        self.wda_ran = bool(self.wda and self.wda.running)
        if self.wda_ran:  # it knows the app on screen at any time
            try:
                await device.contained(self._ask_webdriveragent(), 20)
                self.wda_silent = 0
                return  # and can stand in for app control, so a problem with that does not matter now
            except touch.NotRunning as e:
                self.wda_silent += 1
                why = explain(e)
            except RuntimeError:  # it answers, only not about this app, so it is fine
                self.wda_silent, why = 0, None
            except Exception as e:
                self.wda_silent += 1
                why = explain(e)
            # Each start can make iOS ask for the passcode, with nobody there to type it. So one bad moment of the network
            # or of an app is no reason to start it again.
            if self.wda_silent >= SILENT_CHECKS:
                await self.wda.stop()
                self.wda_silent, self.wda_ran = 0, False
                self.notes.append(f"stopped WebDriverAgent, which did not answer {SILENT_CHECKS} times in a row ({why})")
        if self.app_problem:
            self.problems["app on screen"] = self.app_problem

    async def _use_app_control(self, lockdown):
        self.front, self.running = None, []
        try:
            async with device.instruments(lockdown, not (self.wda and self.wda.running)) as dvt:
                await device.contained(self._read_apps(lockdown, dvt))
                await self._read_network(lockdown, dvt)
            self.app_problem, self.failures = None, 0
        except Exception as e:
            self.failures += 1
            device.renew(self.udid)  # in case it is this connection that went bad
            self.app_problem = (
                f"{explain(e)}. Its service for app control is not responding, so opening, closing and tapping can fail too. "
                "It is tried again less and less often. If that does not help, only a restart of the phone does")
        wait = min(APP_CONTROL_EVERY * 2 ** self.failures, APP_CONTROL_AT_MOST)
        self.apps_due = time.monotonic() + wait

    def look_at_apps(self):
        """The next check reads the apps, however recently that was done."""
        self.apps_due = 0.0

    async def _ask_webdriveragent(self):
        bundle = await self.wda.active_app()
        self.front = [bundle] if bundle and bundle not in appstate.NEVER_THE_APP else []
        self.running = [*self.front, *(b for b in self.running if b not in self.front)]
        self.front_at = time.time()

    async def _part(self, what, work):
        """One failing reading must not hide the others."""
        try:
            await device.contained(work)
        except Exception as e:
            self.problems[what] = explain(e)

    async def _read_battery(self, lockdown):
        self.battery = None
        b = await lockdown.get_value("com.apple.mobile.battery") or {}
        if "BatteryCurrentCapacity" not in b:
            raise ValueError("the phone sent no battery data")
        self.battery = {"level": int(b["BatteryCurrentCapacity"]), "state": appstate.battery_state(b)}

    async def _read_health(self, lockdown):
        self.health = None
        async with DiagnosticsService(lockdown) as service:
            raw = await service.get_battery() or {}
        fields = {**(raw.get("BatteryData") or {}), **raw}  # iOS versions differ in where they put these
        design = fields.get("DesignCapacity")
        # MaxCapacity is a percentage on newer iOS versions, so use only fields that are in mAh.
        names = ("NominalChargeCapacity", "AppleRawMaxCapacity", "FullChargeCapacity")
        full = next((fields[n] for n in names if fields.get(n)), None)
        self.health = {
            "percent": min(100, round(100 * full / design)) if full and design else None,
            "cycles": raw.get("CycleCount"),
            "celsius": round(raw["Temperature"] / 100, 1) if raw.get("Temperature") else None,
        }

    async def _read_installed(self, lockdown):
        apps = await appstate.installed_apps(lockdown)
        keep = ("Path", "CFBundleDisplayName", "CFBundleName", "ApplicationType", "SBAppTags")
        self.info = {bundle: {k: info.get(k) for k in keep} for bundle, info in apps.items()}
        self.info_at = time.monotonic()

    async def _read_screen(self, services, dvt):
        self.screen = await device.take_screenshot(services, dvt)
        self.screen_at = time.time()

    async def _read_network(self, lockdown, dvt):
        if self.network_key and self.network_key[0] == self.ip and time.monotonic() - self.network_key[1] < APPS_EVERY:
            return
        self.network = None
        try:
            self.network = await device.contained(network.read(lockdown, dvt, self.ip), 40)
        except Exception:
            pass  # nice to know, but not a problem worth a red message
        if self.network and self.network["kind"]:
            self.network_key = (self.ip, time.monotonic())

    async def _read_apps(self, services, dvt):
        apps, marked = await appstate.running_apps(services, dvt, self.info or None)
        self.running = sorted(set(apps.values()), key=lambda a: self.title(a).lower())
        front = await appstate.front_apps(dvt, apps, marked, self.info)
        self.front = [apps[pid] for pid in front]
        self.front_at = time.time()

    async def open(self, bundle):
        await self.end_live()
        async with self.lock, self.connect() as lockdown:
            if bundle not in self.info:  # not read yet, or installed since then
                await self._read_installed(lockdown)
            if bundle not in self.info:
                raise ValueError(f"{bundle} is not installed on this phone")
            await self._app_control("activate", bundle, lambda again: appstate.open_app(lockdown, bundle, again))

    async def close(self, bundle):
        await self.end_live()
        async with self.lock, self.connect() as lockdown:
            stopped = await self._app_control(
                "terminate", bundle, lambda again: appstate.close_app(lockdown, bundle, self.info or None, again))
            if not stopped:
                raise ValueError(f"{self.title(bundle)} is not running")

    async def _app_control(self, what, bundle, work):
        """Opening and closing never need WebDriverAgent. If it happens to run, it is the way out when the phone's own
        service does not answer, and then there is no point in waiting for a second try of that."""
        spare = bool(self.wda and self.wda.running)
        try:
            return await work(not spare)
        except (*device.DROPPED, asyncio.TimeoutError):
            if not spare:
                raise
            try:
                await device.contained(self.wda.app(what, bundle), 60)
                return True
            except Exception:
                pass
            raise

    def webdriveragent(self):
        if self.wda is None or self.wda.ip != self.ip:
            self.wda = touch.Wda(self.ip, self.udid)
        return self.wda

    def _go_live(self):
        if self.live is None or not self.live.active:
            self.live = Live(self)
        return self.live

    async def end_live(self):
        """Frees the phone for something that needs it alone. A browser that still wants pictures starts it again."""
        if self.live is not None:
            live, self.live = self.live, None
            await live.stop()

    async def picture(self, after):
        """Returns (picture, time) as soon as there is one newer than that, or (None, None) if it takes long."""
        return (self.screen, self.screen_at) if await self._go_live().newer_than(after) else (None, None)

    async def touch(self, action):
        await self._go_live().do(action)

    async def mount(self):
        await self.end_live()
        async with self.lock, self.connect() as lockdown:
            try:
                await device.mount(lockdown, self._mounting)
            finally:
                self.mounting = None

    def _mounting(self, what, done, total):
        self.mounting = f"{what}: {100 * done // total}%" if total else what

    def state(self):
        user = [b for b, i in self.info.items() if i.get("ApplicationType") == "User"]
        system = [b for b in self.info if b not in user]
        order = lambda bundles: sorted((self.app(b) for b in bundles), key=lambda a: a["title"].lower())
        return {
            "id": self.udid, "name": self.name, "ip": self.ip, "ios": self.ios,
            "checking": self.checking, "checkedAt": self.checked_at, "reachedAt": self.reached_at,
            "screenAt": self.screen_at, "battery": self.battery, "health": self.health,
            "frontAt": self.front_at,
            "front": None if self.front is None else [self.app(b) for b in self.front],
            "running": [self.app(b) for b in self.running],
            "installed": {"user": order(user), "system": order(system)},
            "network": self.network, "needsMount": self.needs_mount, "mounting": self.mounting, "problems": self.problems,
        }


class HelperPhone(Phone):
    """The helper runs helper.py. It ends by itself when its input closes, which happens as soon as this
    process ends for any reason, so no helper outlives the dashboard."""

    limit = 170  # more than the helper allows itself, so that it can report the problem
    # What a check in the helper sends back. The screenshot travels separately.
    READINGS = ("battery", "health", "front", "running", "info", "needs_mount", "front_at", "reached_at", "screen_at", "network")

    def __init__(self, row):
        super().__init__(row)
        self.process = None
        self.answers = {}
        self.last_id = 0

    def _start(self):
        self.process = subprocess.Popen(
            [sys.executable, "-B", str(Path(__file__).resolve().parent / "helper.py"), self.udid],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, env={**os.environ, "PYTHONUTF8": "1"},
        )
        loop = asyncio.get_running_loop()
        threading.Thread(target=self._listen, args=(self.process, loop), daemon=True).start()

    def _listen(self, process, loop):
        """Runs in a thread, because asyncio cannot watch processes with the event loop used on Windows."""
        try:
            for line in process.stdout:
                loop.call_soon_threadsafe(self._answer, json.loads(line))
            loop.call_soon_threadsafe(self._ended, process)
        except (RuntimeError, ValueError):
            pass  # the dashboard is closing

    def _answer(self, message):
        waiting = self.answers.pop(message["id"], None)
        if waiting and not waiting.done():
            waiting.set_result(message)

    def _ended(self, process):
        if process is self.process:
            self.process = None
            for waiting in self.answers.values():
                if not waiting.done():
                    waiting.set_exception(RuntimeError("the helper process stopped. It restarts at the next check"))
            self.answers.clear()

    async def _ask(self, what, bundle=None, action=None):
        if self.process is None or self.process.poll() is not None:
            self._start()
        self.last_id += 1
        waiting = self.answers[self.last_id] = asyncio.get_running_loop().create_future()
        row = {"Name": self.name, "Ip": self.ip, "Ios": self.ios, "Udid": self.udid}
        request = {"id": self.last_id, "do": what, "bundle": bundle, "action": action, "row": row}
        try:
            self.process.stdin.write(json.dumps(request).encode() + b"\n")
            self.process.stdin.flush()
            answer = await waiting
        except OSError as e:
            self.stop()
            raise RuntimeError("the helper process stopped. It restarts at the next check") from e
        except asyncio.CancelledError:
            self.stop()  # it did not answer in time, so start a fresh one next time
            raise
        if answer["error"]:
            raise RuntimeError(answer["error"])
        return answer

    async def _check(self):
        answer = await self._ask("check")
        for name in self.READINGS:
            setattr(self, name, answer["readings"][name])
        self.problems = answer["readings"]["problems"]
        if answer["screen"]:
            self.screen = base64.b64decode(answer["screen"])
        if self.needs_mount:
            # Seen on iOS 27: a helper that started before the image was mounted kept reporting it as missing,
            # while new processes saw it. So the next check gets a new helper.
            self.stop()

    async def open(self, bundle):
        async with self.lock:
            await self._ask("open", bundle)

    async def close(self, bundle):
        async with self.lock:
            await self._ask("close", bundle)

    async def touch(self, action):
        await self._ask("touch", action=action)

    async def picture(self, after):
        answer = await self._ask("picture", action=after)
        if answer["screen"] is None:
            return None, None
        self.screen, self.screen_at = base64.b64decode(answer["screen"]), answer["screen_at"]
        return self.screen, self.screen_at

    async def mount(self):
        async with self.lock:
            self.mounting = "Mounting the developer image"
            try:
                await self._ask("mount")
            finally:
                self.mounting = None
            self.stop()  # for the same reason as in _check

    def stop(self):
        process, self.process = self.process, None
        if process is not None:
            process.kill()
            try:
                process.stdin.close()
            except OSError:
                pass


def make_phone(row):
    return (HelperPhone if device.needs_tunnel(row["Ios"]) else Phone)(row)
