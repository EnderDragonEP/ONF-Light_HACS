"""Config flow for ONF Light integration."""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import selector

from .const import (
    CONF_DEVICE_TYPE,
    CONF_IDLE_DISCONNECT,
    CONF_MODEL,
    CONF_POLL_INTERVAL,
    CONF_RECONNECT_INTERVAL,
    CONF_TIME_SYNC_INTERVAL,
    CONF_TIMERS,
    DEVICE_NAME_PREFIXES,
    DOMAIN,
    IDLE_DISCONNECT_SECONDS,
    MIN_RECONNECT_INTERVAL_SECONDS,
    RECONNECT_INTERVAL_SECONDS,
    TIME_SYNC_INTERVAL_MINUTES,
    UPDATE_INTERVAL_SECONDS,
    is_brightness_only,
    kelvin_range_for_type,
    resolve_device_type,
)
from .helpers import default_kelvin, normalize_timer_list, timers_from_form

_LOGGER = logging.getLogger(__name__)

# Connection Settings page: option key -> (default, minimum, maximum, unit)
CONNECTION_OPTIONS: dict[str, tuple[float, int, int, str]] = {
    CONF_POLL_INTERVAL: (UPDATE_INTERVAL_SECONDS, 0, 3600, "s"),
    CONF_IDLE_DISCONNECT: (IDLE_DISCONNECT_SECONDS, -1, 3600, "s"),
    CONF_RECONNECT_INTERVAL: (
        RECONNECT_INTERVAL_SECONDS,
        MIN_RECONNECT_INTERVAL_SECONDS,
        3600,
        "s",
    ),
    CONF_TIME_SYNC_INTERVAL: (TIME_SYNC_INTERVAL_MINUTES, 0, 10080, "min"),
}


def _with_seconds(time_str: str) -> str:
    """Return a stored HH:MM time as the HH:MM:SS the time selector uses."""
    return time_str + ":00" if len(time_str) == 5 else time_str


class ONFLightConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for ONF Light."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> "ONFLightOptionsFlowHandler":
        """Return the options flow handler (enables the gear icon in the UI)."""
        return ONFLightOptionsFlowHandler()

    def __init__(self) -> None:
        """Initialize the config flow."""
        self._discovery_info: BluetoothServiceInfoBleak | None = None
        self._discovered_devices: dict[str, BluetoothServiceInfoBleak] = {}

    @staticmethod
    def _device_name(discovery_info: BluetoothServiceInfoBleak) -> str:
        """Return user-facing device name."""
        return discovery_info.name or discovery_info.address

    @staticmethod
    def _is_supported_name(name: str) -> bool:
        """Return True if the Bluetooth name matches ONF device prefixes."""
        return any(name.startswith(prefix) for prefix in DEVICE_NAME_PREFIXES)

    def _entry_data(self, discovery_info: BluetoothServiceInfoBleak) -> dict[str, Any]:
        """Build config entry payload from discovery info."""
        name = self._device_name(discovery_info)
        return {
            CONF_ADDRESS: discovery_info.address,
            CONF_MODEL: name,
            CONF_DEVICE_TYPE: resolve_device_type(discovery_info.name),
        }

    async def _create_entry_for_discovery(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Create a config entry from a selected discovery."""
        await self.async_set_unique_id(
            discovery_info.address,
            raise_on_progress=False,
        )
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=self._device_name(discovery_info),
            data=self._entry_data(discovery_info),
        )

    def _refresh_discovered_devices(self) -> None:
        """Populate in-memory list with currently discoverable supported devices."""
        current_addresses = self._async_current_ids()
        for discovery_info in async_discovered_service_info(self.hass, False):
            if discovery_info.address in current_addresses:
                continue
            name = self._device_name(discovery_info)
            if not self._is_supported_name(name):
                continue
            self._discovered_devices[discovery_info.address] = discovery_info

    def _build_device_options(self) -> dict[str, str]:
        """Build selector labels for the user step."""
        return {
            addr: f"{self._device_name(info)} ({addr})"
            for addr, info in self._discovered_devices.items()
        }

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle the Bluetooth discovery step."""
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()

        name = self._device_name(discovery_info)
        if not self._is_supported_name(name):
            return self.async_abort(reason="not_supported")

        self._discovery_info = discovery_info
        self.context["title_placeholders"] = {"name": name}
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm the Bluetooth discovery."""
        assert self._discovery_info is not None
        if user_input is not None:
            return await self._create_entry_for_discovery(self._discovery_info)

        return self.async_show_form(
            step_id="confirm",
            description_placeholders={
                "name": self._device_name(self._discovery_info)
            },
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the user step to pick discovered device."""
        if user_input is not None:
            address = user_input[CONF_ADDRESS]
            discovery_info = self._discovered_devices.get(address)
            if discovery_info is None:
                return self.async_abort(reason="no_devices_found")
            return await self._create_entry_for_discovery(discovery_info)

        self._refresh_discovered_devices()

        if not self._discovered_devices:
            return self.async_abort(reason="no_devices_found")

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ADDRESS): vol.In(self._build_device_options())
                }
            ),
        )


