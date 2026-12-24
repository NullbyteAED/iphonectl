"""Reports the running apps, the app on screen, and the battery. Used by iphonectl and its dashboard.

The on-screen app comes from a kernel snapshot ("stackshot"), in which iOS marks the task that has
the foreground role. It works without that mark in the plain process list, which older iOS lacks.
"""

import argparse
import asyncio
import logging
import sys
import warnings
from datetime import datetime
from pathlib import Path

import device
import network
from pymobiledevice3.exceptions import DvtException, ExtractingStackshotError, InvalidServiceError, StartServiceError
from pymobiledevice3.services.dvt.instruments.core_profile_session_tap import CoreProfileSessionTap
from pymobiledevice3.services.dvt.instruments.device_info import DeviceInfo
from pymobiledevice3.services.dvt.instruments.notifications import Notifications
from pymobiledevice3.services.dvt.instruments.process_control import ProcessControl
from pymobiledevice3.services.installation_proxy import InstallationProxyService

TASK_IS_FOREGROUND = 0x400  # kTaskIsForeground in Apple's osfmk/kern/kcdata.h
NOT_RUNNING = 2


def clean(path):
    path = str(path or "")
    return path[len("/private"):] if path.startswith("/private/") else path


async def foreground_tasks(dvt):
    """{pid: process name} of every task with the foreground role."""
    for attempt in range(5):
        try:
            async with CoreProfileSessionTap(dvt, {}) as tap:
                shot = await tap.get_stackshot(timeout=30)
            break
        except DvtException as e:
            if "could not lock kperf" not in str(e) or attempt == 4:
                raise
            await asyncio.sleep(0.5)  # another snapshot is still finishing
    tasks = [t["task_snapshot"] for t in shot["task_snapshots"].values() if "task_snapshot" in t]
    return {int(t["ts_pid"]): t["ts_p_comm"] for t in tasks if int(t["ts_ss_flags"]) & TASK_IS_FOREGROUND}


async def installed_apps(lockdown):
    """{bundle ID: info} of every installed app."""
    async with InstallationProxyService(lockdown=lockdown) as proxy:
        return await proxy.get_apps()


async def running_apps(services, dvt, apps_info=None):
    """Running apps without widgets and other extensions, as {pid: bundle ID or name}, and which of them
    the process list marks as on screen. Older iOS versions never mark any."""
    if apps_info is None:
        apps_info = await installed_apps(services)
    installed = {clean(info.get("Path")): bundle for bundle, info in apps_info.items()}
    async with DeviceInfo(dvt) as device_info:
        processes = await device_info.proclist()
    apps, marked = {}, {}
    for p in processes:
        path = clean(p.get("realAppName"))
        if not p.get("isApplication") or ".appex/" in path:
            continue
        folder = path.split(".app/")[0] + ".app"
        apps[int(p["pid"])] = p.get("bundleIdentifier") or installed.get(folder) or p["name"]
        if p.get("foregroundRunning"):
            marked[int(p["pid"])] = p["name"]
    return apps, marked


# Parts of iOS that count as on screen next to, or instead of, the app that the person sees.
NEVER_THE_APP = {"com.apple.InputUI", "InputUI", "com.apple.springboard", "SpringBoard"}


def pick_front(pids, apps, apps_info):
    """The real apps among those on screen. System screens such as an update prompt count only without one."""

    def hidden(label):
        info = apps_info.get(label, {})
        return info.get("ApplicationType") == "Hidden" or "hidden" in (info.get("SBAppTags") or ())

    shown = [pid for pid in pids if pid in apps and apps[pid] not in NEVER_THE_APP]
    return [pid for pid in shown if not hidden(apps[pid])] or shown


async def front_apps(dvt, apps, marked, apps_info, debug=False):
    """Process IDs of what is on screen. The process list of newer iOS versions can mark just the keyboard,
    so a kernel snapshot decides whenever that list names no real app."""
    front = pick_front(marked, apps, apps_info)
    if debug:
        print(f"marked in the process list: {marked}", file=sys.stderr)
    if not front or debug:
        tasks = await foreground_tasks(dvt)
        if debug:
            print(f"foreground tasks in the kernel: {tasks}", file=sys.stderr)
        front = front or pick_front(tasks, apps, apps_info)
    return front


