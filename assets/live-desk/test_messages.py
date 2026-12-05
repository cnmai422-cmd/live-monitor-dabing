import gzip
import tempfile
import unittest

from douyin_messages import decode_chat_frame, fields
from store import Store


def varint(n):
    out = bytearray()
    while n > 127:
        out.append((n & 127) | 128)
        n >>= 7
    out.append(n)
    return bytes(out)


def integer(k, n):
    return varint(k << 3) + varint(n)


def blob(k, value):
    if isinstance(value, str):
        value = value.encode()
    return varint(k << 3 | 2) + varint(len(value)) + value


class MessageTests(unittest.TestCase):
    def test_gzipped_batch_extracts_chat_only_with_unicode_and_id(self):
        user = integer(1, 123) + blob(3, '测试观众🐦')
        chat = blob(2, user) + blob(3, '这首歌好听')
        message = blob(1, 'WebcastChatMessage') + blob(2, chat) + integer(3, 987654321)
        system = blob(1, 'WebcastRoomMessage') + blob(2, b'')
        response = blob(1, message) + blob(1, system)
        frame = blob(6, 'gzip') + blob(7, 'pb') + blob(8, gzip.compress(response))
        rows = decode_chat_frame(frame, 100.5)
        self.assertEqual(rows, [{'timestamp': 100.5, 'user': '测试观众🐦', 'text': '这首歌好听',
                                 'message_id': '987654321', 'source': 'browser-websocket'}])

    def test_heartbeat_and_text_frames_are_not_comments(self):
        self.assertEqual(decode_chat_frame(blob(7, 'hb')), [])
        self.assertEqual(decode_chat_frame('heartbeat'), [])

    def test_truncated_protobuf_is_rejected(self):
        for data in [b'\x0a\xff', b'\x0a\x10abc', b'\x80' * 11]:
            with self.assertRaises(ValueError):
                list(fields(data))

    def test_attach_preserves_recordings_and_message_id_deduplicates(self):
        with tempfile.TemporaryDirectory() as root:
            s = Store(root)
            s.run("INSERT INTO sessions(id,account_id,name,platform,started,status,folder) VALUES('s','a','test','douyin',1,'recording','x')")
            s.db.close()
            s = Store(root, recover=False)
            self.assertEqual(s.one('SELECT * FROM sessions')['status'], 'recording')
            for _ in range(2):
                s.run('INSERT OR IGNORE INTO comments(session_id,timestamp,user,text,source,message_id) VALUES(?,?,?,?,?,?)',
                      ('s', 1, '观众', '评论', 'browser-websocket', '123'))
            self.assertEqual(len(s.rows('SELECT * FROM comments')), 1)
            s.db.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
