"""The browser dashboard of iphonectl. Called by iphonectl-main.ps1.

It listens on this PC only (127.0.0.1) unless told otherwise, and needs the key in the link that it prints. Every phone is
checked once a minute. Screenshots are kept in memory only: a new one replaces the previous one, and
none is written to disk.
"""

import argparse
import asyncio
import csv
import errno
import hmac
import ipaddress
import logging
import os
import secrets
import socket
import sys
import threading
import time
import warnings
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel

import device
import remove as removal
import restart
import touch
from adding import Adding
from device import explain
from phone import CHECK_EVERY, Phone, make_phone

HERE = Path(__file__).resolve().parent
CONF = Path.home() / ".iphonectl"
COOKIE = "iphonectl_key"

phones = {}
adding = None  # the phone being added, or the last one that was
adding_task = None
checks = {}  # running checks, by phone


logged = {}  # what was last printed about each phone


def log(phone, text):
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {phone.name}: {text}", flush=True)


async def check_and_log(phone):
    """Prints a line when something about the phone goes wrong, changes or recovers, and not at every check."""
    await phone.check()
    for note in phone.notes:
        log(phone, note)
    phone.notes.clear()
    problems = [f"{what}: {why}" for what, why in phone.problems.items()]
    if phone.needs_mount:
        problems.append("the developer image is not mounted")
    now = "; ".join(problems)
    if now != logged.get(phone.udid, ""):
        log(phone, now or "everything works again")
    logged[phone.udid] = now
    if phone.needs_mount and time.monotonic() >= phone.mount_due:
        await mount_by_itself(phone)


async def mount_by_itself(phone):
    """After a restart, a phone needs its developer image again. That can only work once it is unlocked."""
    try:
        await asyncio.wait_for(phone.mount(), 600)
        phone.mount_failures = 0
        log(phone, "mounted the developer image again")
        phone.next_check = 0
    except Exception as e:
        phone.mount_failures += 1
        wait = min(60 * 2 ** phone.mount_failures, 1800)
        phone.mount_due = time.monotonic() + wait
        log(phone, f"could not mount the developer image: {explain(e)}. Next try in {wait // 60} minutes")


def start_check(phone, asked=False):
    """asked: somebody wants to see the result now, so read everything."""
    if asked:
        phone.look_at_apps()
    if phone.udid not in checks or checks[phone.udid].done():
        checks[phone.udid] = asyncio.create_task(check_and_log(phone))


def read_phones():
    """Follow the saved phone list, so that added and removed phones show up without a restart."""
    try:
        with open(CONF / "phones.csv", encoding="utf-8-sig", newline="") as f:
            rows = {row["Udid"]: row for row in csv.DictReader(f) if row.get("Udid")}
    except FileNotFoundError:
        rows = {}
    for udid, phone in list(phones.items()):
        row = rows.get(udid)
        if row is None or device.needs_tunnel(row["Ios"]) != device.needs_tunnel(phone.ios):
            phones.pop(udid).stop()
    for udid, row in rows.items():
        if udid in phones:
            phones[udid].update(row)
        else:
            phones[udid] = make_phone(row)


async def every_minute():
    while True:
        try:
            read_phones()
            for phone in phones.values():
                if time.monotonic() >= phone.next_check:
                    start_check(phone)
        except Exception as e:  # for example while the list is being rewritten
            print(f"warning: {explain(e)}", file=sys.stderr)
        await asyncio.sleep(1)


@asynccontextmanager
async def lifespan(_app):
    timer = asyncio.create_task(every_minute())
    yield
    timer.cancel()
    for task in checks.values():
        task.cancel()
    for phone in phones.values():
        if phone.wda:
            await phone.wda.stop()
        phone.stop()
    if adding_task:
        adding_task.cancel()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
KEY = ""


@app.middleware("http")
async def only_with_key(request: Request, call_next):
    given = request.query_params.get("key")
    if request.url.path == "/" and given is not None and hmac.compare_digest(given.encode(), KEY.encode()):
        # Move the key from the address bar into a cookie that other sites cannot use.
        response = RedirectResponse("/", status_code=303)
        response.set_cookie(COOKIE, KEY, max_age=365 * 86400, httponly=True, samesite="strict")
        return response
    if not hmac.compare_digest(request.cookies.get(COOKIE, "").encode(), KEY.encode()):
        return HTMLResponse("Open the dashboard with the full link that <code>iphonectl dashboard</code> printed.", 403)
    # Other pages cannot send this header, so they cannot trigger an action.
    if request.method != "GET" and request.headers.get("x-iphonectl") != "1":
        return Response("missing header", 403)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.get("/")