async def open_app(lockdown, bundle, again=True):
    async with device.developer(lockdown) as services, device.instruments(services, again) as dvt, ProcessControl(dvt) as control:
        await control.launch(bundle, kill_existing=False)


async def close_app(lockdown, bundle, apps_info=None, again=True):
    """Returns the process IDs that were stopped, which is an empty list if the app was not running."""
    async with device.developer(lockdown) as services, device.instruments(services, again) as dvt:
        apps, _ = await running_apps(services, dvt, apps_info)
        pids = [pid for pid, label in apps.items() if label == bundle]
        async with ProcessControl(dvt) as control:
            for pid in pids:
                await control.kill(pid)
    return pids


async def show(args, lockdown):
    async with device.developer(lockdown) as services, device.instruments(services) as dvt:
        apps_info = await installed_apps(services)
        apps, marked = await running_apps(services, dvt, apps_info)
        try:
            front = await front_apps(dvt, apps, marked, apps_info, args.debug)
        except (DvtException, ExtractingStackshotError, asyncio.TimeoutError, KeyError) as e:
            front = None
            print(f"could not read the on-screen app: {str(e) or type(e).__name__}", file=sys.stderr)

    if args.command == "front":
        if front is None:
            return 1
        on_screen = [f"{apps[pid]}\tpid {pid}" for pid in front]
        print("\n".join(on_screen) or "no app (home screen, or the phone is locked)")
        return 0

    rows = [(pid, label) for pid, label in apps.items() if args.bundle in (None, label)]
    if not rows:
        print(f"{args.bundle}\tnot running" if args.bundle else "no apps are running")
        return NOT_RUNNING if args.bundle else 0
    for pid, label in sorted(rows, key=lambda r: (r[0] not in (front or {}), r[1].lower())):
        state = "running" if front is None else "ON SCREEN" if pid in front else "background"
        print(f"{label}\t{state}\tpid {pid}")
    return 0


def app_states(message):
    """Find the app state records in a notification, however deeply they are nested."""
    if isinstance(message, dict):
        if "state_description" in message:
            yield message
        else:
            for value in message.values():
                yield from app_states(value)
    elif isinstance(message, (list, tuple)):
        for value in message:
            yield from app_states(value)


async def watch(args, lockdown):
    print("Watching for app changes. Press Ctrl+C to stop.", flush=True)
    async with device.developer(lockdown) as services, device.instruments(services) as dvt, Notifications(dvt) as notifications:
        async for message in notifications:
            if args.debug:
                print(message, file=sys.stderr, flush=True)
            for state in app_states(message):
                app = state.get("displayID") or state.get("execName") or state.get("appName")
                print(f"{datetime.now():%H:%M:%S}\t{app}\t{state['state_description']}", flush=True)
    return 0


def battery_state(b):
    if b.get("BatteryIsCharging"):
        return "charging"
    if b.get("FullyCharged"):
        return "full, plugged in" if b.get("ExternalConnected", True) else "full, on battery"
    return "plugged in, not charging" if b.get("ExternalConnected") else "on battery"


async def battery_line(name, host, udid):
    """Returns (reached, line). Needs only the pairing, not the developer image."""

    async def read():
        async with device.session(host, udid) as lockdown:
            return await lockdown.get_value("com.apple.mobile.battery")

    try:
        b = await asyncio.wait_for(read(), timeout=20)
        if not b or "BatteryCurrentCapacity" not in b:
            return False, f"{name}\t-\tunavailable: the phone sent no battery data"
        level = b["BatteryCurrentCapacity"]
    except Exception as e:
        return False, f"{name}\t-\tunavailable: {str(e) or type(e).__name__}"
    return True, f"{name}\t{level}%\t{battery_state(b)}"


async def battery(words):
    """words: name, IP and UDID of each phone, one after the other."""
    phones = zip(words[0::3], words[1::3], words[2::3])
    results = await asyncio.gather(*(battery_line(*phone) for phone in phones))
    print("\n".join(line for _, line in results))
    return 0 if all(reached for reached, _ in results) else 1


