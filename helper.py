"""A helper process of the dashboard, for one phone that needs a tunnel (iOS 17 and later).

It reads one request per line and answers with one line. When its input closes, the dashboard has ended or
was killed, and the helper ends too.
"""

import asyncio
import base64
import json
import logging
import os
import signal
import sys
import threading
import traceback
import warnings

import device
from phone import HelperPhone, Phone

phone = None


async def handle(request):
    global phone
    if phone is None:
        phone = Phone(request["row"])
    phone.update(request["row"])
    answer = {"id": request["id"], "error": None}
    try:
        if request["do"] == "check":
            before = phone.screen_at
            await phone.check()
            if "connection" in phone.problems:
                raise RuntimeError(phone.problems["connection"])
            answer["readings"] = {name: getattr(phone, name) for name in (*HelperPhone.READINGS, "problems")}
            new = phone.screen is not None and phone.screen_at != before
            answer["screen"] = base64.b64encode(phone.screen).decode() if new else None
        elif request["do"] == "mount":
            await device.contained(phone.mount())
        elif request["do"] == "touch":
            await phone.touch(request["action"])
        elif request["do"] == "picture":
            picture, answer["screen_at"] = await phone.picture(request["action"])
            answer["screen"] = base64.b64encode(picture).decode() if picture else None
        elif request["do"] in ("open", "close"):
            await device.contained(getattr(phone, request["do"])(request["bundle"]))
        else:
            raise ValueError("unknown request")
    except Exception as e:
        answer["error"] = device.explain(e)
    return answer


async def main(output):
    loop = asyncio.get_running_loop()
    requests = asyncio.Queue()

    def read():
        for line in sys.stdin.buffer:
            loop.call_soon_threadsafe(requests.put_nowait, json.loads(line))
        os._exit(0)  # at once, even in the middle of something

    threading.Thread(target=read, daemon=True).start()
    running = set()

    async def respond(request):
        answer = await handle(request)
        output.write(json.dumps(answer).encode() + b"\n")  # not interrupted, because nothing is awaited here
        output.flush()

    while True:  # side by side, because gestures must not wait for pictures. The phone's own locks keep order.
        task = asyncio.create_task(respond(await requests.get()))
        running.add(task)
        task.add_done_callback(running.discard)


if __name__ == "__main__":
    logging.basicConfig(level=logging.ERROR)
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl+C is for the dashboard, which then closes the input
    answers = os.fdopen(os.dup(sys.stdout.fileno()), "wb")
    sys.stdout = sys.stderr  # so that nothing else can end up between the answers
    if sys.platform == "win32":  # the same event loop that pymobiledevice3 itself uses on Windows
        warnings.simplefilter("ignore", category=DeprecationWarning)
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    device.Shared.keep = True
    try:
        asyncio.run(main(answers))
    except BaseException:
        traceback.print_exc()
    sys.stderr.flush()
    os._exit(1)  # a normal exit would wait for the thread that is reading the input
