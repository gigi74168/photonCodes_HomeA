"""Clients for both Photon generations, limited to sending iMessages.

* :class:`PhotonBetaClient` – Photon Beta (2.0), REST API at ``api.photon.codes``
  with a project ID (``pho_prj_...``) and a project API key (``pho_sk_...``).
  Mirrors what Photon's own ``@photon-ai/api`` / ``@photon-ai/openclaw`` do:
  find the iMessage line (shared-line assignment, else dedicated line), turn
  both handles into Users, get the direct Space, then send the Message.

* :class:`PhotonStableClient` – Photon Stable (Spectrum), project ID + project
  secret. Mirrors ``spectrum-ts``: mint iMessage line tokens at
  ``spectrum.photon.codes`` then call the ``photon.imessage.v1`` gRPC API on the
  shared proxy or on the project's dedicated line.

Both expose the same small surface: ``async_validate()``, ``async_send_text()``
and ``async_close()``.
"""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
import json
import logging
import re
import time
from typing import Any
import uuid

import aiohttp

from . import proto
from .const import (
    BETA_API_ORIGIN,
    BETA_API_VERSION_HEADER,
    REQUEST_TIMEOUT,
    STABLE_CLOUD_URL,
    STABLE_DEDICATED_GRPC_TEMPLATE,
    STABLE_SHARED_GRPC_ADDRESS,
)

_LOGGER = logging.getLogger(__name__)

_E164_RE = re.compile(r"^\+[1-9]\d{6,14}$")
_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
_PHONE_CHARS_RE = re.compile(r"^\+?[\d\s().-]+$")

_RETRY_STATUSES = {408, 429, 502, 503, 504}
_MAX_ATTEMPTS = 3
_RETRY_AFTER_CAP = 10.0
# Re-mint Stable tokens this many seconds before they expire.
_TOKEN_REFRESH_MARGIN = 60


class PhotonError(Exception):
    """Base error for the Photon integration."""


class PhotonAuthError(PhotonError):
    """The credentials were rejected."""


class PhotonConnectionError(PhotonError):
    """Photon could not be reached."""


class PhotonNoLineError(PhotonError):
    """The project has no iMessage line usable for this recipient."""


