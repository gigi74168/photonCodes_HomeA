"""Config flow, setup, action and notify entities."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.notify import ATTR_MESSAGE, ATTR_TITLE, SERVICE_SEND_MESSAGE
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError

from custom_components.photon_imessage.api import PhotonAuthError, PhotonConnectionError
from custom_components.photon_imessage.const import (
    API_VERSION_BETA,
    API_VERSION_STABLE,
    CONF_API_KEY,
    CONF_API_VERSION,
    CONF_PROJECT_ID,
    CONF_RECIPIENTS,
    DOMAIN,
)

BETA = "custom_components.photon_imessage.api.PhotonBetaClient"
STABLE = "custom_components.photon_imessage.api.PhotonStableClient"


@pytest.mark.parametrize(("version", "target", "label"), [(API_VERSION_BETA, BETA, "Beta 2.0"), (API_VERSION_STABLE, STABLE, "Stable")])
async def test_config_flow(hass: HomeAssistant, version: str, target: str, label: str) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": version})
    assert result["type"] is FlowResultType.FORM and result["step_id"] == version

    with patch(f"{target}.async_validate", AsyncMock(side_effect=PhotonAuthError("bad"))):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PROJECT_ID: "pho_prj_1", CONF_API_KEY: "bad"}
        )
    assert result["errors"] == {"base": "invalid_auth"}

    with patch(f"{target}.async_validate", AsyncMock(side_effect=PhotonConnectionError("down"))):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PROJECT_ID: "pho_prj_1", CONF_API_KEY: "k"}
        )
    assert result["errors"] == {"base": "cannot_connect"}

    with patch(f"{target}.async_validate", AsyncMock(return_value="Maison")):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PROJECT_ID: " pho_prj_1 ", CONF_API_KEY: " key "}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == f"Photon {label} – Maison"
    assert result["data"] == {CONF_API_VERSION: version, CONF_PROJECT_ID: "pho_prj_1", CONF_API_KEY: "key"}


def _entry(hass: HomeAssistant, version: str = API_VERSION_BETA, recipients=None) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Photon Beta 2.0 – Maison",
        unique_id=f"{version}:pho_prj_1",
        data={CONF_API_VERSION: version, CONF_PROJECT_ID: "pho_prj_1", CONF_API_KEY: "k"},
        options={CONF_RECIPIENTS: recipients or []},
    )
    entry.add_to_hass(hass)
    return entry


async def test_setup_auth_failed_starts_reauth(hass: HomeAssistant) -> None:
    entry = _entry(hass)
    with patch(f"{BETA}.async_validate", AsyncMock(side_effect=PhotonAuthError("revoked"))):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert flows and flows[0]["context"]["source"] == config_entries.SOURCE_REAUTH


async def test_send_message_action(hass: HomeAssistant) -> None:
    entry = _entry(hass)
    send = AsyncMock(return_value="msg_1")
    with patch(f"{BETA}.async_validate", AsyncMock(return_value="Maison")), patch(f"{BETA}.async_send_text", send):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        response = await hass.services.async_call(
            DOMAIN,
            "send_message",
            {"to": ["+33 6 12 34 56 78", "+33612345678", "Paul@iCloud.com"], "message": "Porte ouverte", "title": "Maison"},
            blocking=True,
            return_response=True,
        )
        assert [c.args for c in send.call_args_list] == [
            ("+33612345678", "Maison\nPorte ouverte"),
            ("paul@icloud.com", "Maison\nPorte ouverte"),
        ]
        assert response == {
            "messages": [
                {"to": "+33612345678", "message_id": "msg_1"},
                {"to": "paul@icloud.com", "message_id": "msg_1"},
            ]
        }
        with pytest.raises(ServiceValidationError):
            await hass.services.async_call(DOMAIN, "send_message", {"to": "pas un numéro", "message": "x"}, blocking=True)

        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_options_and_notify_entity(hass: HomeAssistant) -> None:
    entry = _entry(hass, API_VERSION_STABLE)
    send = AsyncMock(return_value="guid")
    with patch(f"{STABLE}.async_validate", AsyncMock(return_value="Maison")), patch(f"{STABLE}.async_send_text", send):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert not hass.states.async_entity_ids("notify")

        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(result["flow_id"], {CONF_RECIPIENTS: "06 12"})
        assert result["errors"] == {CONF_RECIPIENTS: "invalid_recipient"}
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_RECIPIENTS: "+33 6 12 34 56 78\npaul@icloud.com"}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert entry.options[CONF_RECIPIENTS] == ["+33612345678", "paul@icloud.com"]
        await hass.async_block_till_done()

        entity_ids = sorted(hass.states.async_entity_ids("notify"))
        assert len(entity_ids) == 2
        await hass.services.async_call(
            "notify",
            SERVICE_SEND_MESSAGE,
            {"entity_id": entity_ids[0], ATTR_MESSAGE: "Coucou", ATTR_TITLE: "Alarme"},
            blocking=True,
        )
        assert send.call_args.args[1] == "Alarme\nCoucou"
