"""Gets Apple's developer image and mounts it on a phone, and reports the progress of both.

pymobiledevice3 can do this too, but its download holds up everything else in the process. The phone then gets
no answer to its heartbeat, and hangs up before the image is there. Here the download runs in a thread.
"""

import asyncio
import sys
import time

import requests

from developer_disk_image.exceptions import DeveloperDiskImageException
from developer_disk_image.repo import DEVELOPER_DISK_IMAGE_REPO_RAW_URL_FORMAT, DeveloperDiskImageRepository
from pymobiledevice3.common import get_home_folder
from pymobiledevice3.exceptions import AlreadyMountedError, PyMobileDevice3Exception
from pymobiledevice3.services.cryptexd import CryptexdService, fetch_cryptex_ddi
from pymobiledevice3.services.mobile_image_mounter import (
    DeveloperDiskImageMounter,
    auto_mount,
    fetch_personalized_ddi,
    uses_cryptex_image,
)

ASKING = "Asking the phone whether it has the developer image"
DOWNLOADING, SENDING, CHECKING = "Downloading the developer image", "Sending it to the phone", "The phone is checking it"
CHUNK = 1 << 16


async def within(seconds, work, doing):
    """The phone or the network can stop answering without closing the connection, and that would wait forever."""
    try:
        return await asyncio.wait_for(work, seconds)
    except asyncio.TimeoutError:
        raise RuntimeError(f"no answer for {seconds} seconds while {doing}. Is the dashboard closed, the phone unlocked, and "
                           "the network between this PC and the phone all right? Mounting over USB avoids the network: "
                           "plug the phone in and run iphonectl add again with the same name and address") from None


def nothing(what, done, total):
    """The progress goes nowhere."""


def download(ref, path, report):
    """Returns the content of a file in the image repository, or None if there is no such file."""
    url = DEVELOPER_DISK_IMAGE_REPO_RAW_URL_FORMAT.format(ref=ref, path=path)
    # The timeout is for each piece, so a slow connection is fine and a dead one is noticed.
    with requests.get(url, headers={"Accept-Encoding": "identity"}, stream=True, timeout=(15, 60)) as answer:
        if answer.status_code == 404:
            return None
        if answer.status_code != 200:
            raise DeveloperDiskImageException(f"the download of the developer image failed (error {answer.status_code})")
        total, data = int(answer.headers.get("Content-Length") or 0), bytearray()
        for piece in answer.iter_content(CHUNK):
            data += piece
            if total > 10 * CHUNK:  # the small files that come with the image are not worth showing
                report(DOWNLOADING, len(data), total)
    if total and len(data) != total:
        raise DeveloperDiskImageException("the download of the developer image was cut off. Try again")
    return bytes(data)


def fetch_older(version, report):
    """For iOS 16 and earlier. Returns the files of the image and its signature. They are kept for next time."""
    folder = get_home_folder() / "Xcode.app/Contents/Developer/Platforms/iPhoneOS.platform/DeviceSupport" / version
    image, signature = folder / "DeveloperDiskImage.dmg", folder / "DeveloperDiskImage.dmg.signature"
    if not (image.exists() and signature.exists()):  # the signature is written last, so with it the image is complete
        found = [download("main", f"DeveloperDiskImages/{version}/{file.name}", report) for file in (image, signature)]
        if None in found:
            raise RuntimeError(f"there is no developer image for iOS {version}")
        folder.mkdir(parents=True, exist_ok=True)
        for file, data in zip((image, signature), found):
            part = file.with_name(file.name + ".part")
            part.write_bytes(data)
            part.replace(file)
    return image, signature


class Mounter(DeveloperDiskImageMounter):
    report = staticmethod(nothing)

    async def upload_image(self, image_type, image, signature):
        """The same as in the library, but in pieces."""
        request = {"Command": "ReceiveBytes", "ImageType": image_type, "ImageSize": len(image), "ImageSignature": signature}
        answer = await within(45, self.service.send_recv_plist(request), "offering the image to the phone")
        if answer.get("Status") != "ReceiveBytesAck":
            raise PyMobileDevice3Exception(f"the phone refused the developer image: {answer}")
        for at in range(0, len(image), CHUNK):
            await within(45, self.service.sendall(image[at:at + CHUNK]), "sending the image")
            self.report(SENDING, min(at + CHUNK, len(image)), len(image))
        self.report(CHECKING, 0, 0)
        answer = await within(120, self.service.recv_plist(), "the phone was checking the image")
        if answer.get("Status") != "Complete":
            raise PyMobileDevice3Exception(f"the phone did not accept the developer image: {answer}")


async def mount_older(lockdown, report):
    async def ask():
        async with Mounter(lockdown=lockdown) as mounter:
            await mounter.raise_if_cannot_mount()

    report(ASKING, 0, 0)
    await within(45, ask(), "asking the phone whether it has the image")
    # Apple never shipped a 12.5 image; 12.5.x uses the 12.4 one.
    version = ".".join(lockdown.product_version.split(".")[:2])
    files = await asyncio.to_thread(fetch_older, "12.4" if version == "12.5" else version, report)
    async with Mounter(lockdown=lockdown) as mounter:
        mounter.report = report
        await mounter.mount(*files)


async def mount_newer(services, report):
    """For iOS 17 and later. Only the download is shown, because the library does the rest in one go."""
    original = DeveloperDiskImageRepository._get_blob
    DeveloperDiskImageRepository._get_blob = lambda self, path: download(self.ref, path, report)
    try:
        if uses_cryptex_image(services):
            platform = await CryptexdService(services).ddi_platform()
            await asyncio.to_thread(fetch_cryptex_ddi, platform)
        else:
            await asyncio.to_thread(fetch_personalized_ddi, services.product_type)
    finally:
        DeveloperDiskImageRepository._get_blob = original
    report(SENDING, 0, 0)
    await auto_mount(services)


async def mount(services, tunnel, report=None):
    """Returns False if the developer image was already there."""
    try:
        await (mount_newer if tunnel else mount_older)(services, report or nothing)
    except AlreadyMountedError:
        return False
    return True


def describe(what, done, total):
    if not total:
        return f"{what}..."
    return f"{what}: {100 * done // total}% ({done / 1e6:.1f} of {total / 1e6:.1f} MB)"


class Bar:
    """Shows the progress on one line of a terminal, or as a few lines where that is not possible."""

    def __init__(self, out=None):
        self.out = out or sys.stderr
        self.live = self.out.isatty()
        self.last = None  # what is on the screen
        self.width = 0
        self.at = 0.0

    def __call__(self, what, done, total):
        percent = 100 * done // total if total else 0
        if not self.live:
            step = (what, percent // 25)
            if step != self.last:
                print(describe(what, done, total), file=self.out, flush=True)
            self.last = step
            return
        new = self.last is not None and self.last != what
        if self.last == what and done != total and time.monotonic() - self.at < 0.1:
            return
        filled = 24 * done // total if total else 0
        line = f"{what:<32} [{'#' * filled}{'-' * (24 - filled)}] {percent:>3}%  {done / 1e6:.1f} of {total / 1e6:.1f} MB" if total \
            else f"{what}..."
        self.out.write(("\n" if new else "\r") + line.ljust(0 if new else self.width))
        self.out.flush()
        self.last, self.width, self.at = what, len(line), time.monotonic()

    def close(self):
        if self.live and self.last is not None:
            self.out.write("\n")
            self.out.flush()
        self.last = None