# do_open, do_close, do_shot and do_check are for iOS 17 and later. For older phones, iphonectl-main.ps1 runs pymobiledevice3.


async def do_open(args, lockdown):
    await open_app(lockdown, args.bundle)
    print(f"opened {args.bundle}")
    return 0


async def do_close(args, lockdown):
    pids = await close_app(lockdown, args.bundle)
    print(f"closed {args.bundle} (pid {', '.join(map(str, pids))})" if pids else f"{args.bundle} is not running")
    return 0


async def do_shot(args, lockdown):
    async with device.developer(lockdown) as services, device.instruments(services) as dvt:
        Path(args.bundle).write_bytes(await device.take_screenshot(services, dvt))
    print(f"saved {args.bundle}")
    return 0


async def do_mount(args, lockdown):
    print("developer image mounted" if await device.mount_with_bar(lockdown) else "the developer image was already mounted")
    return 0


async def do_network(args, lockdown):
    print(f"IP address:    {args.host}")
    print(f"Wi-Fi MAC:     {lockdown.wifi_mac_address or 'unknown'} (iOS can use a private one per network instead)", flush=True)
    async with device.developer(lockdown) as services, device.instruments(services) as dvt:
        info = await network.read(lockdown, dvt, args.host)
    print(f"Connected by:  {info['kind']} ({info['interface']})" if info["kind"] else "Connected by:  unknown")
    if info["kind"] == "Wi-Fi":
        print(f"Wi-Fi network: {info['ssid'] or 'iOS does not reveal the name'}")
    if args.debug:
        entry = await network.wifi_entry(lockdown) or {}
        print(f"Wi-Fi driver fields: {sorted(entry)}", file=sys.stderr)
        print({k: v for k, v in entry.items() if "SSID" in k.upper()}, file=sys.stderr)
    return 0


async def do_check(args, lockdown):
    print("pairing:    ok", flush=True)
    async with device.developer(lockdown) as services:
        print("tunnel:     ok", flush=True)
        async with device.instruments(services) as dvt, DeviceInfo(dvt) as info:
            await info.proclist()
    print("app control: ok")
    return 0


async def main(args):
    if args.command == "mount":
        print(f"Connecting to {args.host}...", file=sys.stderr, flush=True)
    async with device.session(args.host, args.udid) as lockdown:
        work = {"watch": watch, "open": do_open, "close": do_close, "shot": do_shot, "mount": do_mount, "check": do_check,
                "network": do_network}
        return await work.get(args.command, show)(args, lockdown)


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    if sys.platform == "win32":  # the same event loop that pymobiledevice3 itself uses on Windows
        warnings.simplefilter("ignore", category=DeprecationWarning)
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    if sys.argv[1:2] == ["battery"]:
        job = battery(sys.argv[2:])
    else:
        parser = argparse.ArgumentParser()
        parser.add_argument("command", choices=["status", "front", "watch", "open", "close", "shot", "mount", "check", "network"])
        parser.add_argument("host")
        parser.add_argument("udid")
        parser.add_argument("bundle", nargs="?")
        parser.add_argument("--debug", action="store_true")
        options = parser.parse_args()
        if options.debug and options.command == "mount":
            logging.getLogger().setLevel(logging.DEBUG)
            logging.getLogger("asyncio").setLevel(logging.INFO)
        job = main(options)
    try:
        sys.exit(asyncio.run(device.contained(job)))
    except KeyboardInterrupt:
        sys.exit(0)
    except Exception as e:
        print(f"error: {str(e) or type(e).__name__}", file=sys.stderr)
        if isinstance(e, device.DROPPED):
            print("The phone hung up. Only one program per PC can use a phone at a time, so stop the dashboard and any other "
                  "iphonectl command, wait 15 seconds, and try again. If it still happens, restart the phone, unlock it, "
                  "and run: iphonectl mount <name>", file=sys.stderr)
        if isinstance(e, (InvalidServiceError, StartServiceError)):
            print("The developer image may not be mounted. Unlock the phone and run: iphonectl mount <name>", file=sys.stderr)
        sys.exit(1)
