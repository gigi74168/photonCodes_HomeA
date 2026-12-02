"""Client tests: Beta REST over a fake HTTP server, Stable over a real local gRPC server."""

from __future__ import annotations

import base64

from aiohttp import ClientSession, web
import grpc
import pytest
import pytest_socket

from custom_components.photon_imessage import proto
from custom_components.photon_imessage.api import (
    InvalidHandleError,
    PhotonAuthError,
    PhotonBetaClient,
    PhotonNoLineError,
    PhotonStableClient,
    normalize_handle,
)



@pytest.fixture(autouse=True)
def _allow_local_sockets():
    """These tests run real local servers (HTTP + gRPC) on 127.0.0.1."""
    pytest_socket.enable_socket()
    yield

PROJECT = "pho_prj_test"
KEY = "pho_sk_secret"


def test_normalize_handle() -> None:
    assert normalize_handle(" +33 6 12-34-56-78 ") == "+33612345678"
    assert normalize_handle("33612345678") == "+33612345678"
    assert normalize_handle("Paul@iCloud.com") == "paul@icloud.com"
    with pytest.raises(InvalidHandleError):
        normalize_handle("06 12")
    with pytest.raises(InvalidHandleError):
        normalize_handle("bonjour")


async def _beta_server(aiohttp_server, *, assignments=None, resources=None, status=200):
    calls: list[tuple[str, str, dict, dict]] = []

    async def handler(request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        calls.append((request.method, request.path, dict(request.headers), body))
        if request.headers.get("Authorization") != f"Bearer {KEY}":
            return web.json_response({"code": "NOT_AUTHENTICATED", "detail": "nope"}, status=401)
        assert request.headers["Photon-Version"] == "2026-07-01"
        path = request.path
        if status != 200:
            return web.json_response({"code": "INTERNAL_ERROR"}, status=status)
        if path == f"/v1/projects/{PROJECT}":
            return web.json_response({"projectId": PROJECT, "name": "Maison"})
        if path.endswith("/platforms/imessage/assignments"):
            return web.json_response({"assignments": assignments or []})
        if path.endswith("/platforms/resources"):
            return web.json_response({"resources": resources or []})
        if path.endswith("/users"):
            return web.json_response({"id": f"usr_{body['handle']}", "platform": "imessage"})
        if path.endswith("/spaces"):
            assert request.headers.get("Idempotency-Key")
            return web.json_response({"id": "spc_1", "platform": "imessage"})
        if path.endswith("/messages"):
            assert request.headers.get("Idempotency-Key")
            return web.json_response({"id": "msg_1", "status": "dispatched"}, status=202)
        return web.Response(status=404)

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handler)
    server = await aiohttp_server(app)
    return server, calls


async def test_beta_send_dedicated_line(aiohttp_server) -> None:
    server, calls = await _beta_server(
        aiohttp_server,
        resources=[
            {"state": "retired", "abilities": ["imessage"], "detail": {"phoneNumber": "+10000000000"}},
            {"state": "active", "abilities": ["imessage", "whatsapp"], "detail": {"phoneNumber": "+15550001111"}},
        ],
    )
    async with ClientSession() as session:
        client = PhotonBetaClient(session, PROJECT, KEY, origin=str(server.make_url("")))
        assert await client.async_validate() == "Maison"
        assert await client.async_send_text("+33 6 12 34 56 78", "Salut") == "msg_1"
        # Second send reuses the cached Space.
        assert await client.async_send_text("+33612345678", "Re") == "msg_1"

    space_calls = [c for c in calls if c[1].endswith("/spaces")]
    assert len(space_calls) == 1
    assert space_calls[0][3] == {
        "platform": "imessage",
        "participantIds": ["usr_+15550001111", "usr_+33612345678"],
    }
    sends = [c for c in calls if c[1].endswith("/messages")]
    assert sends[0][3] == {
        "spaceId": "spc_1",
        "senderId": "usr_+15550001111",
        "content": {"type": "text", "format": "plain", "text": "Salut"},
    }


async def test_beta_send_shared_line(aiohttp_server) -> None:
    server, calls = await _beta_server(
        aiohttp_server,
        assignments=[
            {"handle": "+33611111111", "assignedPhoneNumber": "+15559990000", "platform": "imessage", "releasedAt": "2026-01-01T00:00:00Z"},
            {"handle": "+33612345678", "assignedPhoneNumber": "+15552223333", "platform": "imessage"},
        ],
    )
    async with ClientSession() as session:
        client = PhotonBetaClient(session, PROJECT, KEY, origin=str(server.make_url("")))
        await client.async_send_text("+33612345678", "Hello")
    users = [c[3]["handle"] for c in calls if c[1].endswith("/users")]
    assert users == ["+15552223333", "+33612345678"]


async def test_beta_no_line(aiohttp_server) -> None:
    server, _ = await _beta_server(aiohttp_server)
    async with ClientSession() as session:
        client = PhotonBetaClient(session, PROJECT, KEY, origin=str(server.make_url("")))
        with pytest.raises(PhotonNoLineError):
            await client.async_send_text("+33612345678", "Hello")


