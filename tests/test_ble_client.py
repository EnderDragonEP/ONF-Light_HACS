"""Tests for the connection handling in ble_client (run with: pytest).

Home Assistant and bleak are replaced by small stand-ins, so these tests need
neither. FakeLight behaves like a real one: it accepts one connection, stops
advertising while it is connected, and answers each command with a notification.
"""
import asyncio
import importlib
import logging
import sys
import types

import pytest

ADDRESS = "AA:BB:CC:DD:EE:FF"


class BleakError(Exception):
    """Stand-in for bleak.exc.BleakError."""


class BleakCharacteristicNotFoundError(BleakError):
    """Stand-in for bleak.exc.BleakCharacteristicNotFoundError."""


class FakeLight:
    """One light, plus the BlueZ state about it."""

    def __init__(self):
        self.powered = True
        self.linked = False  # What BlueZ believes; survives a lost client.
        self.open_sockets = 0
        self.connects = 0
        self.disconnects = 0
        self.cache_cleared = 0
        self.replies_to_skip = 0
        self.reply_delays = []  # Seconds to hold back each of the next replies.
        self.unexpected = []  # Notifications to send ahead of the next reply.
        self.written = []  # Every command the light received.
        self.write_errors = []
        self.notify_errors = []
        self.timing = []  # Every connection timing that was asked for.
        self.timing_errors = []
        self.hang = set()  # Operations that never return.
        self.slow = set()  # Operations that take a moment.
        self.entered = asyncio.Event()  # Set when a slow or hanging call starts.
        self.client = None

    @staticmethod
    def reply_to(command):
        if command == b"rv?":
            return b"R09A"
        if command.startswith(b"lv"):
            return b"50%"
        if command.startswith(b"lx"):
            return b"50%40%"
        return command[:1] + b"\x01"  # Clock and timer commands are acknowledged.

    @property
    def advertising(self):
        return self.powered and not self.linked

    async def step(self, name):
        if name in self.hang:
            self.entered.set()
            await asyncio.Event().wait()
        if name in self.slow:
            self.entered.set()
            await asyncio.sleep(0.05)

    def drop(self):
        """The light ends the connection by itself."""
        client = self.client
        self.linked = False
        client.is_connected = False
        client.disconnected_callback(client)


class FakeClient:
    """Stand-in for a connected BleakClient."""

    def __init__(self, light, disconnected_callback):
        self.light = light
        self.disconnected_callback = disconnected_callback
        self.is_connected = True
        self.socket_open = True
        self.notify = None
        light.open_sockets += 1

    async def start_notify(self, _uuid, handler):
        await self.light.step("start_notify")
        if self.light.notify_errors:
            raise self.light.notify_errors.pop(0)
        self.notify = handler

    async def stop_notify(self, _uuid):
        await self.light.step("stop_notify")

    async def write_gatt_char(self, _uuid, data):
        light = self.light
        await light.step("write")
        if light.write_errors:
            raise light.write_errors.pop(0)
        light.written.append(bytes(data))
        if light.replies_to_skip:
            light.replies_to_skip -= 1
            return
        for reply in light.unexpected:
            self.deliver(reply)
        light.unexpected.clear()
        reply = light.reply_to(bytes(data))
        delay = light.reply_delays.pop(0) if light.reply_delays else 0
        if delay:
            asyncio.get_running_loop().call_later(delay, self.deliver, reply)
        else:
            self.deliver(reply)

    def deliver(self, reply):
        if self.is_connected:  # A closed link delivers nothing.
            self.notify(0, bytearray(reply))

    async def clear_cache(self):
        self.light.cache_cleared += 1

    async def set_connection_params(self, min_interval, max_interval, latency, timeout):
        await self.light.step("timing")
        if self.light.timing_errors:
            raise self.light.timing_errors.pop(0)
        self.light.timing.append((min_interval, max_interval, latency, timeout))

    async def disconnect(self):
        await self.light.step("disconnect")
        if self.is_connected:
            self.light.disconnects += 1
            self.light.linked = False
            self.is_connected = False
            self.disconnected_callback(self)
        if self.socket_open:
            self.socket_open = False
            self.light.open_sockets -= 1


