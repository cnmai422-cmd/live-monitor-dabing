"""Refresh comments and counters for an already-running recording without stopping FFmpeg.

This helper is scoped to one active session and exits when that session ends.
The main engine uses the same receiver for new sessions after its next restart.
"""
import argparse
import asyncio
import fcntl

from engine import Engine
from providers import resolve
from store import Store


async def run(store, aid):
    session = store.one('SELECT * FROM sessions WHERE account_id=? AND ended IS NULL ORDER BY started DESC LIMIT 1', (aid,))
    if not session:
        raise ValueError('该账号没有正在录制的场次')
    sid = session['id']
    lock_file = (store.root / ('comments-' + aid + '.lock')).open('a')
    fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    engine = Engine(store, browser_root=store.root / 'comment-receiver')
    a = store.account(aid)
    engine.comment_state(sid, 'connecting', '正在后台重新连接弹幕消息')
    receiver = asyncio.create_task(engine.comments(a, sid))
    try:
        while True:
            s = store.one('SELECT * FROM sessions WHERE id=?', (sid,))
            if not s or s['ended']:
                return
            if receiver.done():
                receiver.result()
                return
            try:
                info = await resolve(a)
                engine.metric(sid, info['metrics'], 'platform-response')
                engine.comment_permission(sid, a, info)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                store.event(aid, '指标刷新失败：' + engine.redact(aid, exc), 'warning')
            # Stop promptly when the recording ends, even with a long sampling interval.
            for _ in range(a['config']['interval']):
                await asyncio.sleep(1)
                s = store.one('SELECT ended FROM sessions WHERE id=?', (sid,))
                if not s or s['ended']:
                    return
    finally:
        receiver.cancel()
        await asyncio.gather(receiver, return_exceptions=True)
        s = store.one('SELECT * FROM sessions WHERE id=?', (sid,))
        if s and s['ended']:
            engine.export(sid)


if __name__ == '__main__':
    from pathlib import Path
    parser = argparse.ArgumentParser()
    parser.add_argument('--account', required=True)
    parser.add_argument('--data', type=Path, default=Path(__file__).resolve().parent / 'data')
    args = parser.parse_args()
    asyncio.run(run(Store(args.data, recover=False), args.account))