async def page():
    nonce = secrets.token_urlsafe(16)
    html = (HERE / "dashboard.html").read_text(encoding="utf-8").replace("__NONCE__", nonce)
    policy = (
        f"default-src 'none'; img-src 'self' data: blob:; connect-src 'self'; style-src 'nonce-{nonce}'; "
        f"script-src 'nonce-{nonce}'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
    )
    return HTMLResponse(html, headers={"Content-Security-Policy": policy, "Referrer-Policy": "no-referrer"})


@app.get("/api/state")
async def state():
    return {"now": time.time(), "every": CHECK_EVERY, "phones": [p.state() for p in phones.values()],
            "adding": adding and adding.state()}


def kind(picture):
    return "image/png" if picture.startswith(b"\x89PNG") else "image/jpeg"


def find(udid):
    if udid not in phones:
        raise HTTPException(404, "This phone is no longer in the list.")
    return phones[udid]


@app.get("/api/phones/{udid}/screen")
async def screen(udid: str):
    data = find(udid).screen
    if data is None:
        raise HTTPException(404, "No screenshot yet.")
    return Response(data, media_type=kind(data))


@app.post("/api/check")
async def check_all():
    for phone in phones.values():
        start_check(phone, asked=True)
    return {"ok": True}


@app.post("/api/phones/{udid}/check")
async def check_one(udid: str):
    start_check(find(udid), asked=True)
    return {"ok": True}


class AppChoice(BaseModel):
    bundle: str


async def act(phone, work, limit=150):
    try:
        await asyncio.wait_for(work, limit)
    except asyncio.TimeoutError:
        log(phone, "an action took too long")
        raise HTTPException(504, "The phone took too long to answer. Check its screen before trying again.")
    except Exception as e:
        log(phone, f"an action failed: {explain(e)}")
        raise HTTPException(502, explain(e))
    await asyncio.sleep(1.5)  # let the phone finish its animation before the new screenshot
    start_check(phone, asked=True)
    return {"ok": True}


@app.post("/api/phones/{udid}/open")
async def open_app(udid: str, choice: AppChoice):
    phone = find(udid)
    return await act(phone, phone.open(choice.bundle))


@app.post("/api/phones/{udid}/close")
async def close_app(udid: str, choice: AppChoice):
    phone = find(udid)
    return await act(phone, phone.close(choice.bundle))


@app.post("/api/phones/{udid}/mount")
async def mount_image(udid: str):
    phone = find(udid)
    return await act(phone, phone.mount(), 600)  # the first time, the image is downloaded


class NameTyped(BaseModel):
    name: str


@app.post("/api/phones/{udid}/restart")
async def restart_phone(udid: str, typed: NameTyped):
    phone = find(udid)
    if typed.name != phone.name:
        raise HTTPException(400, "The name does not match, so nothing was restarted.")
    if udid in checks:
        checks[udid].cancel()
    phone.stop()
    log(phone, "restarting, because somebody asked for it")
    try:
        await device.contained(restart.restart(phone.ip, udid), 60)
    except Exception as e:
        raise HTTPException(502, explain(e))
    phone.next_check = time.monotonic() + 45
    phone.look_at_apps()
    return {"message": f"{phone.name} is restarting. If it has a passcode, somebody has to unlock it before it is back on Wi-Fi."}


class Touch(BaseModel):
    kind: str
    x: float | None = None
    y: float | None = None
    x2: float | None = None
    y2: float | None = None
    text: str | None = None
    path: list[tuple[float, float, float]] | None = None


@app.post("/api/phones/{udid}/touch")
async def touch_phone(udid: str, action: Touch):
    phone = find(udid)
    wanted = action.model_dump(exclude_none=True)
    try:
        touch.check(wanted)
    except ValueError as e:
        raise HTTPException(400, str(e))
    try:
        await asyncio.wait_for(phone.touch(wanted), 240)  # the first time, WebDriverAgent has to start
    except asyncio.TimeoutError:
        log(phone, f"{wanted['kind']} took too long")
        raise HTTPException(504, "The phone took too long to answer. Check its screen before trying again.")
    except Exception as e:
        log(phone, f"{wanted['kind']} failed: {explain(e)}")
        raise HTTPException(502, explain(e))
    return {"ok": True}


@app.get("/api/phones/{udid}/live")
async def live_picture(udid: str, after: float = 0):
    """The next picture. Asking for it keeps the connection to the phone open."""
    phone = find(udid)
    try:
        picture, at = await asyncio.wait_for(phone.picture(after), 60)
    except Exception as e:
        log(phone, f"live pictures stopped: {explain(e)}")
        raise HTTPException(502, explain(e))
    if picture is None:
        return Response(status_code=204)
    return Response(picture, media_type=kind(picture), headers={"X-Screen-At": repr(at)})


class NewPhone(BaseModel):
    name: str
    ip: str


