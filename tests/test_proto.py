"""Wire-format helpers."""

from custom_components.photon_imessage import proto


def test_varint() -> None:
    assert proto.encode_varint(0) == b"\x00"
    assert proto.encode_varint(1) == b"\x01"
    assert proto.encode_varint(300) == b"\xac\x02"


def test_send_text_request_layout() -> None:
    payload = proto.send_text_request("any;-;+33612345678", "Salut 👋")
    fields = proto.decode_fields(payload)
    assert fields[1] == [b"any;-;+33612345678"]
    assert fields[2] == ["Salut 👋".encode()]


def test_create_chat_request_layout() -> None:
    payload = proto.create_chat_request(["+33612345678"])
    fields = proto.decode_fields(payload)
    assert fields[1] == [b"+33612345678"]
    assert fields[2] == [proto.CHAT_SERVICE_TYPE_IMESSAGE]


def test_nested_string() -> None:
    chat = proto.encode_string(1, "iMessage;-;+33612345678") + proto.encode_enum(5, 0)
    response = proto._key(1, proto.WIRE_LEN) + proto.encode_varint(len(chat)) + chat
    assert proto.nested_string(response, 1, 1) == "iMessage;-;+33612345678"
    assert proto.nested_string(b"", 1, 1) is None
