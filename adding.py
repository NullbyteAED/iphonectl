"""Adds a phone from the dashboard. It runs the same pairing.py as "iphonectl add", one step at a time."""

import asyncio
import ipaddress
import os
import re
import subprocess
import sys
from pathlib import Path

import remove as saved


class Adding:
    def __init__(self, name, ip):
        self.name = name.strip()
        self.message = "Looking for the iPhone on USB"
        self.error = None
        self.result = None  # "done", "developer-mode-off" or "not-mounted"
        self.udid = None
        self.process = None
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", self.name):
            raise ValueError("Use only letters, digits, dots, dashes and underscores in the name.")
        try:
            self.ip = str(ipaddress.ip_address(ip.strip()))
        except ValueError:
            raise ValueError("That is not an IP address. It looks like 10.0.100.137.") from None

    def state(self):
        return {"name": self.name, "message": self.message, "error": self.error, "result": self.result}

    async def _pairing(self, *arguments):
        self.process = process = subprocess.Popen(
            [sys.executable, "-B", str(Path(__file__).resolve().parent / "pairing.py"), *arguments],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", errors="replace",
            env={**os.environ, "PYTHONUTF8": "1", "IPHONECTL_FOLLOW": "1"},
        )

        def read():
            error = "the pairing stopped unexpectedly"
            for line in process.stderr:
                if line.startswith("error: "):
                    error = line[7:].strip()
                elif line.strip():
                    self.message = line.strip()
            return process.stdout.read().strip(), process.wait(), error

        try:
            output, code, error = await asyncio.to_thread(read)
        finally:
            if process.poll() is None:
                process.kill()
        if code != 0:
            raise RuntimeError(error)
        return output

    def _check_names(self):
        for row in saved.read_rows():
            if row["Udid"] == self.udid and row["Name"] != self.name:
                raise RuntimeError(f"this phone is already saved as {row['Name']}")
            if row["Udid"] != self.udid and row["Name"].lower() == self.name.lower():
                raise RuntimeError(f"another phone is already called {row['Name']}")

    def _save(self, version):
        rows = [r for r in saved.read_rows() if r["Udid"] != self.udid]
        saved.write_rows([*rows, {"Name": self.name, "Udid": self.udid, "Ip": self.ip, "Ios": version}])

    async def run(self):
        try:
            self.udid = await self._pairing("usb")
            self._check_names()
            self.message = "Reading the phone"
            version, ready = (await self._pairing(self.udid)).split()
            if ready != "ready":
                self._save(version)
                self.result = "developer-mode-off"
                return
            self.message = "Mounting the developer image. The first time, it is downloaded, which can take a few minutes"
            try:
                await self._pairing(self.udid, "mount")
                result = "done"
            except RuntimeError as e:
                self.message, result = str(e), "not-mounted"
            finally:
                self._save(version)  # it is paired, so keep it even if the mounting failed or was cancelled
            self.result = result
        except asyncio.CancelledError:
            self.error = "Cancelled."
            raise
        except Exception as e:
            text = str(e) or type(e).__name__
            self.error = text[0].upper() + text[1:] + ("" if text.endswith(".") else ".")
