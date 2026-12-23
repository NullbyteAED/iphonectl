"""Connections to an iPhone, for old and new iOS versions.

Up to iOS 16, developer services (app control, screenshots) are reached directly over the paired
connection. Since iOS 17 they are behind an encrypted tunnel. It is built inside this process, so it
needs no administrator rights, but a process can hold only one tunnel at a time.
"""

import asyncio
import io
from contextlib import asynccontextmanager

from PIL import Image

from pymobiledevice3.exceptions import AlreadyMountedError, InvalidServiceError, StartServiceError
from pymobiledevice3.lockdown import create_using_mobdev2
from pymobiledevice3.services.dvt.instruments.screenshot import Screenshot
from pymobiledevice3.services.mobile_image_mounter import auto_mount
from pymobiledevice3.services.screenshot import ScreenshotService

FIRST_WITH_TUNNEL = 17


def explain(e):
    if isinstance(e, asyncio.TimeoutError):
        return "took too long"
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


@asynccontextmanager
async def session(ip, udid):
    lockdown = await contained(create_using_mobdev2(ip, udid=udid), 25)
    try:
        yield lockdown
    finally:
        await close_quietly(lockdown.close())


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

    try:
        data = await asyncio.wait_for(usual(), 25)
        if not data:
            raise ValueError("empty screenshot")
    except Exception:
        data = await asyncio.wait_for(other(), 25)
    return await asyncio.to_thread(as_png, bytes(data))


async def mount(lockdown):
    """Returns False if the developer image was already there."""
    async with developer(lockdown) as services:
        # Apple never shipped a 12.5 image; 12.5.x uses the 12.4 one.
        version = "12.4" if lockdown.product_version.startswith("12.5") else None
        try:
            await auto_mount(services, version=version)
        except AlreadyMountedError:
            return False
    return True
