"""Connections to an iPhone, for old and new iOS versions.

Up to iOS 16, developer services (app control, screenshots) are reached directly over the paired
connection. Since iOS 17 they are behind an encrypted tunnel. It is built inside this process, so it
needs no administrator rights, but a process can hold only one tunnel at a time.
"""

import asyncio
import io
import sys
from contextlib import asynccontextmanager

from PIL import Image

from pymobiledevice3.exceptions import ConnectionTerminatedError, InvalidServiceError, StartServiceError
from pymobiledevice3.lockdown import create_using_mobdev2
from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
from pymobiledevice3.services.dvt.instruments.screenshot import Screenshot
from pymobiledevice3.services.mobile_image_mounter import DeveloperDiskImageMounter
from pymobiledevice3.services.screenshot import ScreenshotService

FIRST_WITH_TUNNEL = 17
DROPPED = (ConnectionTerminatedError, ConnectionError, asyncio.IncompleteReadError)  # the phone hung up


def explain(e):
    if isinstance(e, asyncio.TimeoutError):
        return "took too long"
    if isinstance(e, ConnectionTerminatedError) and "abruptly" in (str(e) or "abruptly"):
        return "the phone closed the connection"
    return str(e).splitlines()[0] if str(e) else type(e).__name__


def needs_tunnel(version):
    return int(str(version).split(".")[0]) >= FIRST_WITH_TUNNEL


async def contained(work, limit=None):
    """Run work in a task of its own. When the library closes a connection that the phone already dropped, it
    can end in a cancellation that nobody asked for. Python treats that as a request to stop the whole
    program, so here it becomes an ordinary error."""
    task = asyncio.ensure_future(work)
    try:
        await asyncio.wait({task}, timeout=limit)
        if not task.done():
            task.cancel()
            await asyncio.wait({task}, timeout=10)
            raise asyncio.TimeoutError
    except asyncio.CancelledError:  # this time somebody did ask
        task.cancel()
        raise
    if task.cancelled():
        raise RuntimeError("the connection to the phone was cut off")
    return task.result()


async def close_quietly(closing):
    """The phone may already be gone. That must not hide the result of the work, or stop the program."""
    try:
        await contained(closing, 10)
    except Exception:
        pass


class Shared:
    """One connection to a phone, used by everything in this process that needs it.

    About ten seconds after any connection from this PC to a phone closes, iOS ends the services of all the
    others from the same PC. So there is only one per phone. The dashboard sets keep, and then it also stays
    open between uses: closing it after a check would cut off whatever starts in the next seconds."""

    open = {}
    keep = False

    def __init__(self):
        self.users = 0
        self.lock = asyncio.Lock()
        self.lockdown = None


@asynccontextmanager
async def session(ip, udid):
    shared = Shared.open.setdefault((ip, udid), Shared())
    shared.users += 1

    def forget():
        if Shared.open.get((ip, udid)) is shared:
            del Shared.open[ip, udid]

    try:
        async with shared.lock:
            if shared.lockdown is not None and shared.users == 1:  # it was idle, so see whether it still works
                try:
                    await contained(shared.lockdown.get_value(key="ProductVersion"), 15)
                except Exception:
                    old, shared.lockdown = shared.lockdown, None
                    await close_quietly(old.close())
            if shared.lockdown is None:
                shared.lockdown = await contained(create_using_mobdev2(ip, udid=udid), 25)
        yield shared.lockdown
    except DROPPED:
        forget()  # whoever comes next gets a new connection
        raise
    finally:
        shared.users -= 1
        kept = Shared.keep and shared.lockdown is not None and Shared.open.get((ip, udid)) is shared
        if not shared.users and not kept:
            forget()
            if shared.lockdown is not None:
                await close_quietly(shared.lockdown.close())


def renew(udid):
    """The next user gets a new connection. The present one closes when its last user is done."""
    for key in [k for k in Shared.open if k[1] == udid]:
        del Shared.open[key]


async def release(udid):
    """Closes a connection that was kept open and is not in use."""
    for key, shared in list(Shared.open.items()):
        if key[1] == udid and not shared.users:
            del Shared.open[key]
            if shared.lockdown is not None:
                await close_quietly(shared.lockdown.close())


