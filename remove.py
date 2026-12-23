"""Removes a phone from iphonectl. The caller has already asked for confirmation.

It ends the pairing and deletes what this PC saved about the phone. On the phone itself, only the entry for
this PC in its list of trusted computers changes.
"""

import asyncio
import csv
import io
import os
import sys
import time
import warnings
from pathlib import Path

import device
from pymobiledevice3.common import get_home_folder

CONF = Path.home() / ".iphonectl"
FIELDS = ("Name", "Udid", "Ip", "Ios")


def read_rows():
    if not (CONF / "phones.csv").exists():
        return []
    with open(CONF / "phones.csv", encoding="utf-8-sig", newline="") as f:
        return [{k: row.get(k) or "" for k in FIELDS} for row in csv.DictReader(f)]


def write_rows(rows):
    text = io.StringIO()
    writer = csv.DictWriter(text, FIELDS, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    writer.writeheader()
    writer.writerows(rows)
    new = CONF / "phones.csv.new"
    new.write_bytes(text.getvalue().encode("utf-8-sig"))
    for attempt in range(20):
        try:
            return os.replace(new, CONF / "phones.csv")
        except PermissionError:  # Windows refuses while another iphonectl is reading the file
            if attempt == 19:
                raise
            time.sleep(0.1)


async def unpair(ip, udid):
    async with device.session(ip, udid) as lockdown:
        await lockdown.unpair()


async def remove(name):
    """Returns a sentence about how it went."""
    rows = read_rows()
    row = next((r for r in rows if r["Name"] == name), None)
    if row is None:
        raise ValueError(f"unknown phone '{name}'")
    others = [r for r in rows if r is not row]
    udid = row["Udid"]
    if any(r["Udid"] == udid for r in others):
        write_rows(others)
        return f"{name} was removed. The same phone is also saved under another name, so its pairing was kept."
    try:
        await device.contained(unpair(row["Ip"], udid), 30)
        note = "It no longer trusts this PC."
    except Exception as e:
        note = f"It could not be reached to end the pairing, so it still lists this PC as trusted ({device.explain(e)})."
    write_rows(others)
    (get_home_folder() / f"{udid}.plist").unlink(missing_ok=True)
    (CONF / f"apps-{udid}.txt").unlink(missing_ok=True)
    return f"{name} was removed. {note}"


if __name__ == "__main__":
    if sys.platform == "win32":  # the same event loop that pymobiledevice3 itself uses on Windows
        warnings.simplefilter("ignore", category=DeprecationWarning)
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        print(asyncio.run(remove(sys.argv[1])))
    except Exception as e:
        print(f"error: {str(e) or type(e).__name__}", file=sys.stderr)
        sys.exit(1)
