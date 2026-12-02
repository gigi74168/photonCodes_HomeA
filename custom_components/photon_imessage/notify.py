"""Notify entities: one per default recipient configured in the options."""

from __future__ import annotations

from homeassistant.components.notify import NotifyEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import PhotonConfigEntry, async_send, format_message
from .api import InvalidHandleError, normalize_handle
from .const import API_VERSION_STABLE, CONF_API_VERSION, CONF_RECIPIENTS, DOMAIN

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PhotonConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create a notify entity for each recipient in the options."""
    recipients: list[str] = []
    for raw in entry.options.get(CONF_RECIPIENTS, []):
        try:
            recipients.append(normalize_handle(raw))
        except InvalidHandleError:
            continue
    async_add_entities(
        PhotonNotifyEntity(entry, recipient) for recipient in dict.fromkeys(recipients)
    )


class PhotonNotifyEntity(NotifyEntity):
    """Send an iMessage to one fixed recipient."""

    _attr_has_entity_name = True
    _attr_translation_key = "recipient"

    def __init__(self, entry: PhotonConfigEntry, recipient: str) -> None:
        self._entry = entry
        self._recipient = recipient
        self._attr_unique_id = f"{entry.entry_id}_{recipient}"
        self._attr_translation_placeholders = {"recipient": recipient}
        version = "Stable" if entry.data.get(CONF_API_VERSION) == API_VERSION_STABLE else "Beta 2.0"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="Photon",
            model=f"iMessage ({version})",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url="https://photon.codes",
        )
        self._attr_extra_state_attributes = {"recipient": recipient}

    async def async_send_message(self, message: str, title: str | None = None) -> None:
        """Send the iMessage."""
        await async_send(self._entry.runtime_data, self._recipient, format_message(message, title))