SETTLE = 12  # seconds. iOS takes about ten to end everything after a connection from this PC closed


@asynccontextmanager
async def instruments(services, again=True):
    """The service for app control and process lists. The phone hangs up on it when another connection from this PC
    has just closed, so it gets a second chance after that has passed, unless again is False."""
    provider = DvtProvider(services)
    try:
        await contained(provider.connect(), 30)
    except DROPPED:
        if needs_tunnel(services.product_version) or not again:
            raise
        if not Shared.keep:
            print(f"The phone hung up. Trying once more in {SETTLE} seconds...", file=sys.stderr, flush=True)
        await asyncio.sleep(SETTLE)
        provider = DvtProvider(services)
        await contained(provider.connect(), 30)
    try:
        yield provider
    finally:
        await close_quietly(provider.close())


async def image_is_mounted(lockdown):
    """For iOS 16 and earlier."""
    async with DeveloperDiskImageMounter(lockdown) as mounter:
        return await mounter.is_image_mounted("Developer")


class DeveloperModeOff(Exception):
    def __init__(self):
        super().__init__(
            "Developer Mode is off. Turn it on in Settings > Privacy & Security > Developer Mode. The phone restarts"
        )


async def check_developer_mode(lockdown):
    if lockdown.has_developer_mode and not await lockdown.get_developer_mode_status():
        raise DeveloperModeOff


@asynccontextmanager
async def developer(lockdown):
    """What developer services are reached through: the connection itself, or a tunnel over it."""
    await check_developer_mode(lockdown)
    if not needs_tunnel(lockdown.product_version):
        yield lockdown
        return

    # Imported here, because it loads a whole network stack that older phones do not need.
    from pymobiledevice3.remote.tunnel_service import CoreDeviceTunnelProxy
    from pymobiledevice3.remote.userspace_tunnel import TunnelProvider, UserspaceRsdTunnel

    async def over_network():
        try:
            return TunnelProvider(await CoreDeviceTunnelProxy.create(lockdown))
        except (InvalidServiceError, StartServiceError) as e:
            raise RuntimeError(f"the phone refused the tunnel ({explain(e)}). Is it unlocked, and on iOS 17.4 or later?") from e

    tunnel = UserspaceRsdTunnel(provider_factory=over_network)
    services = await contained(tunnel.aopen(), 40)
    try:
        yield services
    finally:
        await close_quietly(tunnel.aclose())


def as_png(data):
    """Older iOS versions send TIFF, which browsers cannot show."""
    if data.startswith(b"\x89PNG"):
        return data
    out = io.BytesIO()
    Image.open(io.BytesIO(data)).convert("RGB").save(out, "PNG")
    return out.getvalue()


async def take_screenshot(services, dvt):
    """Without dvt, only the other service is used. Older phones have a separate one for screenshots."""

    async def usual():
        async with Screenshot(dvt) as service:
            return await service.get_screenshot()

    async def other():
        if needs_tunnel(services.product_version):
            from pymobiledevice3.remote.core_device.screen_capture_service import ScreenCaptureService

            async with ScreenCaptureService(services) as service:
                display = await service.active_display_unique_id()
                return (await service.capture_screenshot(display_unique_id=display))["image"]
        async with ScreenshotService(services) as service:
            return await service.take_screenshot()

    if dvt is None:
        return await asyncio.to_thread(as_png, bytes(await asyncio.wait_for(other(), 25)))
    try:
        data = await asyncio.wait_for(usual(), 25)
        if not data:
            raise ValueError("empty screenshot")
    except Exception:
        data = await asyncio.wait_for(other(), 25)
    return await asyncio.to_thread(as_png, bytes(data))


async def mount(lockdown, report=None):
    """Returns False if the developer image was already there. report(what, done, total) hears about the progress."""
    import images  # imported here, because most commands do not need it

    async with developer(lockdown) as services:
        return await images.mount(services, needs_tunnel(lockdown.product_version), report)


async def mount_with_bar(lockdown):
    import images

    bar = images.Bar()
    try:
        return await mount(lockdown, bar)
    finally:
        bar.close()
