"""Read the page's incoming SC_FEED_PUSH messages; never send platform actions.

Wire reference: wbt5/real-url/danmu/danmaku/kuaishou.proto.
Only ordinary comments and explicit counters are retained.
"""
import time
import zlib

from douyin_messages import MAX_BYTES, fields


def decode_feed(frame, received_at=None):
    empty = {'comments': [], 'metrics': {}}
    if not isinstance(frame, bytes):
        return empty
    envelope = dict(fields(frame))
    if envelope.get(1) != 310:
        return empty
    compression = envelope.get(2, 0)
    if compression not in (0, 1, 2):
        raise ValueError('Unsupported feed compression')
    payload = envelope.get(3, b'')
    if compression == 2:
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        payload = decoder.decompress(payload, MAX_BYTES + 1)
        if len(payload) > MAX_BYTES or decoder.unconsumed_tail or not decoder.eof:
            raise ValueError('Invalid compressed feed')
    at = time.time() if received_at is None else received_at
    result = {'comments': [], 'metrics': {}}
    for key, value in fields(payload):
        if key in (1, 2) and isinstance(value, bytes):
            result['metrics']['online' if key == 1 else 'likes'] = value.decode('utf-8', errors='replace')
        elif key == 5 and isinstance(value, bytes):
            comment = dict(fields(value))
            if comment.get(7) == 2:  # Hidden feed: not a displayed ordinary comment.
                continue
            user = dict(fields(comment.get(2, b'')))
            text = comment.get(3, b'').decode('utf-8', errors='replace')
            if text:
                result['comments'].append({'timestamp': at, 'user': user.get(2, b'').decode('utf-8', errors='replace'),
                    'text': text, 'message_id': comment.get(1, b'').decode('utf-8', errors='replace') or None,
                    'source': 'kuaishou-websocket'})
    return result