class PhotonApiError(PhotonError):
    """Photon answered with an error."""

    def __init__(self, message: str, *, status: int | None = None, code: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


class InvalidHandleError(PhotonError, ValueError):
    """The recipient is neither an E.164 phone number nor an email."""


def normalize_handle(raw: str) -> str:
    """Normalize an iMessage handle the way Photon does.

    ``+33 6 12-34-56-78`` -> ``+33612345678``; emails are lower-cased.
    Raises :class:`InvalidHandleError` if the result is not a phone/email.
    """
    value = raw.strip()
    if value.lower().startswith("imessage:"):
        value = value[len("imessage:") :].strip()
    if "@" in value:
        value = value.lower()
    elif _PHONE_CHARS_RE.match(value):
        digits = re.sub(r"[^\d+]", "", value)
        value = digits if digits.startswith("+") else f"+{digits}"
    if not (_E164_RE.match(value) or _EMAIL_RE.match(value)):
        raise InvalidHandleError(
            f"Invalid iMessage recipient '{raw}': use an international phone number "
            "like +33612345678 or an Apple ID email"
        )
    return value


@dataclass(slots=True)
class _BetaConversation:
    space_id: str
    agent_user_id: str
    line: str


class PhotonBetaClient:
    """Photon Beta (2.0) REST client."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        project_id: str,
        api_key: str,
        *,
        origin: str = BETA_API_ORIGIN,
    ) -> None:
        self._session = session
        self._project_id = project_id.strip()
        self._api_key = api_key.strip()
        self._origin = origin.rstrip("/")
        self._conversations: dict[str, _BetaConversation] = {}
        self._lock = asyncio.Lock()

    @property
    def project_id(self) -> str:
        return self._project_id

    async def _request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Photon-Version": BETA_API_VERSION_HEADER,
            "Accept": "application/json",
        }
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        url = f"{self._origin}{path}"

        for attempt in range(1, _MAX_ATTEMPTS + 1):
            try:
                async with self._session.request(
                    method,
                    url,
                    json=body,
                    params=params,
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT),
                ) as resp:
                    text = await resp.text()
                    if resp.status < 400:
                        if not text:
                            return {}
                        try:
                            data = await resp.json(content_type=None)
                        except ValueError as err:
                            raise PhotonApiError(
                                "Photon returned invalid JSON", status=resp.status
                            ) from err
                        return data if isinstance(data, dict) else {"items": data}

                    if resp.status in _RETRY_STATUSES and attempt < _MAX_ATTEMPTS:
                        await asyncio.sleep(_retry_delay(resp.headers.get("Retry-After"), attempt))
                        continue
                    raise _beta_error(resp.status, text, resp.headers.get("x-request-id"))
            except (aiohttp.ClientError, TimeoutError) as err:
                if attempt < _MAX_ATTEMPTS:
                    await asyncio.sleep(_retry_delay(None, attempt))
                    continue
                raise PhotonConnectionError(f"Cannot reach Photon: {err}") from err
        raise PhotonConnectionError("Photon request failed")  # pragma: no cover

    async def async_validate(self) -> str:
        """Check the credentials; return the project name."""
        project = await self._request("GET", f"/v1/projects/{self._project_id}")
        return str(project.get("name") or self._project_id)

    async def _paged(self, path: str, items_key: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        token: str | None = None
        while True:
            page = await self._request("GET", path, params={"pageToken": token} if token else None)
            out.extend(page.get(items_key) or [])
            token = page.get("nextPageToken")
            if not token:
                return out

    async def _line_for(self, peer: str) -> str:
        """Shared-line assignment for `peer`, else the project's first dedicated line."""
        assignments = await self._paged(
            f"/v1/projects/{self._project_id}/platforms/imessage/assignments", "assignments"
        )
        for assignment in assignments:
            if assignment.get("releasedAt") or assignment.get("platform", "imessage") != "imessage":
                continue
            handle = assignment.get("handle")
            line = assignment.get("assignedPhoneNumber")
            if not handle or not line:
                continue
            try:
                if normalize_handle(handle) == peer:
                    return str(line)
            except InvalidHandleError:
                continue

        resources = await self._paged(
            f"/v1/projects/{self._project_id}/platforms/resources", "resources"
        )
        for resource in resources:
            phone = (resource.get("detail") or {}).get("phoneNumber")
            if (
                resource.get("state") == "active"
                and "imessage" in (resource.get("abilities") or [])
                and isinstance(phone, str)
                and phone
            ):
                return phone

        raise PhotonNoLineError(
            f"Photon project {self._project_id} has no iMessage line for {peer}: "
            "assign it a shared line (and have them text it first) or add a dedicated line"
        )

    async def _user_id(self, handle: str) -> str:
        user = await self._request(
            "POST",
            f"/v1/projects/{self._project_id}/users",
            body={"handle": handle, "platform": "imessage"},
        )
        if not user.get("id"):
            raise PhotonApiError("Photon returned no user id")
        return str(user["id"])

    async def _conversation(self, peer: str) -> _BetaConversation:
        async with self._lock:
            if cached := self._conversations.get(peer):
                return cached
            line = await self._line_for(peer)
            agent_id = await self._user_id(line)
            peer_id = await self._user_id(peer)
            space = await self._request(
                "POST",
                f"/v1/projects/{self._project_id}/spaces",
                # iMessage uses the first participant (the line) as creator.
                body={"platform": "imessage", "participantIds": [agent_id, peer_id]},
                idempotency_key=f"ha-space:{agent_id}:{peer_id}",
            )
            if not space.get("id"):
                raise PhotonApiError("Photon returned no space id")
            conversation = _BetaConversation(str(space["id"]), agent_id, line)
            self._conversations[peer] = conversation
            return conversation

    async def async_send_text(self, recipient: str, text: str) -> str:
        """Send `text` to `recipient`; return the Photon message id."""
        peer = normalize_handle(recipient)
        conversation = await self._conversation(peer)
        try:
            message = await self._request(
                "POST",
                f"/v1/projects/{self._project_id}/messages",
                body={
                    "spaceId": conversation.space_id,
                    "senderId": conversation.agent_user_id,
                    "content": {"type": "text", "format": "plain", "text": text},
                },
                idempotency_key=f"ha-text:{uuid.uuid4()}",
            )
        except PhotonApiError as err:
            # A stale Space/line (assignment released, line retired): forget it.
            if err.status in (403, 404, 409):
                self._conversations.pop(peer, None)
            raise
        return str(message.get("id", ""))

    async def async_close(self) -> None:
        self._conversations.clear()


def _retry_delay(retry_after: str | None, attempt: int) -> float:
    if retry_after:
        try:
            return min(float(retry_after), _RETRY_AFTER_CAP)
        except ValueError:
            pass
    return float(attempt)


def _beta_error(status: int, text: str, request_id: str | None) -> PhotonError:
    code: str | None = None
    detail = text[:300]
    try:
        body = json.loads(text) if text else {}
        if isinstance(body, dict):
            code = body.get("code") if isinstance(body.get("code"), str) else None
            detail = body.get("detail") or body.get("title") or detail
    except ValueError:
        pass
    suffix = f" (request {request_id})" if request_id else ""
    message = f"Photon {status}{' ' + code if code else ''}: {detail}{suffix}"
    if status == 401 or code in ("INSUFFICIENT_SCOPE", "NOT_AUTHENTICATED"):
        return PhotonAuthError(message)
    return PhotonApiError(message, status=status, code=code)


# --------------------------------------------------------------------------- #
# Photon Stable (Spectrum)
# --------------------------------------------------------------------------- #


@dataclass(slots=True)
class _StableTokens:
    kind: str  # "shared" | "dedicated"
    expires_at: float
    token: str | None = None  # shared
    auth: dict[str, str] | None = None  # dedicated: instanceId -> token
    numbers: dict[str, str | None] | None = None  # dedicated: instanceId -> phone


class PhotonStableClient:
    """Photon Stable (Spectrum) client: cloud token mint + iMessage gRPC."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        project_id: str,
        project_secret: str,
        *,
        cloud_url: str = STABLE_CLOUD_URL,
        channel_factory: Any = None,
    ) -> None:
        self._session = session
        self._project_id = project_id.strip()
        self._secret = project_secret.strip()
        self._cloud_url = cloud_url.rstrip("/")
        self._channel_factory = channel_factory or _secure_channel
        self._channels: dict[str, Any] = {}
        self._chat_guids: dict[tuple[str, str], str] = {}
        self._tokens: _StableTokens | None = None
        self._token_lock = asyncio.Lock()

    @property
    def project_id(self) -> str:
        return self._project_id

    def _basic_auth(self) -> str:
        raw = f"{self._project_id}:{self._secret}".encode()
        return "Basic " + base64.b64encode(raw).decode()

    async def _cloud(self, method: str, path: str) -> dict[str, Any]:
        url = f"{self._cloud_url}{path}"
        try:
            async with self._session.request(
                method,
                url,
                headers={"Authorization": self._basic_auth(), "Accept": "application/json"},
                timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT),
            ) as resp:
                text = await resp.text()
                if resp.status in (401, 403):
                    raise PhotonAuthError(f"Photon rejected the project ID/secret ({resp.status})")
                if resp.status >= 400:
                    raise PhotonApiError(
                        f"Photon cloud {resp.status}: {text[:300]}", status=resp.status
                    )
                try:
                    body = await resp.json(content_type=None)
                except ValueError as err:
                    raise PhotonApiError("Photon cloud returned invalid JSON") from err
        except (aiohttp.ClientError, TimeoutError) as err:
            raise PhotonConnectionError(f"Cannot reach Photon: {err}") from err
        if not isinstance(body, dict) or not body.get("succeed"):
            raise PhotonApiError("Photon cloud returned succeed=false")
        data = body.get("data")
        return data if isinstance(data, dict) else {}

    async def async_validate(self) -> str:
        """Check the credentials and that iMessage is enabled; return the project name."""
        project = await self._cloud("GET", f"/projects/{self._project_id}/")
        await self._get_tokens(force=True)
        return str(project.get("name") or self._project_id)

    async def _get_tokens(self, *, force: bool = False) -> _StableTokens:
        async with self._token_lock:
            now = time.monotonic()
            if (
                not force
                and self._tokens is not None
                and now < self._tokens.expires_at - _TOKEN_REFRESH_MARGIN
            ):
                return self._tokens
            data = await self._cloud("POST", f"/projects/{self._project_id}/imessage/tokens")
            expires_at = now + float(data.get("expiresIn") or 300)
            kind = data.get("type")
            if kind == "shared" and data.get("token"):
                tokens = _StableTokens("shared", expires_at, token=str(data["token"]))
            elif kind == "dedicated" and isinstance(data.get("auth"), dict):
                tokens = _StableTokens(
                    "dedicated",
                    expires_at,
                    auth={str(k): str(v) for k, v in data["auth"].items()},
                    numbers=dict(data.get("numbers") or {}),
                )
            else:
                raise PhotonApiError(
                    "Photon returned no iMessage line token: is iMessage enabled on this project?"
                )
            self._tokens = tokens
            return tokens

    def _channel(self, address: str) -> Any:
        if (channel := self._channels.get(address)) is None:
            channel = self._channel_factory(address)
            self._channels[address] = channel
        return channel

    async def _call(self, address: str, method: str, payload: bytes, token: str) -> bytes:
        import grpc  # noqa: PLC0415 - heavy import, only needed for Stable

        call = self._channel(address).unary_unary(method)  # bytes in, bytes out
        metadata = (
            ("authorization", f"Bearer {token}"),
            ("x-idempotency-key", str(uuid.uuid4())),
        )
        try:
            return await call(payload, metadata=metadata, timeout=REQUEST_TIMEOUT)
        except grpc.aio.AioRpcError as err:
            code = err.code()
            if code == grpc.StatusCode.UNAUTHENTICATED:
                raise PhotonAuthError(f"Photon iMessage token rejected: {err.details()}") from err
            if code in (grpc.StatusCode.UNAVAILABLE, grpc.StatusCode.DEADLINE_EXCEEDED):
                raise PhotonConnectionError(f"Photon iMessage unreachable: {err.details()}") from err
            raise PhotonApiError(
                f"Photon iMessage {code.name}: {err.details()}", code=code.name
            ) from err

    def _route(self, tokens: _StableTokens) -> tuple[str, str, str | None]:
        """Return (grpc address, token, instance id or None for shared)."""
        if tokens.kind == "shared":
            assert tokens.token is not None
            return STABLE_SHARED_GRPC_ADDRESS, tokens.token, None
        auth = tokens.auth or {}
        numbers = tokens.numbers or {}
        for instance_id in sorted(auth):
            if numbers.get(instance_id):
                return (
                    STABLE_DEDICATED_GRPC_TEMPLATE.format(instance_id=instance_id),
                    auth[instance_id],
                    instance_id,
                )
        raise PhotonNoLineError(
            f"Photon project {self._project_id} has no dedicated iMessage line with a number"
        )

    async def _send_once(self, peer: str, text: str) -> str:
        tokens = await self._get_tokens()
        address, token, instance_id = self._route(tokens)
        if instance_id is None:
            # Shared mode can't create chats; the DM guid is derived from the handle.
            chat_guid = f"any;-;{peer}"
        else:
            key = (instance_id, peer)
            chat_guid = self._chat_guids.get(key, "")
            if not chat_guid:
                response = await self._call(
                    address, proto.METHOD_CREATE_CHAT, proto.create_chat_request([peer]), token
                )
                chat_guid = proto.nested_string(response, 1, 1) or ""
                if not chat_guid:
                    raise PhotonApiError("Photon returned no chat guid")
                self._chat_guids[key] = chat_guid
        response = await self._call(
            address, proto.METHOD_SEND_TEXT, proto.send_text_request(chat_guid, text), token
        )
        return proto.nested_string(response, 1, 1) or ""

    async def async_send_text(self, recipient: str, text: str) -> str:
        """Send `text` to `recipient`; return the iMessage guid."""
        peer = normalize_handle(recipient)
        try:
            return await self._send_once(peer, text)
        except PhotonAuthError:
            # Token revoked/rotated early: re-mint once and retry.
            await self._get_tokens(force=True)
            return await self._send_once(peer, text)

    async def async_close(self) -> None:
        channels, self._channels = self._channels, {}
        for channel in channels.values():
            try:
                await channel.close()
            except Exception:  # noqa: BLE001
                _LOGGER.debug("Error closing gRPC channel", exc_info=True)


def _secure_channel(address: str) -> Any:
    import grpc  # noqa: PLC0415

    return grpc.aio.secure_channel(address, grpc.ssl_channel_credentials())


PhotonClient = PhotonBetaClient | PhotonStableClient