@pytest.fixture
def ble(monkeypatch):
    """Import ble_client with stand-ins, and with short timeouts."""
    # management: what Home Assistant uses to set the timing on local adapters.
    state = types.SimpleNamespace(light=None, management=object())
    manager = types.SimpleNamespace(get_bluez_mgmt_ctl=lambda: state.management)

    async def establish_connection(_cls, _device, _name, disconnected_callback, **_kw):
        light = state.light
        await light.step("connect")
        if not light.advertising:
            raise BleakError("connect failed")
        light.connects += 1
        light.linked = True
        light.client = FakeClient(light, disconnected_callback)
        return light.client

    async def close_stale_connections_by_address(_address):
        state.light.linked = False

    def ble_device_from_address(_hass, address, connectable):
        assert connectable
        return address if state.light.advertising else None

    modules = {
        "bleak": {"BleakClient": FakeClient},
        "bleak.backends": {},
        "bleak.backends.device": {"BLEDevice": object},
        "habluetooth": {"get_manager": lambda: manager},
        "bleak.exc": {
            "BleakError": BleakError,
            "BleakCharacteristicNotFoundError": BleakCharacteristicNotFoundError,
        },
        "bleak_retry_connector": {
            "BLEAK_RETRY_EXCEPTIONS": (
                AttributeError, BleakError, EOFError, BrokenPipeError, TimeoutError,
            ),
            "BleakClientWithServiceCache": FakeClient,
            "close_stale_connections_by_address": close_stale_connections_by_address,
            "establish_connection": establish_connection,
        },
        "homeassistant": {},
        "homeassistant.components": {},
        "homeassistant.components.bluetooth": {
            "async_ble_device_from_address": ble_device_from_address,
        },
        "homeassistant.core": {"HomeAssistant": object},
        "homeassistant.util": {"dt": types.SimpleNamespace()},
    }
    for name, attrs in modules.items():
        module = types.ModuleType(name)
        module.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.delitem(sys.modules, "onf_light.ble_client", raising=False)
    module = importlib.import_module("onf_light.ble_client")
    for name, value in {
        "CONNECT_TIMEOUT": 0.3,
        "GATT_TIMEOUT": 0.1,
        "DISCONNECT_TIMEOUT": 0.1,
        "DEVICE_APPEAR_TIMEOUT": 0.1,
        "DEVICE_APPEAR_CHECK_INTERVAL": 0.01,
        "BLE_RESPONSE_TIMEOUT": 0.05,
        "CONN_TIMING_DELAY": 0.03,
    }.items():
        monkeypatch.setattr(module, name, value, raising=False)

    def run(scenario):
        """Run scenario(client, light); fail instead of hanging forever."""

        async def main():
            state.light = FakeLight()
            client = module.ONFLightBLEClient(None, ADDRESS, idle_disconnect_seconds=-1)
            async with asyncio.timeout(3):
                await scenario(client, state.light)

        asyncio.run(main())

    run.module = module
    run.bluetooth = state
    yield run
    sys.modules.pop("onf_light.ble_client", None)


def test_reads_state_and_reuses_the_connection(ble):
    async def scenario(client, light):
        assert await client.get_state() == (50, 40)
        assert await client.get_state() == (50, 40)
        assert light.connects == 1
        await client.disconnect()
        assert light.advertising
        assert light.open_sockets == 0

    ble(scenario)


@pytest.mark.parametrize("step", ["connect", "start_notify"])
def test_cancelling_a_command_while_connecting_keeps_track_of_the_link(ble, step):
    """Moving a slider cancels the previous command; that must not orphan a link."""

    async def scenario(client, light):
        light.slow.add(step)
        command = asyncio.create_task(client.set_brightness(10))
        await light.entered.wait()
        command.cancel()
        with pytest.raises(asyncio.CancelledError):
            await command
        assert light.linked == client.is_connected
        assert await client.get_state() == (50, 40)
        assert light.connects == 1

    ble(scenario)


def test_cancelling_a_command_while_disconnecting_still_disconnects(ble):
    async def scenario(client, light):
        await client.get_state()
        light.slow.update({"stop_notify", "disconnect"})
        light.replies_to_skip = 10
        command = asyncio.create_task(client.set_brightness(10))
        await light.entered.wait()
        command.cancel()
        with pytest.raises(asyncio.CancelledError):
            await command
        assert light.advertising
        assert light.open_sockets == 0

    ble(scenario)


