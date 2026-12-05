"""Decode chat events received by the site's own WebSocket connection.

Wire fields verified against public Douyin protobuf schema references.
Only chat content, nickname and message ID are retained.
"""
import time
import zlib

MAX_BYTES = 8 * 1024 * 1024


def fields(data):
    if not isinstance(data, bytes) or len(data) > MAX_BYTES:
        raise ValueError('Invalid protobuf input')
    pos = 0

    def varint():
        nonlocal pos
        value = 0
        for shift in range(0, 70, 7):
            if pos >= len(data):
                raise ValueError('Truncated varint')
            byte = data[pos]
            pos += 1
            value |= (byte & 127) << shift
            if byte < 128:
                return value
        raise ValueError('Oversized varint')

    while pos < len(data):
        tag = varint()
        number, wire = tag >> 3, tag & 7
        if number == 0:
            raise ValueError('Invalid field number')
        if wire == 0:
            value = varint()
        elif wire in (1, 2, 5):
            size = varint() if wire == 2 else (8 if wire == 1 else 4)
            if size > len(data) - pos:
                raise ValueError('Truncated field')
            value = data[pos:pos + size]
            pos += size
        else:
            raise ValueError('Unsupported wire type')
        yield number, value


def decode_chat_frame(frame, received_at=None):
    if not isinstance(frame, bytes):
        return []
    envelope = dict(fields(frame))
    payload = envelope.get(8, b'')
    if not isinstance(payload, bytes) or not payload:
        return []
    if payload.startswith(b'\x1f\x8b'):
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        payload = decoder.decompress(payload, MAX_BYTES + 1)
        if len(payload) > MAX_BYTES or decoder.unconsumed_tail or not decoder.eof:
            raise ValueError('Invalid or oversized compressed frame')
    result = []
    for field, value in fields(payload):
        if field != 1 or not isinstance(value, bytes):
            continue
        message = dict(fields(value))
        if message.get(1) != b'WebcastChatMessage':
            continue
        chat = dict(fields(message.get(2, b'')))
        text = chat.get(3, b'').decode('utf-8', errors='replace')
        if not text:
            continue
        user = dict(fields(chat.get(2, b'')))
        result.append({'timestamp': received_at if received_at is not None else time.time(),
                       'user': user.get(3, b'').decode('utf-8', errors='replace'), 'text': text,
                       'message_id': str(message[3]) if message.get(3) else None,
                       'source': 'browser-websocket'})
    return result
