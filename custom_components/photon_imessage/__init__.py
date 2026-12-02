"""Photon iMessage: send iMessages from Home Assistant through Photon (Beta 2.0 or Stable)."""

from __future__ import annotations

import logging

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .api import (
    InvalidHandleError,
    PhotonAuthError,
    PhotonBetaClient,
    PhotonClient,
    PhotonConnectionError,
    PhotonError,
    PhotonStableClient,
    normalize_handle,
)
from .const import (
    API_VERSION_STABLE,
    ATTR_CONFIG_ENTRY_ID,
    ATTR_MESSAGE,
    ATTR_TITLE,
    ATTR_TO,
    CONF_API_KEY,
    CONF_API_VERSION,
    CONF_PROJECT_ID,
    DOMAIN,
    SERVICE_SEND_MESSAGE,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.NOTIFY]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type PhotonConfigEntry = ConfigEntry[PhotonClient]

SEND_MESSAGE_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
        vol.Required(ATTR_TO): vol.All(cv.ensure_list, [cv.string], vol.Length(min=1)),
        vol.Required(ATTR_MESSAGE): cv.string,
        vol.Optional(ATTR_TITLE): cv.string,
    }
)


def create_client(hass: HomeAssistant, data: dict) -> PhotonClient:
    """Build the client matching the entry's Photon version."""
    session = async_get_clientsession(hass)
    if data.get(CONF_API_VERSION) == API_VERSION_STABLE:
        return PhotonStableClient(session, data[CONF_PROJECT_ID], data[CONF_API_KEY])
    return PhotonBetaClient(session, data[CONF_PROJECT_ID], data[CONF_API_KEY])


def format_message(message: str, title: str | None) -> str:
    """iMessage has no title field: put it on its own line above the body."""
    message = message.strip()
    if title and title.strip():
        return f"{title.strip()}\n{message}"
    return message


async def async_send(client: PhotonClient, recipient: str, text: str) -> str:
    """Send one iMessage, translating Photon errors into HA errors."""
    try:
        return await client.async_send_text(recipient, text)
    except InvalidHandleError as err:
        raise ServiceValidationError(str(err)) from err
    except PhotonError as err:
        raise HomeAssistantError(f"Photon could not send the iMessage to {recipient}: {err}") from err


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the photon_imessage.send_message action."""

    async def _send_message(call: ServiceCall) -> ServiceResponse:
        entries = [
            entry
            for entry in hass.config_entries.async_entries(DOMAIN)
            if entry.state is ConfigEntryState.LOADED
        ]
        if entry_id := call.data.get(ATTR_CONFIG_ENTRY_ID):
            entries = [entry for entry in entries if entry.entry_id == entry_id]
            if not entries:
                raise ServiceValidationError(f"Photon config entry {entry_id} is not loaded")
        elif not entries:
            raise ServiceValidationError("No Photon iMessage account is set up")
        elif len(entries) > 1:
            raise ServiceValidationError(
                "Several Photon accounts are set up: pass config_entry_id to pick one"
            )
        entry: PhotonConfigEntry = entries[0]

        recipients: list[str] = []
        for raw in call.data[ATTR_TO]:
            try:
                recipients.append(normalize_handle(raw))
            except InvalidHandleError as err:
                raise ServiceValidationError(str(err)) from err

        text = format_message(call.data[ATTR_MESSAGE], call.data.get(ATTR_TITLE))
        if not text:
            raise ServiceValidationError("The message is empty")

        results = []
        for recipient in dict.fromkeys(recipients):  # de-duplicate, keep order
            message_id = await async_send(entry.runtime_data, recipient, text)
            results.append({"to": recipient, "message_id": message_id})
        return {"messages": results}

    hass.services.async_register(
        DOMAIN,
        SERVICE_SEND_MESSAGE,
        _send_message,
        schema=SEND_MESSAGE_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: PhotonConfigEntry) -> bool:
    """Set up a Photon account."""
    client = create_client(hass, dict(entry.data))
    try:
        await client.async_validate()
    except PhotonAuthError as err:
        await client.async_close()
        raise ConfigEntryAuthFailed(str(err)) from err
    except (PhotonConnectionError, PhotonError) as err:
        await client.async_close()
        raise ConfigEntryNotReady(str(err)) from err

    entry.runtime_data = client
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_update_listener(hass: HomeAssistant, entry: PhotonConfigEntry) -> None:
    """Reload when the recipients list changes."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: PhotonConfigEntry) -> bool:
    """Unload a Photon account."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_close()
    return unloaded
