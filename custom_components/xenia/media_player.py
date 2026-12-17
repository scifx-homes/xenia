"""Shared media players, as media players here. See-only ones show what plays
(state, title, artist, volume). Ones you may control can play and pause, skip,
set and mute the volume and turn on and off, as far as the player over there can
and the share allows. No browsing and no artwork: what plays stays over there."""
from __future__ import annotations

from homeassistant.components.media_player import (
    MediaPlayerDeviceClass, MediaPlayerEntity, MediaPlayerEntityFeature, MediaPlayerState)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import XeniaEntity, setup_platform

F = MediaPlayerEntityFeature
STATES = {s.value for s in MediaPlayerState}
CLASSES = {c.value for c in MediaPlayerDeviceClass}
# Feature -> the share action that needs to be allowed for it.
NEEDS = {F.PLAY: "play", F.PAUSE: "pause", F.NEXT_TRACK: "next", F.PREVIOUS_TRACK: "previous",
         F.VOLUME_SET: "volume_set", F.VOLUME_MUTE: "volume_mute", F.TURN_ON: "turn_on",
         F.TURN_OFF: "turn_off"}


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback) -> None:
    setup_platform(hass, entry, add, "media_player", SharedMedia)


class SharedMedia(XeniaEntity, MediaPlayerEntity):
    def __init__(self, rt, key) -> None:
        super().__init__(rt, key)
        dc = self.raw.get("attributes", {}).get("device_class")
        if dc in CLASSES:
            self._attr_device_class = MediaPlayerDeviceClass(dc)

    @property
    def _a(self) -> dict:
        return self.shared.get("attributes", {})

    @property
    def supported_features(self):
        acts = set(self.shared.get("actions", []))
        sf = self._a.get("supported_features")
        theirs = sf if isinstance(sf, int) and not isinstance(sf, bool) else 0
        out = F(0)
        for f, act in NEEDS.items():
            if theirs & f and act in acts:
                out |= f
        if F.VOLUME_SET in out:
            out |= F.VOLUME_STEP          # up / down: Home Assistant sets the volume a step further
        return out

    @property
    def state(self):
        st = self.shared.get("state")
        return MediaPlayerState(st) if st in STATES else None

    def _text(self, k):
        v = self._a.get(k)
        return v if isinstance(v, str) and v else None

    @property
    def media_title(self):
        return self._text("media_title")

    @property
    def media_artist(self):
        return self._text("media_artist")

    @property
    def volume_level(self):
        v = self._a.get("volume_level")
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1 else None

    @property
    def is_volume_muted(self):
        v = self._a.get("is_volume_muted")
        return v if isinstance(v, bool) else None

    async def async_media_play(self) -> None:
        await self._act("play")

    async def async_media_pause(self) -> None:
        await self._act("pause")

    async def async_media_next_track(self) -> None:
        await self._act("next")

    async def async_media_previous_track(self) -> None:
        await self._act("previous")

    async def async_set_volume_level(self, volume: float) -> None:
        await self._act("volume_set", {"volume_level": volume})

    async def async_mute_volume(self, mute: bool) -> None:
        await self._act("volume_mute", {"is_volume_muted": bool(mute)})

    async def async_turn_on(self) -> None:
        await self._act("turn_on")

    async def async_turn_off(self) -> None:
        await self._act("turn_off")