def test_one_missed_reply_does_not_drop_the_connection(ble):
    async def scenario(client, light):
        await client.get_state()
        light.replies_to_skip = 1
        assert await client.get_state() == (50, 40)
        assert (light.connects, light.disconnects) == (1, 0)

    ble(scenario)


def test_reconnects_when_the_light_stays_silent(ble):
    async def scenario(client, light):
        await client.get_state()
        light.replies_to_skip = 2
        assert await client.get_state() == (50, 40)
        assert light.connects == 2

    ble(scenario)


def test_late_reply_is_not_taken_for_the_reply_to_the_next_command(ble):
    async def scenario(client, light):
        # The first reply arrives after its timeout and answers the retry. The
        # reply to the retry then arrives while the next command is waiting.
        ble.module.BLE_RESPONSE_TIMEOUT = 0.2
        light.reply_delays = [0.3, 0.2, 0.15]
        assert await client.get_state() == (50, 40)
        assert await client.get_firmware_version() == "R09A"

    ble(scenario)


def test_reply_that_is_not_a_state_is_ignored_by_a_state_read(ble):
    async def scenario(client, light):
        light.unexpected.append(b"R09A")
        light.reply_delays = [0.01]
        assert await client.get_state() == (50, 40)
        assert light.connects == 1

    ble(scenario)


def test_missed_reply_to_a_command_reconnects_before_the_retry(ble):
    """Any notification counts as its reply, so no late one may be around."""

    async def scenario(client, light):
        await client.get_state()
        light.replies_to_skip = 1
        assert await client.set_brightness(10)
        assert light.connects == 2

    ble(scenario)


def test_command_after_a_missed_reply_reconnects_until_the_reply_is_given_up(ble):
    async def scenario(client, light):
        light.replies_to_skip = 1
        assert await client.get_state() == (50, 40)  # Retried on the same link.
        assert await client.set_brightness(10)
        assert light.connects == 2  # The missed reply could still arrive.

        ble.module.LATE_REPLY_WINDOW = 0.02
        light.replies_to_skip = 1
        assert await client.get_state() == (50, 40)
        await asyncio.sleep(0.03)
        assert await client.set_brightness(10)
        assert light.connects == 2  # By now it counts as lost.

    ble(scenario)


@pytest.mark.parametrize("step", ["connect", "start_notify", "write"])
def test_recovers_from_a_bluetooth_call_that_never_returns(ble, step):
    async def scenario(client, light):
        light.hang.add(step)
        assert await client.get_state() is None
        light.hang.clear()
        assert await client.get_state() == (50, 40)

    ble(scenario)


def test_recovers_from_a_disconnect_that_never_returns(ble):
    """BlueZ keeps the link, so the light is invisible until we release it."""

    async def scenario(client, light):
        await client.get_state()
        light.hang.add("disconnect")
        await client.disconnect()
        assert not light.advertising
        light.hang.clear()
        assert await client.get_state() == (50, 40)

    ble(scenario)


def test_releases_a_link_left_over_from_before_a_restart(ble):
    async def scenario(client, light):
        light.linked = True
        assert await client.get_state() == (50, 40)

    ble(scenario)


@pytest.mark.parametrize("error", [EOFError(), AttributeError("bus is None"), BleakError("x")])
def test_recovers_when_a_write_fails(ble, error):
    async def scenario(client, light):
        await client.get_state()
        light.write_errors.append(error)
        assert await client.get_state() == (50, 40)
        assert light.connects == 2

    ble(scenario)


def test_repeated_drops_do_not_pile_up_sockets(ble):
    async def scenario(client, light):
        for _ in range(5):
            assert await client.get_state() == (50, 40)
            light.drop()
            assert not client.is_connected
        await asyncio.sleep(0.01)
        assert light.open_sockets == 0

    ble(scenario)


def test_wrong_service_cache_is_cleared(ble):
    async def scenario(client, light):
        light.notify_errors.append(BleakCharacteristicNotFoundError("6e400003"))
        assert await client.get_state() is None
        assert light.cache_cleared == 1
        assert light.open_sockets == 0
        assert await client.get_state() == (50, 40)

    ble(scenario)


def test_waits_for_the_light_to_advertise_again(ble):
    async def scenario(client, light):
        light.powered = False
        asyncio.get_running_loop().call_later(0.03, setattr, light, "powered", True)
        assert await client.get_state() == (50, 40)

    ble(scenario)


