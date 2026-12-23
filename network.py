"""How an iPhone is connected: Wi-Fi, Ethernet or cellular, and the name of the Wi-Fi network."""

import asyncio
import ipaddress
import socket

import device
from pymobiledevice3.services.diagnostics import DiagnosticsService
from pymobiledevice3.services.dvt.instruments.network_monitor import (
    ConnectionDetectionEvent,
    InterfaceDetectionEvent,
    NetworkMonitor,
)


def kind_of(interface):
    if interface == "en0":  # on every iPhone, this is the built-in Wi-Fi
        return "Wi-Fi"
    if interface.startswith("en"):
        return "Ethernet"
    if interface.startswith("pdp_ip"):
        return "Cellular"
    return "Other"


def plain(address):
    return getattr(address, "ipv4_mapped", None) or address


async def interface_of(dvt, ip):
    """The name of the interface that has this IP address, or None. The phone reports its interfaces and open
    connections, and the connection to this PC is always one of them."""
    wanted = ipaddress.ip_address(await asyncio.to_thread(socket.gethostbyname, ip))
    names, index = {}, None

    async def listen(monitor):
        nonlocal index
        async for event in monitor:
            if isinstance(event, InterfaceDetectionEvent):
                names[event.interface_index] = event.name
            elif isinstance(event, ConnectionDetectionEvent) and event.local_address.address is not None:
                if plain(event.local_address.address) == wanted:
                    index = event.interface_index
            if index in names:
                return

    async def ask():
        async with NetworkMonitor(dvt) as monitor:
            try:
                await device.contained(listen(monitor), 8)
            except asyncio.TimeoutError:
                pass

    try:
        await device.contained(ask(), 15)
    except asyncio.TimeoutError:
        pass  # it did not confirm the end of the monitoring, which does not matter
    return names.get(index)


def text(value):
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    return str(value).strip("\0 ")


def find_ssid(entry):
    """The network name in what the Wi-Fi driver reports. None if it is missing or hidden by iOS."""
    if isinstance(entry, dict):
        for key, value in entry.items():
            name = key.upper().replace("_", "")
            if name.endswith("SSID") and not name.endswith("BSSID") and isinstance(value, (str, bytes)):
                if text(value) and "redacted" not in text(value).lower():
                    return text(value)
        for value in entry.values():
            found = find_ssid(value)
            if found:
                return found
    elif isinstance(entry, list):
        for value in entry:
            found = find_ssid(value)
            if found:
                return found
    return None


async def wifi_entry(lockdown):
    async with DiagnosticsService(lockdown) as service:
        return await service.get_wifi()


async def read(lockdown, dvt, ip):
    result = {"interface": await interface_of(dvt, ip), "kind": None, "ssid": None}
    if result["interface"]:
        result["kind"] = kind_of(result["interface"])
    if result["kind"] == "Wi-Fi":
        try:
            result["ssid"] = find_ssid(await device.contained(wifi_entry(lockdown), 15))
        except Exception:
            pass  # the name is a bonus
    return result
