"""Live control of one phone: one connection stays open for the pictures and the gestures.

Opening a connection takes seconds, so doing it for every tap or swipe is far too slow to use. This runs
while a browser asks for pictures, and ends by itself soon after it stops asking.
"""

import asyncio
import io
import time
from contextlib import AsyncExitStack

from PIL import Image

import device
import touch

IDLE = 10  # seconds without a request for a picture
HEIGHT = 1400  # pixels; larger pictures only take longer


def as_jpeg(data):
    picture = Image.open(io.BytesIO(data)).convert("RGB")
    if picture.height > HEIGHT:
        picture = picture.resize((round(picture.width * HEIGHT / picture.height), HEIGHT))
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=80)
    return out.getvalue()


class Live:
    def __init__(self, phone):
        self.phone = phone
        self.asked = time.monotonic()
        self.ready = asyncio.Event()
        self.changed = asyncio.Event()  # replaced after every new picture
        self.turn = asyncio.Lock()  # a picture in transfer would disturb the timing of a gesture
        self.services = self.hid = None
        self.task = asyncio.create_task(device.contained(self._run()))

    @property
    def active(self):
        return not self.task.done()

    async def _run(self):
        phone = self.phone
        async with phone.lock, AsyncExitStack() as open_:
            lockdown = await open_.enter_async_context(phone.connect())
            self.services = await open_.enter_async_context(device.developer(lockdown))
            try:
                dvt = await open_.enter_async_context(device.instruments(self.services))
            except (*device.DROPPED, asyncio.TimeoutError):
                if device.needs_tunnel(phone.ios):
                    raise
                dvt = None  # older phones have a separate service for screenshots
            if device.needs_tunnel(phone.ios):
                self.hid = await open_.enter_async_context(touch.input_service(self.services))
            self.ready.set()
            while time.monotonic() - self.asked < IDLE:
                async with self.turn:
                    data = await device.take_screenshot(self.services, dvt)
                phone.screen, phone.screen_at = await asyncio.to_thread(as_jpeg, data), time.time()
                phone.reached_at = phone.screen_at
                old, self.changed = self.changed, asyncio.Event()
                old.set()
                await asyncio.sleep(0.03)

    async def _until(self, event, limit):
        """Waits for the event, but not longer than the connection lasts. False if it took too long."""
        waiting = asyncio.ensure_future(event.wait())
        try:
            await asyncio.wait({waiting, self.task}, timeout=limit, return_when=asyncio.FIRST_COMPLETED)
        finally:
            waiting.cancel()
        if self.task.done() and not event.is_set():
            error = None if self.task.cancelled() else self.task.exception()
            raise error or RuntimeError("the live connection ended")
        return event.is_set()

    async def newer_than(self, after):
        self.asked = time.monotonic()
        if not self.ready.is_set() and not await self._until(self.ready, 8):
            return False
        if (self.phone.screen_at or 0) <= after:
            await self._until(self.changed, 8)
        return (self.phone.screen_at or 0) > after

    async def do(self, action):
        self.asked = time.monotonic()
        if not await self._until(self.ready, 60):
            raise RuntimeError("the phone took too long to connect")
        if self.hid is None:
            await self.phone.webdriveragent().do(action)
            return
        async with self.turn:
            await touch.do_new(self.services, action, self.hid)
        self.asked = time.monotonic()

    async def stop(self):
        self.task.cancel()
        await asyncio.wait({self.task}, timeout=15)