def test_stop_aborts_a_connection_attempt_and_stays_stopped(ble):
    async def scenario(client, light):
        light.hang.add("connect")
        command = asyncio.create_task(client.get_state())
        await light.entered.wait()
        async with asyncio.timeout(0.05):
            await client.stop()
        assert await command is None
        light.hang.clear()
        assert await client.get_state() is None
        assert light.connects == 0

    ble(scenario)


def test_disconnect_does_not_wait_for_commands_that_are_queued(ble):
    async def scenario(client, light):
        light.hang.add("connect")
        first = asyncio.create_task(client.get_state())
        await light.entered.wait()
        queued = asyncio.create_task(client.get_firmware_version())
        await asyncio.sleep(0)  # Let it queue up behind the first command.
        async with asyncio.timeout(0.05):
            await client.disconnect()
        assert await first is None
        assert await queued is None
        assert light.connects == 0

    ble(scenario)


def test_overlapping_disconnects_during_a_connect_do_not_leave_a_link_open(ble):
    async def scenario(client, light):
        light.slow.update({"start_notify", "disconnect"})
        command = asyncio.create_task(client.get_state())
        await light.entered.wait()
        light.entered.clear()
        first = asyncio.create_task(client.disconnect())
        await light.entered.wait()  # The aborted connect is closing its link.
        await client.stop()
        await first
        assert await command is None
        assert not light.linked
        assert light.open_sockets == 0

    ble(scenario)


PHONE_TIMING = (24, 40, 0, 500)  # 30-50 ms interval, no latency, 5 s timeout


def test_asks_for_the_timing_of_a_phone_after_every_connect(ble):
    """With Home Assistant's fast timing the lights hang up after 95 seconds."""

    async def scenario(client, light):
        assert await client.get_state() == (50, 40)
        assert light.timing == []  # Home Assistant's own change comes first.
        await asyncio.sleep(0.1)
        assert light.timing == [PHONE_TIMING]
        light.drop()
        assert await client.get_state() == (50, 40)
        await asyncio.sleep(0.1)
        assert light.timing == [PHONE_TIMING, PHONE_TIMING]
        assert light.connects == 2

    ble(scenario)


@pytest.mark.parametrize("ending", ["disconnect", "drop"])
def test_does_not_ask_for_timing_on_a_connection_that_has_ended(ble, ending):
    async def scenario(client, light):
        assert await client.get_state() == (50, 40)
        if ending == "drop":
            light.drop()
        else:
            await client.disconnect()
        await asyncio.sleep(0.1)
        assert light.timing == []

    ble(scenario)


@pytest.mark.parametrize("problem", ["error", "hang"])
def test_connection_is_kept_when_the_timing_request_fails(ble, problem):
    async def scenario(client, light):
        if problem == "hang":
            light.hang.add("timing")
        else:
            light.timing_errors.append(BleakError("not supported"))
        assert await client.get_state() == (50, 40)
        await asyncio.sleep(0.2)  # Past the delay and the timeout of the request.
        assert await client.get_state() == (50, 40)
        assert (light.connects, light.disconnects) == (1, 0)

    ble(scenario)


def test_works_on_a_home_assistant_that_cannot_set_the_timing(ble, monkeypatch):
    """Older versions have no set_connection_params."""
    monkeypatch.delattr(FakeClient, "set_connection_params")

    async def scenario(client, light):
        assert await client.get_state() == (50, 40)
        await asyncio.sleep(0.1)
        assert await client.get_state() == (50, 40)
        assert light.connects == 1

    ble(scenario)


def test_does_not_ask_for_timing_without_bluetooth_management(ble):
    """Home Assistant would log a warning for every request."""
    ble.bluetooth.management = None

    async def scenario(client, light):
        assert await client.get_state() == (50, 40)
        await asyncio.sleep(0.1)
        assert light.timing == []

    ble(scenario)


def test_unreachable_light_is_logged_as_a_warning_once(ble, caplog):
    async def scenario(client, light):
        light.powered = False
        for _ in range(3):
            assert await client.get_state() is None
        light.powered = True
        assert await client.get_state() == (50, 40)

    with caplog.at_level(logging.INFO, logger="onf_light.ble_client"):
        ble(scenario)
    assert [r.levelname for r in caplog.records] == ["WARNING", "INFO"]
    assert "not advertising" in caplog.records[0].getMessage()