class ONFLightOptionsFlowHandler(OptionsFlow):
    """Options flow behind the gear icon: a menu that leads to two pages."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user choose between the timer schedules and the connection settings."""
        return self.async_show_menu(
            step_id="init", menu_options=["timers", "connection"]
        )

    async def async_step_timers(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit the timer schedules and send them to the light."""
        device_type = self.config_entry.data.get(CONF_DEVICE_TYPE)
        if user_input is not None:
            timers = timers_from_form(user_input, device_type)
            self._send_timers_to_light(timers)
            return self._save({CONF_TIMERS: timers})

        return self.async_show_form(
            step_id="timers", data_schema=self._timers_schema(device_type)
        )

    async def async_step_connection(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit the connection settings. The timer schedule is left alone."""
        if user_input is not None:
            return self._save(
                {key: int(user_input[key]) for key in CONNECTION_OPTIONS}
            )

        return self.async_show_form(
            step_id="connection", data_schema=self._connection_schema()
        )

    def _save(self, changes: dict[str, Any]) -> ConfigFlowResult:
        """Store the changed options and keep all the others."""
        return self.async_create_entry(
            title="", data={**self.config_entry.options, **changes}
        )

    def _send_timers_to_light(self, timers: list[dict[str, Any]]) -> None:
        """Send the schedule in the background, so the dialog closes right away.

        The light may be slow or out of range; a failed push is retried when
        it is reachable again.
        """
        runtime_data = getattr(self.config_entry, "runtime_data", None)
        entity = runtime_data.entity if runtime_data is not None else None
        if entity is not None:
            self.config_entry.async_create_background_task(
                self.hass,
                entity.async_send_timers_to_device(timers),
                f"{DOMAIN} options timer push",
            )

    def _connection_schema(self) -> vol.Schema:
        """Build the Connection Settings page."""
        options = self.config_entry.options
        return vol.Schema(
            {
                vol.Optional(key, default=options.get(key, default)): (
                    selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=minimum,
                            max=maximum,
                            unit_of_measurement=unit,
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    )
                )
                for key, (default, minimum, maximum, unit) in CONNECTION_OPTIONS.items()
            }
        )

    def _timers_schema(self, device_type: int | None) -> vol.Schema:
        """Build the Timer Schedules page: one collapsible section per timer.

        A section starts open when its timer is enabled.
        """
        brightness_only = is_brightness_only(device_type)
        min_k, max_k = kelvin_range_for_type(device_type)
        mid_k = default_kelvin(device_type)
        timers = normalize_timer_list(self.config_entry.options.get(CONF_TIMERS, []))

        schema: dict = {}
        for i, timer in enumerate(timers, start=1):
            active = timer.get("active", False)
            fields: dict = {
                vol.Optional("enabled", default=active): selector.BooleanSelector(),
                vol.Optional(
                    "start", default=_with_seconds(timer.get("start", "07:00"))
                ): selector.TimeSelector(),
                vol.Optional(
                    "end", default=_with_seconds(timer.get("end", "22:00"))
                ): selector.TimeSelector(),
                vol.Optional("brightness", default=timer.get("brightness", 80)): (
                    selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=0,
                            max=100,
                            unit_of_measurement="%",
                            mode=selector.NumberSelectorMode.SLIDER,
                        )
                    )
                ),
            }
            if not brightness_only:
                default_k = timer.get("color_temp_kelvin", mid_k)
                fields[vol.Optional("color_temp", default=default_k)] = (
                    selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=min_k,
                            max=max_k,
                            unit_of_measurement="K",
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    )
                )
            schema[vol.Required(f"timer_{i}")] = section(
                vol.Schema(fields), {"collapsed": not active}
            )

        return vol.Schema(schema)
