"""Restarts a phone over the network. The caller has already asked for confirmation.

This does not use the service for app control, so it also works when that one is stuck. A phone with a passcode
does not join its Wi-Fi again until somebody unlocks it.
"""

import asyncio
import sys
import warnings

import device
from pymobiledevice3.services.diagnostics import DiagnosticsService


async def restart(ip, udid):
    async with device.session(ip, udid) as lockdown:
        async with DiagnosticsService(lockdown) as service:
            await service.restart()
        device.renew(udid)


if __name__ == "__main__":
    if sys.platform == "win32":  # the same event loop that pymobiledevice3 itself uses on Windows
        warnings.simplefilter("ignore", category=DeprecationWarning)
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        asyncio.run(device.contained(restart(*sys.argv[1:3]), 60))
        print("The phone is restarting.")
    except Exception as e:
        print(f"error: {device.explain(e)}", file=sys.stderr)
        sys.exit(1)
