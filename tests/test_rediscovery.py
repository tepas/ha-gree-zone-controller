"""The controller is found again by its MAC after its IP address changed.

Run with `pytest` or `python tests/test_rediscovery.py` (needs `cryptography`)."""
import asyncio
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_setpoint_memory as base  # noqa: E402  (stubs Home Assistant, freezes time.monotonic)

REAL_MONOTONIC = base.REAL_MONOTONIC

from gree_zone import api  # noqa: E402
from gree_zone.const import GENERIC_KEY  # noqa: E402

coord = base.coord


class FakeModule(asyncio.DatagramProtocol):
    """Answers a scan like the WiFi module does."""

    def __init__(self, mac):
        self.mac = mac

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        if json.loads(data) == {"t": "scan"}:
            pack = api._encrypt(json.dumps({"t": "dev", "mac": self.mac, "subCnt": 5}), GENERIC_KEY)
            self.transport.sendto(json.dumps({"t": "pack", "pack": pack}).encode(), addr)


async def discover_finds_the_module():
    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(
        lambda: FakeModule("aabbccddeeff"), local_addr=("127.0.0.1", 0)
    )
    port, api.PORT = api.PORT, transport.get_extra_info("sockname")[1]
    try:
        assert await api.discover(["127.0.0.1"], timeout=0.3) == {"aabbccddeeff": "127.0.0.1"}
    finally:
        api.PORT = port
        transport.close()


class MovedController(base.FakeController):
    """Silent on its old address, answers on the new one."""

    host = "192.168.1.50"

    async def status(self, target, cols):
        if self.host != "192.168.1.77":
            raise base.GreeZoneError("silence")
        return await super().status(target, cols)

    async def bind(self):
        if self.host != "192.168.1.77":
            raise base.GreeZoneError("silence")
        return "k"


class Hass:
    class config_entries:
        @staticmethod
        def async_update_entry(entry, data):
            entry.data = data


async def coordinator_follows_the_module(found, expect_host):
    entry = base.Entry()
    entry.data = {**base.Entry.data, "host": "192.168.1.50"}
    dev = MovedController()

    async def discover(addresses):
        return found

    coord.discover = discover
    c = coord.GreeZoneCoordinator(Hass(), entry, dev)
    try:
        await c.async_request_refresh()
        ok = True
    except base.Err:
        ok = False
    assert dev.host == entry.data["host"] == expect_host, (dev.host, entry.data)
    assert ok == (expect_host == "192.168.1.77")
    assert entry.data["key"] == "k" and entry.data["zones"]


async def coordinator_sweeps_when_broadcast_is_ignored():
    entry = base.Entry()
    entry.data = {**base.Entry.data, "host": "192.168.1.50"}
    dev = MovedController()
    calls = []

    async def discover(addresses):
        calls.append(addresses)
        return {"gw": "192.168.1.77"} if "192.168.1.77" in addresses else {}

    coord.discover = discover
    c = coord.GreeZoneCoordinator(Hass(), entry, dev)
    await c.async_request_refresh()
    assert dev.host == entry.data["host"] == "192.168.1.77"
    # Broadcast first, then one sweep of the local /24; the disabled adapter is left alone.
    assert calls[0] == [] and len(calls) == 2
    assert len(calls[1]) == 254 and not any(a.startswith("172.") for a in calls[1])

    # Gone again: the sweep is not repeated on every failed poll.
    dev.host = entry.data["host"] = "192.168.1.50"
    for _ in range(2):
        try:
            await c.async_request_refresh()
        except base.Err:
            pass
    assert len(calls) == 4 and calls[2] == calls[3] == []


def sweep_address_list():
    sweep = api.sweep_addresses
    hosts = sweep(["192.168.1.50/24", "192.168.1.20/24"])
    assert len(hosts) == 254 and hosts[0] == "192.168.1.1" and hosts[-1] == "192.168.1.254"
    assert len(sweep(["192.168.1.50/24", "10.0.0.5/24"])) == 508
    # A big network is cut down to the /24 around the address; names are skipped.
    assert sweep(["10.1.2.3/8"])[0] == "10.1.2.1" and len(sweep(["10.1.2.3/8"])) == 254
    assert sweep(["gree.local/24", ""]) == []


def setup_form_suggestion():
    zone = {"mac": "gw", "subCnt": 5, "ip": "192.168.1.77"}
    split = {"mac": "split", "ip": "192.168.1.9"}
    pick = api.pick_controller
    assert pick({"gw": zone}, set()) == "192.168.1.77"
    # A split system on the same network does not get in the way of the gateway.
    assert pick({"gw": zone, "split": split}, set()) == "192.168.1.77"
    # Already set up, nothing found, or more than one to choose from: no suggestion.
    assert pick({"gw": zone}, {"gw"}) is None
    assert pick({}, set()) is None
    assert pick({"gw": zone, "gw2": {**zone, "mac": "gw2", "ip": "192.168.1.78"}}, set()) is None
    assert pick({"gw": zone, "gw2": {**zone, "mac": "gw2", "ip": "192.168.1.78"}}, {"gw"}) == "192.168.1.78"
    # No gateway at all: a single unknown device is still suggested.
    assert pick({"split": split}, set()) == "192.168.1.9"
    assert pick({"split": {**split, "subCnt": "x"}}, set()) == "192.168.1.9"


async def main():
    await discover_finds_the_module()
    print("1. broadcast scan returns {mac: ip}")
    setup_form_suggestion()
    print("1b. setup form suggests the one controller that is not set up yet")
    await coordinator_follows_the_module({"gw": "192.168.1.77", "other": "192.168.1.9"}, "192.168.1.77")
    print("2. new address followed and stored, polling resumes")
    await coordinator_follows_the_module({"other": "192.168.1.9"}, "192.168.1.50")
    print("3. module not found: address kept, update fails as before")
    sweep_address_list()
    await coordinator_sweeps_when_broadcast_is_ignored()
    print("4. broadcast ignored: found by scanning each address, at most once a minute")


def test_rediscovery():
    # The discovery waits for replies, so it needs the real clock back for a moment.
    frozen, time.monotonic = time.monotonic, REAL_MONOTONIC
    try:
        asyncio.run(main())
    finally:
        time.monotonic = frozen


if __name__ == "__main__":
    test_rediscovery()
    print("OK")
