"""Tiny protobuf (proto3) wire-format helpers for the Photon iMessage gRPC API.

Photon Stable talks gRPC (`photon.imessage.v1`). We only need a handful of
messages, so instead of shipping generated code we hand-encode them here.

Field numbers come from the public protos shipped in
`@photon-ai/advanced-imessage` (proto/photon/imessage/v1/*.proto):

    message CreateChatRequest   { repeated string addresses = 1;
                                  ChatServiceType service = 2;
                                  optional string client_message_id = 100; }
    message CreateChatResponse  { Chat chat = 1; ... }
    message Chat                { string guid = 1; ... }
    message SendTextMessageRequest { string chat_guid = 1; string text = 2;
                                     optional string client_message_id = 100; }
    message MessageResponse     { Message message = 1; ... }
    message Message             { string guid = 1; ... }
    enum ChatServiceType        { UNSPECIFIED = 0; IMESSAGE = 1; SMS = 2; RCS = 3; }
"""

from __future__ import annotations

from collections.abc import Iterable

WIRE_VARINT = 0
WIRE_I64 = 1
WIRE_LEN = 2
WIRE_I32 = 5

CHAT_SERVICE_TYPE_IMESSAGE = 1

GRPC_SERVICE = "photon.imessage.v1"
METHOD_CREATE_CHAT = f"/{GRPC_SERVICE}.ChatService/CreateChat"
METHOD_SEND_TEXT = f"/{GRPC_SERVICE}.MessageService/SendTextMessage"


class ProtoDecodeError(ValueError):
    """Raised when a protobuf payload cannot be parsed."""


def encode_varint(value: int) -> bytes:
    """Encode a non-negative integer as a protobuf varint."""
    if value < 0:
        raise ValueError("negative varints are not supported")
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _key(field: int, wire: int) -> bytes:
    return encode_varint((field << 3) | wire)


def encode_string(field: int, value: str) -> bytes:
    """Encode a string field (always emitted, even if empty)."""
    data = value.encode("utf-8")
    return _key(field, WIRE_LEN) + encode_varint(len(data)) + data


def encode_enum(field: int, value: int) -> bytes:
    """Encode an enum/int field; proto3 omits the default (0)."""
    if value == 0:
        return b""
    return _key(field, WIRE_VARINT) + encode_varint(value)


def create_chat_request(addresses: Iterable[str], client_message_id: str | None = None) -> bytes:
    """Build a CreateChatRequest for an iMessage chat with `addresses`."""
    out = b"".join(encode_string(1, address) for address in addresses)
    out += encode_enum(2, CHAT_SERVICE_TYPE_IMESSAGE)
    if client_message_id:
        out += encode_string(100, client_message_id)
    return out


def send_text_request(chat_guid: str, text: str, client_message_id: str | None = None) -> bytes:
    """Build a SendTextMessageRequest."""
    out = encode_string(1, chat_guid) + encode_string(2, text)
    if client_message_id:
        out += encode_string(100, client_message_id)
    return out


def _read_varint(data: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while True:
        if pos >= len(data):
            raise ProtoDecodeError("truncated varint")
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7
        if shift > 63:
            raise ProtoDecodeError("varint too long")


def decode_fields(data: bytes) -> dict[int, list[bytes | int]]:
    """Decode one message level into {field_number: [raw values]}.

    Length-delimited values are returned as bytes (they may be strings or
    nested messages); varints as ints; fixed-width values as raw bytes.
    """
    fields: dict[int, list[bytes | int]] = {}
    pos = 0
    while pos < len(data):
        key, pos = _read_varint(data, pos)
        field, wire = key >> 3, key & 0x07
        value: bytes | int
        if wire == WIRE_VARINT:
            value, pos = _read_varint(data, pos)
        elif wire == WIRE_LEN:
            length, pos = _read_varint(data, pos)
            if pos + length > len(data):
                raise ProtoDecodeError("truncated length-delimited field")
            value = data[pos : pos + length]
            pos += length
        elif wire == WIRE_I64:
            value = data[pos : pos + 8]
            pos += 8
        elif wire == WIRE_I32:
            value = data[pos : pos + 4]
            pos += 4
        else:
            raise ProtoDecodeError(f"unsupported wire type {wire}")
        fields.setdefault(field, []).append(value)
    return fields


def nested_string(data: bytes, *path: int) -> str | None:
    """Follow `path` (field numbers) through nested messages and return a string.

    `nested_string(resp, 1, 1)` reads `resp.chat.guid` from a CreateChatResponse
    or `resp.message.guid` from a MessageResponse.
    """
    current: bytes = data
    for depth, field in enumerate(path):
        values = decode_fields(current).get(field)
        if not values or not isinstance(values[0], bytes):
            return None
        current = values[0]
        if depth == len(path) - 1:
            try:
                return current.decode("utf-8")
            except UnicodeDecodeError as err:
                raise ProtoDecodeError("field is not valid UTF-8") from err
    return None
