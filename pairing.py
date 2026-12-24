"""Pairs the iPhone on USB with this PC, or reuses the pairing that is already there. Called by iphonectl-main.ps1.

Prints the iOS version on success, and whether Developer Mode is on. With "mount" after the UDID, it mounts
the developer image over USB instead. With just "usb", it prints the UDID of the one phone on USB. Pairing touches nothing on the phone except its list of trusted computers.
"""

import asyncio
import logging
import os
import plistlib
import sys
import threading
import warnings

import device
from pymobiledevice3 import usbmux
from pymobiledevice3.common import get_home_folder
from pymobiledevice3.exceptions import (
    MuxException,
    NotPairedError,
    PairingDialogResponsePendingError,
    PasswordRequiredError,
    UserDeniedPairingError,
)
from pymobiledevice3.lockdown import LockdownClient, create_using_usbmux
from pymobiledevice3.services.amfi import AmfiService


def say(text):
    print(text, file=sys.stderr, flush=True)


def own_file(udid):
    return get_home_folder() / f"{udid}.plist"


async def connect(udid, record=None):
    return await create_using_usbmux(serial=udid, connection_type="USB", autopair=False, pair_record=record)


async def known_records(udid):
    """The pairing that iphonectl keeps comes first, then the one of Apple's service, which can be out of date."""
    if own_file(udid).exists():
        yield plistlib.loads(own_file(udid).read_bytes())
    async with await usbmux.create_mux() as mux:
        try:
            yield await mux.get_pair_record(udid)
        except (MuxException, NotPairedError):
            pass


async def find_working_record(udid):
    async for record in known_records(udid):
        async with await connect(udid, record) as phone:
            if phone.paired:
                return record
    return None


async def pair(udid):
    async with await connect(udid) as phone:
        # Keep the new pairing in our own folder only. Apple's service on Windows can refuse to store it
        # (error 183) after the phone has already accepted it, and iphonectl does not need its copy.
        phone.save_pair_record = lambda: LockdownClient.save_pair_record(phone)
        await phone.pair(timeout=120)
        return phone.pair_record


async def mount(udid):
    async with await connect(udid, plistlib.loads(own_file(udid).read_bytes())) as phone:
        if not phone.paired:
            raise RuntimeError("the phone did not accept the pairing. Run iphonectl add again")
        await device.mount_with_bar(phone)


async def main(udid):
    async with await connect(udid) as phone:
        version = phone.product_version
    if tuple(int(n) for n in version.split(".")[:2]) in ((17, 0), (17, 1), (17, 2), (17, 3)) or version == "17":
        raise RuntimeError(f"this phone has iOS {version}. Update it to iOS 17.4 or later, or keep it on iOS 16 or below")

    record = await find_working_record(udid)
    if record is not None:
        say("This phone already trusts this PC, so the existing pairing is used.")
    else:
        say("Unlock the phone, tap Trust, and enter its passcode...")
        record = await pair(udid)

    async with await connect(udid, record) as phone:  # a fresh session, which proves that the pairing works
        if not phone.paired:
            raise RuntimeError("the phone did not accept the pairing. Replug it, keep it unlocked, and try again")
        own_file(udid).write_bytes(plistlib.dumps(record))
        await phone.set_enable_wifi_connections(True)
        ready = not phone.has_developer_mode or await phone.get_developer_mode_status()
        if not ready:
            try:  # makes the switch appear in Settings, and changes nothing else
                await AmfiService(phone).reveal_developer_mode_option_in_ui()
            except Exception as e:
                say(f"could not make the Developer Mode setting visible: {e}")
    print(version, "ready" if ready else "developer-mode-off")


async def find_usb():
    found = {d.serial for d in await usbmux.list_devices() if d.connection_type == "USB"}
    if not found:
        raise RuntimeError("no iPhone found on USB. Plug it into this PC with a data cable, unlock it, and try again")
    if len(found) > 1:
        raise RuntimeError(f"found {len(found)} iPhones on USB. Leave only the one you want to add")
    print(found.pop())


def end_with_input():
    """Used by the dashboard: when it ends, for any reason, this input closes and this process ends too."""
    sys.stdin.buffer.read()
    os._exit(1)


def run(arguments):
    if arguments == ["usb"]:
        work = find_usb()
    elif arguments[1:] == ["mount"]:
        work = mount(arguments[0])
    else:
        work = main(arguments[0])
    try:
        asyncio.run(device.contained(work))
        return 0
    except KeyboardInterrupt:
        pass
    except PairingDialogResponsePendingError:
        say("error: nobody tapped Trust in time. Unlock the phone and try again")
    except UserDeniedPairingError:
        say("error: Trust was declined on the phone. Replug it and try again")
    except PasswordRequiredError:
        say("error: the phone is locked. Unlock it and try again")
    except Exception as e:
        say(f"error: {str(e) or type(e).__name__}")
    return 1


if __name__ == "__main__":
    logging.basicConfig(level=logging.CRITICAL)
    if os.environ.get("IPHONECTL_FOLLOW"):
        threading.Thread(target=end_with_input, daemon=True).start()
    if sys.platform == "win32":  # the same event loop that pymobiledevice3 itself uses on Windows
        warnings.simplefilter("ignore", category=DeprecationWarning)
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    code = run(sys.argv[1:])
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)  # a normal exit would wait for the thread that is reading the input