async def test_beta_bad_key(aiohttp_server) -> None:
    server, _ = await _beta_server(aiohttp_server)
    async with ClientSession() as session:
        client = PhotonBetaClient(session, PROJECT, "wrong", origin=str(server.make_url("")))
        with pytest.raises(PhotonAuthError):
            await client.async_validate()


# --------------------------- Stable ---------------------------------------- #

SECRET = "spectrum-secret"


async def _cloud_server(aiohttp_server, token_payload):
    async def handler(request: web.Request) -> web.Response:
        expected = "Basic " + base64.b64encode(f"{PROJECT}:{SECRET}".encode()).decode()
        if request.headers.get("Authorization") != expected:
            return web.json_response({"code": "UNAUTHORIZED", "message": "bad"}, status=401)
        if request.method == "GET" and request.path == f"/projects/{PROJECT}/":
            return web.json_response({"succeed": True, "data": {"id": PROJECT, "name": "Maison"}})
        if request.method == "POST" and request.path == f"/projects/{PROJECT}/imessage/tokens":
            return web.json_response({"succeed": True, "data": token_payload})
        return web.Response(status=404)

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handler)
    return await aiohttp_server(app)


class _FakeImessage:
    """Generic gRPC handler recording calls, answering like photon.imessage.v1."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, bytes, dict[str, str]]] = []

    def service(self) -> grpc.GenericRpcHandler:
        fake = self

        class Handler(grpc.GenericRpcHandler):
            def service(self, details):
                method = details.method

                async def unary(request: bytes, context: grpc.aio.ServicerContext) -> bytes:
                    meta = dict(context.invocation_metadata())
                    fake.calls.append((method, request, meta))
                    if meta.get("authorization") != "Bearer line-token":
                        await context.abort(grpc.StatusCode.UNAUTHENTICATED, "bad token")
                    if method == proto.METHOD_CREATE_CHAT:
                        chat = proto.encode_string(1, "iMessage;-;+33612345678")
                        return proto._key(1, 2) + proto.encode_varint(len(chat)) + chat
                    if method == proto.METHOD_SEND_TEXT:
                        msg = proto.encode_string(1, "guid-123")
                        return proto._key(1, 2) + proto.encode_varint(len(msg)) + msg
                    await context.abort(grpc.StatusCode.UNIMPLEMENTED, method)

                return grpc.unary_unary_rpc_method_handler(unary)

        return Handler()


@pytest.fixture
async def grpc_server():
    fake = _FakeImessage()
    server = grpc.aio.server()
    server.add_generic_rpc_handlers((fake.service(),))
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    yield fake, port
    await server.stop(None)


async def test_stable_dedicated(aiohttp_server, grpc_server) -> None:
    fake, port = grpc_server
    cloud = await _cloud_server(
        aiohttp_server,
        {"type": "dedicated", "expiresIn": 3600, "auth": {"inst1": "line-token"}, "numbers": {"inst1": "+15550001111"}},
    )
    addresses: list[str] = []

    def factory(address: str):
        addresses.append(address)
        return grpc.aio.insecure_channel(f"127.0.0.1:{port}")

    async with ClientSession() as session:
        client = PhotonStableClient(session, PROJECT, SECRET, cloud_url=str(cloud.make_url("")), channel_factory=factory)
        assert await client.async_validate() == "Maison"
        assert await client.async_send_text("+33612345678", "Coucou") == "guid-123"
        assert await client.async_send_text("+33612345678", "Encore") == "guid-123"
        await client.async_close()

    assert addresses == ["inst1.imsg.photon.codes:443"]
    methods = [c[0] for c in fake.calls]
    assert methods == [proto.METHOD_CREATE_CHAT, proto.METHOD_SEND_TEXT, proto.METHOD_SEND_TEXT]
    assert proto.decode_fields(fake.calls[0][1])[1] == [b"+33612345678"]
    sent = proto.decode_fields(fake.calls[1][1])
    assert sent[1] == [b"iMessage;-;+33612345678"] and sent[2] == [b"Coucou"]
    assert all(c[2].get("x-idempotency-key") for c in fake.calls)


async def test_stable_shared(aiohttp_server, grpc_server) -> None:
    fake, port = grpc_server
    cloud = await _cloud_server(aiohttp_server, {"type": "shared", "expiresIn": 3600, "token": "line-token"})
    addresses: list[str] = []

    def factory(address: str):
        addresses.append(address)
        return grpc.aio.insecure_channel(f"127.0.0.1:{port}")

    async with ClientSession() as session:
        client = PhotonStableClient(session, PROJECT, SECRET, cloud_url=str(cloud.make_url("")), channel_factory=factory)
        assert await client.async_send_text("Paul@iCloud.com", "Yo") == "guid-123"
        await client.async_close()

    assert addresses == ["imessage.spectrum.photon.codes:443"]
    assert [c[0] for c in fake.calls] == [proto.METHOD_SEND_TEXT]
    assert proto.decode_fields(fake.calls[0][1])[1] == [b"any;-;paul@icloud.com"]


async def test_stable_bad_secret(aiohttp_server) -> None:
    cloud = await _cloud_server(aiohttp_server, {})
    async with ClientSession() as session:
        client = PhotonStableClient(session, PROJECT, "wrong", cloud_url=str(cloud.make_url("")))
        with pytest.raises(PhotonAuthError):
            await client.async_validate()
