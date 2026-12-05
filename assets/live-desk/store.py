import json
import sqlite3
import threading
import time
from pathlib import Path


class Store:
    def __init__(self, root, recover=True):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.root.chmod(0o700)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.root / 'capture.sqlite3', check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
        PRAGMA journal_mode=WAL;
        PRAGMA foreign_keys=ON;
        CREATE TABLE IF NOT EXISTS accounts (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, platform TEXT NOT NULL,
            url TEXT NOT NULL, enabled INTEGER DEFAULT 0, config TEXT NOT NULL,
            status TEXT DEFAULT 'paused', detail TEXT DEFAULT '', checked REAL,
            created REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions (
            id TEXT PRIMARY KEY, account_id TEXT NOT NULL, name TEXT NOT NULL,
            platform TEXT NOT NULL, started REAL NOT NULL, media_started REAL,
            ended REAL, status TEXT NOT NULL, folder TEXT NOT NULL, error TEXT,
            title TEXT, demo INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS metrics (
            id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, timestamp REAL NOT NULL,
            offset_ms INTEGER, online INTEGER, likes INTEGER, views INTEGER, source TEXT);
        CREATE TABLE IF NOT EXISTS comments (
            id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, timestamp REAL NOT NULL,
            offset_ms INTEGER, user TEXT NOT NULL, text TEXT NOT NULL, source TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS comments_session ON comments(session_id, id);
        CREATE INDEX IF NOT EXISTS metrics_session ON metrics(session_id, id);
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY, timestamp REAL NOT NULL, account_id TEXT,
            level TEXT NOT NULL, message TEXT NOT NULL);
        ''')
        account_columns = {r['name'] for r in self.db.execute('PRAGMA table_info(accounts)')}
        for name in ('auth_status', 'auth_detail'):
            if name not in account_columns:
                self.run(f'ALTER TABLE accounts ADD COLUMN {name} TEXT')
        columns = {r['name'] for r in self.db.execute('PRAGMA table_info(sessions)')}
        for name in ('comment_status', 'comment_detail'):
            if name not in columns:
                self.run(f'ALTER TABLE sessions ADD COLUMN {name} TEXT')
        for name, definition in [('alignment_ms', 'INTEGER DEFAULT 0'), ('clock_quality', 'TEXT'),
                                 ('comment_last_received', 'REAL'), ('comment_connections', 'INTEGER DEFAULT 0'),
                                 ('comment_last_frame', 'REAL'), ('comment_retry_at', 'REAL'),
                                 ('comment_attempts', 'INTEGER DEFAULT 0'), ('comment_last_error', 'TEXT')]:
            if name not in columns:
                self.run(f'ALTER TABLE sessions ADD COLUMN {name} {definition}')
        comment_columns = {r['name'] for r in self.db.execute('PRAGMA table_info(comments)')}
        if 'message_id' not in comment_columns:
            self.run('ALTER TABLE comments ADD COLUMN message_id TEXT')
        if 'sent_at' not in comment_columns:
            self.run('ALTER TABLE comments ADD COLUMN sent_at REAL')
        self.run('CREATE UNIQUE INDEX IF NOT EXISTS comments_message_id ON comments(session_id,message_id) WHERE message_id IS NOT NULL')
        if recover:
            self.run("UPDATE sessions SET status='interrupted', ended=?, error='程序上次退出时录制未正常结束，已保留现有分段' WHERE ended IS NULL", (time.time(),))
            self.run("UPDATE accounts SET status=CASE WHEN enabled=1 THEN 'waiting' ELSE 'paused' END")

    def run(self, sql, args=()):
        with self.lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
            return cur.lastrowid

    def rows(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def one(self, sql, args=()):
        rows = self.rows(sql, args)
        return rows[0] if rows else None

    def account(self, aid):
        item = self.one('SELECT * FROM accounts WHERE id=?', (aid,))
        if item:
            item['config'] = json.loads(item['config'])
        return item

    def add_comment(self, sid, row, offset_ms):
        with self.lock:
            cur = self.db.execute('INSERT OR IGNORE INTO comments(session_id,timestamp,offset_ms,user,text,source,message_id,sent_at) VALUES(?,?,?,?,?,?,?,?)',
                (sid, row['timestamp'], offset_ms, row.get('user', ''), row['text'], row.get('source', 'browser-visible'),
                 row.get('message_id'), row.get('sent_at')))
            if cur.rowcount:
                self.db.execute('UPDATE sessions SET comment_last_received=? WHERE id=?', (row['timestamp'], sid))
            self.db.commit()
            return bool(cur.rowcount)

    def event(self, aid, message, level='info'):
        self.run('INSERT INTO events(timestamp,account_id,level,message) VALUES(?,?,?,?)',
                 (time.time(), aid, level, message))
        self.run('DELETE FROM events WHERE id < (SELECT COALESCE(MAX(id),0)-2000 FROM events)')

    def status(self, aid, status, detail=''):
        self.run('UPDATE accounts SET status=?,detail=?,checked=? WHERE id=?', (status, detail, time.time(), aid))
