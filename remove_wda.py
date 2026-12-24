"""Removes WebDriverAgent, and nothing else, from one phone or from all saved ones. Used by iphonectl remove-wda [name]."""

import asyncio
import csv
import sys
import warnings
from pathlib import Path

from pymobiledevice3.services.installation_proxy import InstallationProxyService

import appstate
import device

RUNNER = "WebDriverAgentRunner-Runner"  # the program inside WebDriverAgent


async def find(row):
    async with device.session(row["Ip"], row["Udid"]) as lockdown:
        apps = await appstate.installed_apps(lockdown)
    return [b for b, i in apps.items() if i.get("CFBundleExecutable") == RUNNER and b.endswith(".xctrunner")]


async def remove(row, bundle):
    async with device.session(row["Ip"], row["Udid"]) as lockdown:
        async with InstallationProxyService(lockdown=lockdown) as proxy:
            await proxy.uninstall(bundle)


async def main():
    with open(Path.home() / ".iphonectl" / "phones.csv", encoding="utf-8-sig", newline="") as f:
        rows = [r for r in csv.DictReader(f) if r.get("Udid") and (len(sys.argv) < 2 or r["Name"] == sys.argv[1])]
    if not rows:
        print("No saved phone has that name.")
        return
    found = []
    for row in rows:
        try:
            bundles = await device.contained(find(row), 60)
            print(f"{row['Name']}: {', '.join(bundles) or 'not installed'}", flush=True)
            found += [(row, b) for b in bundles]
        except Exception as e:
            print(f"{row['Name']}: could not look: {type(e).__name__}: {e}", flush=True)
    if not found:
        print("Nothing to remove.")
        return
    if input(f"\nRemove WebDriverAgent from {len(found)} phone(s)? No other app is touched. (y/n) ").strip().lower() not in ("y", "yes"):
        print("Nothing was removed.")
        return
    for row, bundle in found:
        try:
            await device.contained(remove(row, bundle), 90)
            left = await device.contained(find(row), 60)
            print(f"{row['Name']}: {'STILL THERE' if left else 'removed'}", flush=True)
        except Exception as e:
            print(f"{row['Name']}: could not remove it: {type(e).__name__}: {e}", flush=True)
    print("On each phone you can also turn off Settings > Developer > Enable UI Automation.")


if sys.platform == "win32":
    warnings.simplefilter("ignore", category=DeprecationWarning)
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
try:
    asyncio.run(main())
except KeyboardInterrupt:
    print("\nStopped.")
