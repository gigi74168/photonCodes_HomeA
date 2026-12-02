"""Constants for the Photon iMessage integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "photon_imessage"

# Which Photon generation a config entry talks to.
CONF_API_VERSION: Final = "api_version"
API_VERSION_BETA: Final = "beta"  # Photon Beta (2.0): api.photon.codes, pho_prj_ + pho_sk_
API_VERSION_STABLE: Final = "stable"  # Photon Stable (Spectrum): project ID + project secret

CONF_PROJECT_ID: Final = "project_id"
CONF_API_KEY: Final = "api_key"  # Beta project API key (pho_sk_...) or Stable project secret
CONF_RECIPIENTS: Final = "recipients"

# --- Photon Beta (2.0) -------------------------------------------------------
BETA_API_ORIGIN: Final = "https://api.photon.codes"
# Pinned contract date sent as `Photon-Version` (same as @photon-ai/api 0.9.0).
BETA_API_VERSION_HEADER: Final = "2026-07-01"

# --- Photon Stable (Spectrum) ------------------------------------------------
STABLE_CLOUD_URL: Final = "https://spectrum.photon.codes"
STABLE_SHARED_GRPC_ADDRESS: Final = "imessage.spectrum.photon.codes:443"
STABLE_DEDICATED_GRPC_TEMPLATE: Final = "{instance_id}.imsg.photon.codes:443"

# Services / attributes
SERVICE_SEND_MESSAGE: Final = "send_message"
ATTR_CONFIG_ENTRY_ID: Final = "config_entry_id"
ATTR_TO: Final = "to"
ATTR_MESSAGE: Final = "message"
ATTR_TITLE: Final = "title"

REQUEST_TIMEOUT: Final = 30
