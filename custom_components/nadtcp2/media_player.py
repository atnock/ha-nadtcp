"""Support for NAD digital amplifiers which can be remote controlled via tcp/ip."""

from __future__ import annotations

import logging
from typing import Any

from nadtcp import (
    CMD_MUTE,
    CMD_POWER,
    CMD_SOURCE,
    CMD_VOLUME,
    NADReceiverTCPC338,
)
import voluptuous as vol

from homeassistant.components.media_player import (
    PLATFORM_SCHEMA as MEDIA_PLAYER_PLATFORM_SCHEMA,
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.const import CONF_HOST, CONF_NAME, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant, callback
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    dispatcher_send,
)
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

_LOGGER = logging.getLogger(__name__)

SIGNAL_NAD_STATE_RECEIVED = "nadtcp2_state_received_{}"

DEFAULT_RECONNECT_INTERVAL = 10
DEFAULT_NAME = "NAD amplifier"
DEFAULT_MIN_VOLUME = -80
DEFAULT_MAX_VOLUME = -10
DEFAULT_VOLUME_STEP = 4

SUPPORT_NAD = (
    MediaPlayerEntityFeature.VOLUME_SET
    | MediaPlayerEntityFeature.VOLUME_MUTE
    | MediaPlayerEntityFeature.TURN_ON
    | MediaPlayerEntityFeature.TURN_OFF
    | MediaPlayerEntityFeature.VOLUME_STEP
    | MediaPlayerEntityFeature.SELECT_SOURCE
)

CONF_MIN_VOLUME = "min_volume"
CONF_MAX_VOLUME = "max_volume"
CONF_VOLUME_STEP = "volume_step"
CONF_RECONNECT_INTERVAL = "reconnect_interval"

PLATFORM_SCHEMA = MEDIA_PLAYER_PLATFORM_SCHEMA.extend(
    {
        vol.Required(CONF_HOST): cv.string,
        vol.Optional(CONF_NAME, default=DEFAULT_NAME): cv.string,
        vol.Optional(
            CONF_RECONNECT_INTERVAL, default=DEFAULT_RECONNECT_INTERVAL
        ): cv.positive_int,
        vol.Optional(CONF_MIN_VOLUME, default=DEFAULT_MIN_VOLUME): vol.Coerce(int),
        vol.Optional(CONF_MAX_VOLUME, default=DEFAULT_MAX_VOLUME): vol.Coerce(int),
        vol.Optional(CONF_VOLUME_STEP, default=DEFAULT_VOLUME_STEP): cv.positive_int,
    }
)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up the NAD platform."""
    async_add_entities(
        [
            NADEntity(
                config[CONF_NAME],
                config[CONF_HOST],
                config[CONF_RECONNECT_INTERVAL],
                config[CONF_MIN_VOLUME],
                config[CONF_MAX_VOLUME],
                config[CONF_VOLUME_STEP],
            )
        ]
    )


class NADEntity(MediaPlayerEntity):
    """Entity handler for the NAD protocol."""

    _attr_should_poll = False
    _attr_device_class = MediaPlayerDeviceClass.RECEIVER
    _attr_icon = "mdi:speaker-multiple"
    _attr_supported_features = SUPPORT_NAD

    def __init__(
        self,
        name: str,
        host: str,
        reconnect_interval: int,
        min_volume: int,
        max_volume: int,
        volume_step: int,
    ) -> None:
        """Initialize the entity properties."""
        self._client: NADReceiverTCPC338 | None = None
        self._attr_name = name
        self._host = host
        self._reconnect_interval = reconnect_interval
        self._min_vol = min_volume
        self._max_vol = max_volume
        self._volume_step = volume_step

        self._attr_state = None
        self._attr_is_volume_muted = None
        self._attr_volume_level = None
        self._attr_source = None

    def nad_vol_to_internal_vol(self, nad_vol: float | None) -> float:
        """Convert the configured volume range to internal volume range.

        Takes into account configured min and max volume.
        """
        if nad_vol is None or nad_vol < self._min_vol:
            return 0.0
        if nad_vol > self._max_vol:
            return 1.0
        return (nad_vol - self._min_vol) / (self._max_vol - self._min_vol)

    def internal_vol_to_nad_vol(self, internal_vol: float | None) -> int:
        """Convert internal volume range (0..1) to NAD volume."""
        if internal_vol is None:
            internal_vol = 0.0
        return int(
            round(internal_vol * (self._max_vol - self._min_vol) + self._min_vol)
        )

    @property
    def source_list(self) -> list[str] | None:
        """List of available input sources."""
        if self._client is None:
            return None
        return list(self._client.available_sources())

    @property
    def available(self) -> bool:
        """Return if device is available."""
        return self._attr_state is not None

    async def async_turn_off(self) -> None:
        """Turn the media player off."""
        await self._client.power_off()

    async def async_turn_on(self) -> None:
        """Turn the media player on."""
        await self._client.power_on()

    async def async_volume_up(self) -> None:
        """Step volume up in the configured increments."""
        await self._client.set_volume(
            self.internal_vol_to_nad_vol(self.volume_level)
            + self._volume_step * 0.5
        )

    async def async_volume_down(self) -> None:
        """Step volume down in the configured increments."""
        await self._client.set_volume(
            self.internal_vol_to_nad_vol(self.volume_level)
            - self._volume_step * 0.5
        )

    async def async_set_volume_level(self, volume: float) -> None:
        """Set volume level, range 0..1."""
        await self._client.set_volume(self.internal_vol_to_nad_vol(volume))

    async def async_mute_volume(self, mute: bool) -> None:
        """Mute (true) or unmute (false) media player."""
        if mute:
            await self._client.mute()
        else:
            await self._client.unmute()

    async def async_select_source(self, source: str) -> None:
        """Select input source."""
        await self._client.select_source(source)

    @callback
    def _handle_state_changed(self, state: dict[str, Any]) -> None:
        """Handle a state update coming from the amplifier."""
        if CMD_POWER in state:
            self._attr_state = (
                MediaPlayerState.ON if state[CMD_POWER] else MediaPlayerState.OFF
            )
        else:
            self._attr_state = None

        if CMD_VOLUME in state:
            self._attr_volume_level = self.nad_vol_to_internal_vol(state[CMD_VOLUME])
        if CMD_MUTE in state:
            self._attr_is_volume_muted = state[CMD_MUTE]
        if CMD_SOURCE in state:
            self._attr_source = state[CMD_SOURCE]

        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        """Connect to the amplifier once the entity is added."""
        signal = SIGNAL_NAD_STATE_RECEIVED.format(self._host)

        def state_changed_cb(state: dict[str, Any]) -> None:
            # dispatcher_send is thread-safe: it works whether the library
            # calls us from the event loop or from another thread.
            dispatcher_send(self.hass, signal, state)

        self._client = NADReceiverTCPC338(
            self._host,
            self.hass.loop,
            reconnect_interval=self._reconnect_interval,
            state_changed_cb=state_changed_cb,
        )

        self.async_on_remove(
            async_dispatcher_connect(self.hass, signal, self._handle_state_changed)
        )

        async def connect(hass: HomeAssistant) -> None:
            await self._client.connect()

        self.async_on_remove(async_at_started(self.hass, connect))
        self.async_on_remove(
            self.hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, self._async_disconnect)
        )

    async def _async_disconnect(self, event: Event | None = None) -> None:
        """Disconnect from the amplifier."""
        if self._client is not None:
            await self._client.disconnect()

    async def async_will_remove_from_hass(self) -> None:
        """Disconnect from the amplifier when the entity is removed."""
        await self._async_disconnect()
