"""BLE client for communicating with ONF Light devices.

Uses a hybrid connection pattern: keeps the BLE connection alive while actively
controlling the light, then auto-disconnects after an idle timeout. This gives
fast command throughput (like the app) without holding stale connections forever.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

from bleak import BleakClient
from bleak.backends.device import BLEDevice
from bleak.exc import BleakCharacteristicNotFoundError, BleakError
from bleak_retry_connector import (
    BLEAK_RETRY_EXCEPTIONS,
    BleakClientWithServiceCache,
    close_stale_connections_by_address,
    establish_connection,
)
from homeassistant.components.bluetooth import async_ble_device_from_address
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import (
    BLE_RESPONSE_TIMEOUT,
    CHAR_NOTIFY_UUID,
    CHAR_WRITE_UUID,
    COMMAND_RETRIES,
    CONN_LATENCY,
    CONN_MAX_INTERVAL,
    CONN_MIN_INTERVAL,
    CONN_SUPERVISION_TIMEOUT,
    CONN_TIMING_DELAY,
    CONNECT_MAX_ATTEMPTS,
    CONNECT_TIMEOUT,
    DEVICE_APPEAR_CHECK_INTERVAL,
    DEVICE_APPEAR_TIMEOUT,
    DISCONNECT_TIMEOUT,
    GATT_TIMEOUT,
    IDLE_DISCONNECT_SECONDS,
    LATE_REPLY_WINDOW,
)

_LOGGER = logging.getLogger(__name__)

# BLEAK_RETRY_EXCEPTIONS also covers the errors bleak raises when the D-Bus
# socket dies under it (EOFError, AttributeError). Missing one would leave a dead
# client in place, and every later command would fail the same way.
_BLE_ERRORS = (*BLEAK_RETRY_EXCEPTIONS, OSError)


class _ConnectionFailedError(Exception):
    """Raised when no connection could be made (establish_connection already retried)."""


class ONFLightBLEClient:
    """BLE client for ONF Light with idle-timeout managed connection."""

    def __init__(
        self,
        hass: HomeAssistant,
        address: str,
        idle_disconnect_seconds: float = IDLE_DISCONNECT_SECONDS,
    ) -> None:
        """Initialize the BLE client."""
        self._hass = hass
        self._address = address
        self._idle_disconnect_seconds: float = idle_disconnect_seconds
        self._lock = asyncio.Lock()
        self._client: BleakClient | None = None
        self._connect_task: asyncio.Task[BleakClient] | None = None
        self._connect_aborted = False
        self._cleanup_tasks: set[asyncio.Task[None]] = set()
        self._disconnects_pending = 0
        self._stopped = False
        self._failure_logged = False
        self._connected_at: float = 0.0
        self._last_activity: float = 0.0
        self._idle_disconnect_task: asyncio.Task | None = None
        self._timing_task: asyncio.Task[None] | None = None
        self._response_event = asyncio.Event()
        self._response_data: bytes = b""
        self._reply_parser: Callable[[bytes], object | None] | None = None
        self._late_reply_until: float = 0.0
        self._connection_callbacks: list[Callable[[], None]] = []

    @property
    def is_connected(self) -> bool:
        """Return True when a BLE connection is currently open."""
        return self._client is not None and self._client.is_connected

    def register_connection_callback(self, callback: Callable[[], None]) -> None:
        """Register a callback invoked whenever the BLE connection state changes."""
        self._connection_callbacks.append(callback)

    def unregister_connection_callback(self, callback: Callable[[], None]) -> None:
        """Remove a previously registered connection state callback."""
        try:
            self._connection_callbacks.remove(callback)
        except ValueError:
            pass

    def _fire_connection_callbacks(self) -> None:
        """Notify all registered listeners that the connection state has changed."""
        for cb in self._connection_callbacks:
            cb()

    def set_idle_disconnect_seconds(self, seconds: float) -> None:
        """Update the idle-disconnect timeout. -1 disables automatic disconnect."""
        self._idle_disconnect_seconds = seconds
        self._cancel_idle_task()
        if seconds >= 0 and self._client is not None and self._client.is_connected:
            self._schedule_idle_disconnect()

    def _get_ble_device(self) -> BLEDevice | None:
        """Get the BLEDevice from HA's Bluetooth manager."""
        return async_ble_device_from_address(
            self._hass, self._address, connectable=True
        )

    def _notification_handler(self, _sender: int, data: bytearray) -> None:
        """Handle BLE notification responses."""
        _LOGGER.debug("Received notification: %s", data)
        reply = bytes(data)
        if self._reply_parser is not None and self._reply_parser(reply) is None:
            # For example a late reply to an earlier command.
            _LOGGER.warning(
                "Ignoring unexpected reply from %s: %s", self._address, reply
            )
            return
        self._response_data = reply
        self._response_event.set()

    @staticmethod
    def _clamp_0_100(value: int) -> int:
        """Clamp protocol integer values to the valid range."""
        return max(0, min(100, value))

    @staticmethod
    def _decode_ascii_response(response: bytes) -> str:
        """Decode response payload and normalize trailing markers."""
        return response.decode("ascii").strip().rstrip("\x00")

    def _parse_state_response(self, response: bytes) -> tuple[int, int] | None:
        """Parse an lx? response into brightness and CCT, or None if it isn't one."""
        try:
            parts = self._decode_ascii_response(response).split("%")
            return (int(parts[0]), int(parts[1]))
        except (ValueError, IndexError, UnicodeDecodeError):
            return None

    def _parse_brightness_response(self, response: bytes) -> int | None:
        """Parse an lv? response into brightness, or None if it isn't one."""
        try:
            return int(self._decode_ascii_response(response).replace("%", ""))
        except (ValueError, UnicodeDecodeError):
            return None

    @staticmethod
    async def _finish[T](task: asyncio.Task[T]) -> T:
        """Wait for a connect or disconnect to end, even if we are cancelled.

        A new slider value cancels the command before it. If that cancelled a
        connect or disconnect halfway, the link would stay open in BlueZ with
        nobody owning it: the light then stops advertising and can't be found
        again. The caller keeps the lock while waiting, so the next command
        sees a settled connection. The tasks passed in have their own timeouts.
        """
        cancelled = False
        while not task.done():
            try:
                await asyncio.wait([task])
            except asyncio.CancelledError:
                cancelled = True
        if cancelled:
            if not task.cancelled():
                task.exception()  # Mark as retrieved; nobody is left to handle it.
            raise asyncio.CancelledError
        if task.cancelled():
            raise BleakError("aborted")
        return task.result()

    async def _release_stale_link(self) -> None:
        """Drop a link to the light that BlueZ still holds on any adapter.

        Only call this while we have no client of our own. BlueZ keeps a link
        after a failed disconnect or a Home Assistant crash, and a connected
        light doesn't advertise. Does nothing for ESPHome Bluetooth proxies.
        """
        try:
            async with asyncio.timeout(DISCONNECT_TIMEOUT):
                await close_stale_connections_by_address(self._address)
        except Exception as err:  # noqa: BLE001 - best effort, connecting may still work
            _LOGGER.debug(
                "Could not release stale links to %s: %r", self._address, err
            )

    async def _find_ble_device(self) -> BLEDevice:
        """Return the light's BLEDevice, waiting briefly for it to advertise.

        A light needs a moment to start advertising again after a disconnect.
        """
        deadline = time.monotonic() + DEVICE_APPEAR_TIMEOUT
        while (ble_device := self._get_ble_device()) is None:
            if time.monotonic() >= deadline:
                raise BleakError(
                    "not advertising (it may be off, out of range, or connected "
                    "to another device such as the ONF Link app)"
                )
            await asyncio.sleep(DEVICE_APPEAR_CHECK_INTERVAL)
        return ble_device

    async def _connect(self) -> BleakClient:
        """Open a new connection and subscribe to notifications."""
        if self._cleanup_tasks:
            # A late disconnect of the old client must not hit the new link.
            await asyncio.wait(self._cleanup_tasks)
        await self._release_stale_link()
        ble_device = await self._find_ble_device()

        _LOGGER.debug("Connecting to %s", self._address)
        client: BleakClient | None = None
        try:
            async with asyncio.timeout(CONNECT_TIMEOUT):
                client = await establish_connection(
                    BleakClientWithServiceCache,
                    ble_device,
                    self._address,
                    disconnected_callback=self._on_disconnected,
                    max_attempts=CONNECT_MAX_ATTEMPTS,
                )
            async with asyncio.timeout(GATT_TIMEOUT):
                await client.start_notify(
                    CHAR_NOTIFY_UUID, self._notification_handler
                )
            if not client.is_connected:
                raise BleakError("disconnected during setup")
        except BaseException as err:
            # Includes CancelledError: never leak a live link that we didn't store.
            if client is not None:
                if isinstance(err, BleakCharacteristicNotFoundError):
                    # The cached service list is wrong; without this every
                    # reconnect would load the same bad cache.
                    await self._clear_service_cache(client)
                await self._close_client(client)
            raise
        return client

    async def _clear_service_cache(self, client: BleakClientWithServiceCache) -> None:
        """Forget the cached GATT services so the next connect reads them again."""
        try:
            async with asyncio.timeout(GATT_TIMEOUT):
                await client.clear_cache()
        except Exception as err:  # noqa: BLE001 - best effort cleanup
            _LOGGER.debug("Could not clear cache of %s: %r", self._address, err)

    async def _close_client(self, client: BleakClient) -> None:
        """Close a client. Never raises (except on cancellation) and never hangs.

        Also needed after the light dropped the link by itself: bleak only closes
        the client's D-Bus socket in disconnect().
        """
        try:
            async with asyncio.timeout(DISCONNECT_TIMEOUT):
                await client.disconnect()
        except Exception as err:  # noqa: BLE001 - the next connect releases the link
            _LOGGER.debug("Error disconnecting from %s: %r", self._address, err)

    async def _ensure_connected(self) -> BleakClient:
        """Get or create an active BLE connection. Callers must hold the lock."""
        self._raise_if_closing()
        if self._client is not None and self._client.is_connected:
            self._last_activity = time.monotonic()
            return self._client

        # Clean up dead client
        await self._do_disconnect()

        self._raise_if_closing()
        self._connect_aborted = False
        self._connect_task = asyncio.create_task(self._connect_and_store())
        try:
            return await self._finish(self._connect_task)
        finally:
            self._connect_task = None

    def _raise_if_closing(self) -> None:
        """Fail a command at once while a disconnect waits for the lock.

        A command that queued up first would otherwise start a new connection
        attempt and keep the disconnect waiting for it.
        """
        if self._stopped or self._disconnects_pending:
            raise BleakError("disconnecting")

    async def _connect_and_store(self) -> BleakClient:
        """Connect and make the new client the active one."""
        client = await self._connect()
        self._client = client
        self._connected_at = self._last_activity = time.monotonic()
        self._late_reply_until = 0.0
        if self._failure_logged:
            self._failure_logged = False
            _LOGGER.info("Reconnected to %s", self._address)
        else:
            _LOGGER.debug("Connected to %s", self._address)

        # Start idle-disconnect watchdog
        self._schedule_idle_disconnect()
        self._schedule_timing_request(client)
        self._fire_connection_callbacks()

        return client

    def _schedule_timing_request(self, client: BleakClient) -> None:
        """Ask for the connection timing of a phone, shortly after connecting."""
        self._cancel_timing_task()
        set_params = getattr(client, "set_connection_params", None)
        if set_params is None or not self._timing_can_be_set():
            return
        self._timing_task = asyncio.create_task(
            self._request_timing(client, set_params)
        )

    @staticmethod
    def _timing_can_be_set() -> bool:
        """Return False where Home Assistant can't change the timing on its adapters.

        That is a container without the NET_ADMIN and NET_RAW capabilities.
        Home Assistant doesn't apply its own fast timing there either, and it
        would log a warning for every request.
        """
        try:
            from habluetooth import get_manager  # noqa: PLC0415

            return get_manager().get_bluez_mgmt_ctl() is not None
        except Exception:  # noqa: BLE001 - an unknown Home Assistant version: just ask
            return True

    async def _request_timing(
        self,
        client: BleakClient,
        set_params: Callable[[int, int, int, int], Awaitable[None]],
    ) -> None:
        """Switch the connection to the timing a phone uses. Never raises.

        Home Assistant opens connections on local adapters with a 7.5 ms
        interval and then sets 8.75-11.25 ms. When a light then asks for a
        slower interval, Linux refuses, because the request is above the
        interval the connection started with. MIST O+ YW lights were seen to
        hang up 95 s after every connect, which is what Nordic-based firmware
        does after three refusals. With the timing of a phone the light has
        nothing to ask for.

        The wait lets Home Assistant's own change finish; a controller can
        refuse a second change that arrives while the first is still running.
        """
        await asyncio.sleep(CONN_TIMING_DELAY)
        if client is not self._client or not client.is_connected:
            return
        try:
            async with asyncio.timeout(GATT_TIMEOUT):
                await set_params(
                    CONN_MIN_INTERVAL,
                    CONN_MAX_INTERVAL,
                    CONN_LATENCY,
                    CONN_SUPERVISION_TIMEOUT,
                )
        except Exception as err:  # noqa: BLE001 - the connection works without it
            _LOGGER.debug(
                "Could not set the connection timing of %s: %r", self._address, err
            )
        else:
            _LOGGER.debug(
                "Asked for a %g-%g ms connection interval for %s",
                CONN_MIN_INTERVAL * 1.25,
                CONN_MAX_INTERVAL * 1.25,
                self._address,
            )

    def _cancel_timing_task(self) -> None:
        """Drop a timing request that hasn't been sent yet."""
        task = self._timing_task
        self._timing_task = None
        if task is not None:
            task.cancel()

    def _on_disconnected(self, client: BleakClient) -> None:
        """Handle a disconnect reported by the BLE stack (e.g. light went out of range)."""
        if client is not self._client:
            # Our own _do_disconnect already cleared the reference.
            return
        _LOGGER.debug(
            "%s dropped the connection after %.0f s (last activity %.0f s ago)",
            self._address,
            time.monotonic() - self._connected_at,
            time.monotonic() - self._last_activity,
        )
        self._client = None
        self._cancel_idle_task()
        self._cancel_timing_task()
        # Release the D-Bus socket; repeated drops would otherwise pile them up.
        task = asyncio.create_task(self._close_client(client))
        self._cleanup_tasks.add(task)
        task.add_done_callback(self._cleanup_tasks.discard)
        self._fire_connection_callbacks()

    def _cancel_idle_task(self) -> None:
        """Cancel the idle watchdog, unless it is the task calling us.

        The watchdog itself calls _do_disconnect(); cancelling the running task
        would abort that disconnect at its first await and leak the connection.
        """
        task = self._idle_disconnect_task
        self._idle_disconnect_task = None
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    def _schedule_idle_disconnect(self) -> None:
        """Schedule or reschedule the idle disconnect timer (no-op when disabled)."""
        self._cancel_idle_task()
        if self._idle_disconnect_seconds < 0:
            return
        self._idle_disconnect_task = asyncio.create_task(
            self._idle_disconnect_loop()
        )

    async def _idle_disconnect_loop(self) -> None:
        """Disconnect once the connection has been idle for the configured time."""
        while True:
            if self._idle_disconnect_seconds < 0:
                return
            remaining = (
                self._last_activity + self._idle_disconnect_seconds - time.monotonic()
            )
            if remaining > 0:
                await asyncio.sleep(remaining)
                continue
            # Take the lock so we never tear down a command that is in flight.
            async with self._lock:
                if self._client is None or not self._client.is_connected:
                    return
                if (
                    time.monotonic() - self._last_activity
                    < self._idle_disconnect_seconds
                ):
                    continue  # A command ran while we waited for the lock.
                _LOGGER.debug(
                    "Idle timeout reached for %s, disconnecting", self._address
                )
                await self._do_disconnect()
                return

    async def _do_disconnect(self) -> None:
        """Disconnect and clean up. Callers must hold the lock (or be tearing down)."""
        client = self._client
        self._client = None
        self._cancel_idle_task()
        self._cancel_timing_task()
        if client is None:
            return
        try:
            await self._finish(asyncio.create_task(self._close_client(client)))
        finally:
            self._fire_connection_callbacks()

    async def disconnect(self) -> None:
        """Public disconnect.

        Aborts a connection attempt that is in progress, and fails the commands
        that are already waiting for the lock.
        """
        self._disconnects_pending += 1
        try:
            if self._connect_task is not None and not self._connect_aborted:
                # Only once: a second cancel would hit the cleanup that the
                # first one started, and leave the link open.
                self._connect_aborted = True
                self._connect_task.cancel()
            async with self._lock:
                await self._do_disconnect()
        finally:
            self._disconnects_pending -= 1

    async def stop(self) -> None:
        """Disconnect for good; later commands fail instead of reconnecting."""
        self._stopped = True
        await self.disconnect()

    def _log_failure(self, message: str, *args: object) -> None:
        """Log the first failure as a warning and repeats as debug.

        Retries keep running, so an unplugged light would otherwise fill the log. Reset once a connection succeeds.
        """
        level = logging.DEBUG if self._failure_logged else logging.WARNING
        self._failure_logged = True
        _LOGGER.log(level, message, *args)

    async def _send_command(
        self,
        data: bytes,
        wait_response: bool = False,
        parser: Callable[[bytes], object | None] | None = None,
    ) -> bytes | None:
        """Send a command over the managed connection.

        With a parser, only a notification that it can parse counts as the reply.
        """
        async with self._lock:
            try:
                if (
                    wait_response
                    and parser is None
                    and time.monotonic() < self._late_reply_until
                ):
                    # A reply to an earlier command is overdue and may still
                    # arrive. Nothing tells it apart from the reply to this
                    # command, so start on a fresh connection.
                    await self._do_disconnect()
                client = await self._ensure_connected()
            except _BLE_ERRORS as err:
                reason = str(err) or type(err).__name__
                if self._stopped or self._disconnects_pending:
                    _LOGGER.debug(
                        "Not sending %s to %s: %s", data, self._address, reason
                    )
                else:
                    self._log_failure(
                        "Failed to connect to %s: %s", self._address, reason
                    )
                raise _ConnectionFailedError from err

            self._reply_parser = parser
            self._response_event.clear()
            self._response_data = b""
            try:
                _LOGGER.debug("Sending command to %s: %s", self._address, data)
                try:
                    async with asyncio.timeout(GATT_TIMEOUT):
                        await client.write_gatt_char(CHAR_WRITE_UUID, data)
                except _BLE_ERRORS as err:
                    _LOGGER.warning(
                        "Failed to write to %s: %s",
                        self._address,
                        str(err) or type(err).__name__,
                    )
                    await self._do_disconnect()
                    return None

                self._last_activity = time.monotonic()
                if not wait_response:
                    return b""
                try:
                    await asyncio.wait_for(
                        self._response_event.wait(), timeout=BLE_RESPONSE_TIMEOUT
                    )
                except TimeoutError:
                    _LOGGER.warning(
                        "Timeout waiting for response from %s", self._address
                    )
                    # If the connection is kept, this reply may still turn up.
                    self._late_reply_until = time.monotonic() + LATE_REPLY_WINDOW
                    return None
                self._last_activity = time.monotonic()
                return self._response_data
            finally:
                self._reply_parser = None

    async def _send_with_retry(
        self,
        data: bytes,
        wait_response: bool = False,
        parser: Callable[[bytes], object | None] | None = None,
    ) -> bytes | None:
        """Send command with retries, reconnecting on failure.

        One missed reply to a command with a parser is retried on the same
        connection: reconnecting is slow and can fail, so it is only worth it
        once the light stays silent. Without a parser, a late reply could be
        taken for the reply to the retry, so _send_command reconnects first.
        (After a failed write it has already dropped the connection.)

        Connection failures are not retried here: establish_connection has
        already retried with backoff, and stacking retries would make a call
        to an unreachable light hang for minutes.
        """
        for attempt in range(1, COMMAND_RETRIES + 1):
            try:
                result = await self._send_command(data, wait_response, parser)
            except _ConnectionFailedError:
                return None
            if result is not None:
                return result
            _LOGGER.debug(
                "Retry %d/%d for %s", attempt, COMMAND_RETRIES, self._address
            )
            if attempt > 1:
                # Still no reply: force a fresh connection for the next try.
                async with self._lock:
                    await self._do_disconnect()
        return None

    async def get_state(self) -> tuple[int, int] | None:
        """Get current brightness and CCT from the device.

        Returns:
            Tuple of (brightness 0-100, cct_internal 0-100) or None on failure.
        """
        response = await self._send_with_retry(
            b"lx?", wait_response=True, parser=self._parse_state_response
        )
        if response is None:
            return None
        return self._parse_state_response(response)

    async def get_brightness_state(self) -> int | None:
        """Get current brightness from a brightness-only device."""
        response = await self._send_with_retry(
            b"lv?", wait_response=True, parser=self._parse_brightness_response
        )
        if response is None:
            return None
        return self._parse_brightness_response(response)

    async def set_brightness_cct(self, brightness: int, cct_internal: int) -> bool:
        """Set brightness and CCT.

        Args:
            brightness: 0-100 percentage.
            cct_internal: 0-100 internal CCT value.

        Returns:
            True on success.
        """
        brightness = self._clamp_0_100(brightness)
        cct_internal = self._clamp_0_100(cct_internal)
        command = f"lx={brightness:03d},{cct_internal:03d}".encode("ascii")
        result = await self._send_with_retry(command, wait_response=True)
        return result is not None

    async def set_brightness(self, brightness: int) -> bool:
        """Set brightness only (0-100)."""
        brightness = self._clamp_0_100(brightness)
        command = f"lv={brightness:03d}".encode("ascii")
        result = await self._send_with_retry(command, wait_response=True)
        return result is not None

    async def get_firmware_version(self) -> str | None:
        """Get the firmware version."""
        response = await self._send_with_retry(b"rv?", wait_response=True)
        if response:
            try:
                return self._decode_ascii_response(response)
            except UnicodeDecodeError:
                pass
        return None

    async def _send_acknowledged(self, payload: bytes) -> bool:
        """Send a binary command and wait for the light's acknowledgement.

        The official app sends the next clock or timer command only after the
        light's notification for the previous one arrives. Waiting here also
        stops a late acknowledgement from being mistaken for the reply to the
        next query (e.g. an lx? poll).
        """
        response = await self._send_with_retry(payload, wait_response=True)
        if response is None:
            return False
        if response[:1] != payload[:1]:
            _LOGGER.debug(
                "Unexpected acknowledgement from %s for 0x%02X: %s",
                self._address,
                payload[0],
                response.hex(),
            )
        return True

    async def sync_time(self) -> bool:
        """Sync the device's internal RTC to the current local time.

        Binary command A0: matches BLEManager.setTime() in the official app,
        which sends it after every connect. Month is 0-indexed per Java
        Calendar.MONTH convention. 0x5A is a fixed terminator byte (not a
        computed checksum).
        """
        # HA's configured time zone, not the OS one (often UTC in containers).
        now = dt_util.now()
        year = now.year
        payload = bytes([
            0xA0,
            (year >> 8) & 0xFF,
            year & 0xFF,
            now.month - 1,  # 0-indexed (January = 0)
            now.day,
            now.hour,
            now.minute,
            now.second,
            0x5A,
        ])
        return await self._send_acknowledged(payload)

    # ── Timer protocol ───────────────────────────────────────────────────────
    #
    # ONF Link 2.5.1 uses the same per-slot time command (B1-B5) for every model,
    # followed by one A2 (brightness-only models) or A3 (CCT models) command with
    # the levels for all five slots. The older A1 "chained durations" command
    # (BLEManager.saveTimerTime) is no longer called by the app.

    async def set_timer_slot_time(
        self,
        slot: int,
        start_hour: int,
        start_minute: int,
        end_hour: int,
        end_minute: int,
    ) -> bool:
        """Send the start/end time for one timer slot (B0+slot protocol).

        Matches BLEManager.saveTimerTimeB() for a slot that holds a timer.
        CRC = (cmd + 2 + startH + startM + endH + endM) % 256
        """
        cmd = 0xB0 + slot
        crc = (cmd + 2 + start_hour + start_minute + end_hour + end_minute) % 256
        payload = bytes([cmd, 0x01, 0x01, start_hour, start_minute, end_hour, end_minute, crc])
        return await self._send_acknowledged(payload)

    async def clear_timer_slot(self, slot: int) -> bool:
        """Mark one timer slot inactive on the device.

        Matches BLEManager.saveTimerTimeB() for a slot past the end of the list.
        CRC = (cmd + 1) % 256
        """
        cmd = 0xB0 + slot
        crc = (cmd + 1) % 256
        payload = bytes([cmd, 0x01, 0x00, 0x00, 0x00, 0x00, 0x00, crc])
        return await self._send_acknowledged(payload)

    async def set_timers_cct_brightness(
        self,
        cct_values: list[int],
        br_values: list[int],
    ) -> bool:
        """Send CCT and brightness for all 5 timer slots (A3, CCT models).

        Matches BLEManager.saveTimerBrightnessB().
        cct_values: 0-100 device units (pre-converted from Kelvin by caller).
        br_values:  0-100 percent.
        CRC = (0xA3 + 2 + sum_of_all_10_values) % 256
        """
        crc = (0xA3 + 2 + sum(cct_values) + sum(br_values)) % 256
        payload = bytes([0xA3, 0x01, 0x01] + cct_values + br_values + [crc])
        return await self._send_acknowledged(payload)

    async def set_timers_brightness(self, br_values: list[int]) -> bool:
        """Send brightness for all 5 timer slots (A2, brightness-only models).

        Matches BLEManager.saveTimerBrightness().
        br_values: 0-100 percent, one per slot.
        CRC = (0xA2 + 2 + sum_of_brightness_values) % 256
        """
        crc = (0xA2 + 2 + sum(br_values)) % 256
        payload = bytes([0xA2, 0x01, 0x01] + br_values + [crc])
        return await self._send_acknowledged(payload)
