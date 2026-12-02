"""Config flow for Photon iMessage."""

from __future__ import annotations

from collections.abc import Mapping
import logging
import re
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from . import create_client
from .api import (
    InvalidHandleError,
    PhotonAuthError,
    PhotonConnectionError,
    PhotonError,
    PhotonNoLineError,
    normalize_handle,
)
from .const import (
    API_VERSION_BETA,
    API_VERSION_STABLE,
    CONF_API_KEY,
    CONF_API_VERSION,
    CONF_PROJECT_ID,
    CONF_RECIPIENTS,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

_PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
_TEXT = TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT))

CREDENTIALS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_PROJECT_ID): _TEXT,
        vol.Required(CONF_API_KEY): _PASSWORD,
    }
)

_VERSION_LABEL = {API_VERSION_BETA: "Beta 2.0", API_VERSION_STABLE: "Stable"}


async def validate_credentials(hass: HomeAssistant, data: dict[str, Any]) -> str:
    """Return the project name or raise a PhotonError."""
    client = create_client(hass, data)
    try:
        return await client.async_validate()
    finally:
        await client.async_close()


def _error_key(err: Exception) -> str:
    if isinstance(err, PhotonAuthError):
        return "invalid_auth"
    if isinstance(err, PhotonConnectionError):
        return "cannot_connect"
    if isinstance(err, PhotonNoLineError):
        return "no_line"
    if isinstance(err, PhotonError):
        return "api_error"
    return "unknown"


def parse_recipients(raw: str) -> list[str]:
    """Split a comma/semicolon/newline separated list and normalize each handle."""
    parts = [part for part in re.split(r"[,;\n]+", raw) if part.strip()]
    return list(dict.fromkeys(normalize_handle(part) for part in parts))


class PhotonConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Photon iMessage."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Pick the Photon version."""
        return self.async_show_menu(step_id="user", menu_options=[API_VERSION_BETA, API_VERSION_STABLE])

    async def async_step_beta(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Photon Beta (2.0): project ID + project API key."""
        return await self._async_credentials_step(API_VERSION_BETA, user_input)

    async def async_step_stable(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Photon Stable (Spectrum): project ID + project secret."""
        return await self._async_credentials_step(API_VERSION_STABLE, user_input)

    async def _async_credentials_step(
        self, version: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {
                CONF_API_VERSION: version,
                CONF_PROJECT_ID: user_input[CONF_PROJECT_ID].strip(),
                CONF_API_KEY: user_input[CONF_API_KEY].strip(),
            }
            await self.async_set_unique_id(f"{version}:{data[CONF_PROJECT_ID]}")
            self._abort_if_unique_id_configured()
            try:
                name = await validate_credentials(self.hass, data)
            except Exception as err:  # noqa: BLE001
                errors["base"] = _error_key(err)
                if errors["base"] == "unknown":
                    _LOGGER.exception("Unexpected error validating Photon credentials")
                else:
                    _LOGGER.debug("Photon validation failed: %s", err)
            else:
                return self.async_create_entry(
                    title=f"Photon {_VERSION_LABEL[version]} – {name}", data=data
                )

        return self.async_show_form(
            step_id=version,
            data_schema=self.add_suggested_values_to_schema(CREDENTIALS_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Credentials stopped working."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new API key / secret."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {**entry.data, CONF_API_KEY: user_input[CONF_API_KEY].strip()}
            try:
                await validate_credentials(self.hass, data)
            except Exception as err:  # noqa: BLE001
                errors["base"] = _error_key(err)
            else:
                return self.async_update_reload_and_abort(entry, data=data)
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_API_KEY): _PASSWORD}),
            errors=errors,
            description_placeholders={"project_id": entry.data[CONF_PROJECT_ID]},
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Options: default recipients."""
        return PhotonOptionsFlow()


class PhotonOptionsFlow(OptionsFlow):
    """Default recipients -> one notify entity each."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        current = "\n".join(self.config_entry.options.get(CONF_RECIPIENTS, []))
        if user_input is not None:
            raw = user_input.get(CONF_RECIPIENTS, "")
            try:
                recipients = parse_recipients(raw)
            except InvalidHandleError:
                errors[CONF_RECIPIENTS] = "invalid_recipient"
                current = raw
            else:
                return self.async_create_entry(data={CONF_RECIPIENTS: recipients})

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_RECIPIENTS, default=current): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.TEXT, multiline=True)
                    )
                }
            ),
            errors=errors,
        )