@app.post("/api/add")
async def add_phone(new: NewPhone):
    global adding, adding_task
    if adding_task and not adding_task.done():
        raise HTTPException(409, f"{adding.name} is being added. Finish or cancel that first.")
    try:
        adding = Adding(new.name, new.ip)
    except ValueError as e:
        raise HTTPException(400, str(e))

    async def add_and_check():
        await adding.run()
        read_phones()
        if adding.udid in phones and adding.result:
            phones[adding.udid].next_check = 0  # show it right away

    adding_task = asyncio.create_task(add_and_check())
    return {"ok": True}


@app.post("/api/add/cancel")
async def cancel_add():
    if adding_task and not adding_task.done():
        adding_task.cancel()
        await asyncio.wait({adding_task})
        read_phones()
    return {"ok": True}


@app.post("/api/phones/{udid}/remove")
async def remove_phone(udid: str, typed: NameTyped):
    phone = find(udid)
    if typed.name != phone.name:
        raise HTTPException(400, "The name does not match, so nothing was removed.")
    if udid in checks:
        checks[udid].cancel()
    phone.stop()
    try:
        message = await removal.remove(phone.name)
    except Exception as e:
        raise HTTPException(502, explain(e))
    read_phones()
    return {"message": message}


def load_key():
    """The same key every time, so that a bookmark or an open tab keeps working."""
    file = CONF / "dashboard-key.txt"
    if file.exists() and len(file.read_text().strip()) >= 32:
        return file.read_text().strip()
    CONF.mkdir(exist_ok=True)
    key = secrets.token_urlsafe(32)
    file.write_text(key)
    return key


def own_addresses():
    """The IPv4 addresses of this PC on its networks."""
    try:
        found = {item[4][0] for item in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)}
    except OSError:
        found = set()
    return sorted(a for a in found if not ipaddress.ip_address(a).is_loopback)


def listen_address(text):
    if text.lower() == "all":
        return ipaddress.IPv4Address("0.0.0.0")
    try:
        return ipaddress.IPv4Address("127.0.0.1" if text.lower() == "localhost" else text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text} is not an IPv4 address. Use an address of this PC, or: all") from None


def open_listener(address, port):
    listener = socket.socket(socket.AF_INET)
    if sys.platform == "win32":
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        listener.bind((str(address), port))
    except OSError as e:
        listener.close()
        if e.errno == errno.EADDRNOTAVAIL or getattr(e, "winerror", None) == 10049:
            raise RuntimeError(f"{address} is not an address of this PC. It has: {', '.join(own_addresses()) or 'none'}") from e
        raise RuntimeError(f"port {port} is in use. Is the dashboard already running? "
                           f"Otherwise choose another one: iphonectl dashboard {port + 1}") from e
    return listener


def follow_parent():
    """End when the PowerShell that started this process ends, even if it was killed."""
    parent = os.environ.get("IPHONECTL_PARENT", "")
    if not parent.isdigit():
        return

    def wait_windows():
        import ctypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
        handle = kernel.OpenProcess(0x00100000, False, int(parent))  # SYNCHRONIZE
        if handle and kernel.WaitForSingleObject(handle, 0xFFFFFFFF) == 0:
            os._exit(0)  # the helpers notice and end too

    def wait_other():
        while True:
            try:
                os.kill(int(parent), 0)
            except OSError:
                os._exit(0)
            time.sleep(1)

    threading.Thread(target=wait_windows if sys.platform == "win32" else wait_other, daemon=True).start()


def main():
    global KEY
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8377)
    parser.add_argument("--listen", type=listen_address, default="127.0.0.1")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--keep-ready", action="store_true")
    options = parser.parse_args()

    logging.basicConfig(level=logging.INFO if options.debug else logging.ERROR, format="%(asctime)s  %(name)s: %(message)s")
    if sys.platform == "win32":  # the same event loop that pymobiledevice3 itself uses on Windows
        warnings.simplefilter("ignore", category=DeprecationWarning)
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    try:
        listener = open_listener(options.listen, options.port)
    except RuntimeError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    device.Shared.keep = True
    Phone.keep_ready = options.keep_ready
    follow_parent()
    KEY = load_key()

    def link_to(host):
        return f"http://{host}:{options.port}/?key={KEY}"

    everywhere = options.listen.is_unspecified
    link = link_to("127.0.0.1" if everywhere else options.listen)
    print(f"Dashboard: {link}")
    if everywhere:
        for address in own_addresses():
            print(f"From other devices: {link_to(address)}")
    if not options.listen.is_loopback:
        print("Other devices on the network can reach this page. The connection is not encrypted, so use it only on a\n"
              "network that you trust. If they cannot connect, allow Python in Windows Firewall for private networks.")
    print("The link gives control of your phones, so keep it private.\nPress Ctrl+C to stop.", flush=True)
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False, timeout_graceful_shutdown=3))

    async def serve():
        if not options.no_browser:
            asyncio.get_running_loop().call_later(1, webbrowser.open, link)
        await server.serve(sockets=[listener])

    try:
        asyncio.run(serve())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
