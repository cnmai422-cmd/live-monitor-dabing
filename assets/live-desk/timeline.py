"""Portable, explicit video/comment time mapping. No invented send timestamps."""
import csv
import io
import json
import math
import re
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path


def utc(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z') if seconds is not None else None


def segment_map(session):
    folder = Path(session['folder'])
    result = []
    source = folder / 'segments.csv'
    if source.exists():
        with source.open(newline='', encoding='utf-8') as f:
            for row in csv.reader(f):
                if len(row) < 3 or not re.fullmatch(r'part-\d+\.ts', row[0]):
                    continue
                try:
                    start, end = float(row[1]), float(row[2])
                    if not math.isfinite(start + end) or start < 0 or end < start:
                        continue
                except ValueError:
                    continue
                result.append({'file': row[0], 'start_ms': round(start * 1000), 'end_ms': round(end * 1000),
                               'timing_quality': 'media_segment_list'})
    known = {s['file'] for s in result}
    # A growing segment is absent from FFmpeg's list until it closes. Its start
    # can only be estimated from the previous closed boundary; label that fact.
    unlisted = [p for p in sorted(folder.glob('part-*.ts')) if p.name not in known and re.fullmatch(r'part-\d+\.ts', p.name)]
    if len(unlisted) == 1 and not session.get('ended') and session.get('media_started') is not None:
        start = max((s['end_ms'] for s in result), default=0)
        end = max(start, round((time.time() - session['media_started']) * 1000))
        result.append({'file': unlisted[0].name, 'start_ms': start, 'end_ms': end, 'timing_quality': 'estimated_active_segment'})
    result.sort(key=lambda s: s['start_ms'])
    for item in result:
        item['recording_start_utc'] = utc(session['media_started'] + item['start_ms'] / 1000) if session.get('media_started') is not None else None
        item['duration_ms'] = item['end_ms'] - item['start_ms']
    return result


def aligned_row(row, session, segments):
    value = dict(row)
    value['received_at_utc'] = utc(row['timestamp'])
    value['received_at_unix_ms'] = round(row['timestamp'] * 1000)
    original = row.get('offset_ms')
    correction = session.get('alignment_ms') or 0
    offset = original + correction if original is not None else None
    value.update({'recording_offset_ms': offset, 'segment_name': None, 'segment_offset_ms': None,
                  'match_status': 'missing_clock' if offset is None else 'outside_recording'})
    if offset is not None and offset < 0:
        value['match_status'] = 'before_recording'
    elif offset is not None:
        for item in segments:
            if item['start_ms'] <= offset < item['end_ms']:
                value.update({'segment_name': item['file'], 'segment_offset_ms': offset - item['start_ms'],
                              'match_status': 'estimated_active_segment' if item['timing_quality'].startswith('estimated') else 'matched'})
                break
    return value


def overview(session, comments, metrics):
    segments = segment_map(session)
    aligned = [aligned_row(c, session, segments) for c in comments]
    matched = sum(c['segment_name'] is not None for c in aligned)
    return {'segments': segments, 'alignment_ms': session.get('alignment_ms') or 0,
            'media_started_utc': utc(session.get('media_started')), 'comment_count': len(comments),
            'matched_comments': matched, 'unmatched_comments': len(comments) - matched,
            'metric_samples': len(metrics), 'clock_quality': session.get('clock_quality') or 'legacy_estimate',
            'note': '弹幕时间为本机接收时间，首帧基准为估计值；可校正播放延迟，不保证逐帧同步。'}


COMMENT_FIELDS = ['timestamp', 'received_at_utc', 'received_at_unix_ms', 'offset_ms', 'recording_offset_ms',
                  'segment_name', 'segment_offset_ms', 'match_status', 'user', 'text', 'message_id', 'source', 'sent_at']
METRIC_FIELDS = ['timestamp', 'received_at_utc', 'received_at_unix_ms', 'offset_ms', 'recording_offset_ms',
                 'segment_name', 'segment_offset_ms', 'match_status', 'online', 'likes', 'views', 'source']


def package_data(session, comments, metrics, csv_encoder):
    mapping = overview(session, comments, metrics)
    segments = mapping['segments']
    chat = [aligned_row(c, session, segments) for c in comments]
    samples = [aligned_row(m, session, segments) for m in metrics]
    manifest = {'format': 'live-desk-ai-alignment/v1', 'session_id': session['id'], 'name': session['name'],
                'platform': session['platform'], 'demo': bool(session.get('demo')), 'title': session.get('title'),
                'recording_started_utc': utc(session.get('media_started')), 'session_created_utc': utc(session['started']),
                'session_ended_utc': utc(session.get('ended')), 'snapshot_utc': utc(time.time()),
                'timing': mapping, 'videos_included': False,
                'video_files': [s['file'] for s in segments],
                'comment_status': session.get('comment_status'), 'comment_detail': session.get('comment_detail'),
                'notes': ['请将对应录像文件与本包一起交给 AI；本包不包含视频、Cookie 或登录信息。',
                          'offset_ms 保留原始接收偏移；recording_offset_ms 加上人工校正，单位毫秒。',
                          'segment_offset_ms 相对该文件的媒体起点；播放器封装可能存在极小起始偏差。',
                          '没有发送时间时 sent_at 为空；平台未返回的指标为空，不等于 0。',
                          '未匹配分段的评论不会伪造文件名；正在录制的当前分段只作估计。']}
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2))
        z.writestr('segments.json', json.dumps(segments, ensure_ascii=False, indent=2))
        z.writestr('segments.csv', csv_encoder(segments, ['file', 'start_ms', 'end_ms', 'duration_ms', 'recording_start_utc', 'timing_quality']))
        for name, rows, fields in [('comments', chat, COMMENT_FIELDS), ('metrics', samples, METRIC_FIELDS)]:
            z.writestr(name + '.csv', csv_encoder(rows, fields))
            z.writestr(name + '.jsonl', ''.join(json.dumps(c, ensure_ascii=False) + '\n' for c in rows))
        z.writestr('README.txt', '直播采集台 · AI 时间对齐包\n\n请同时提供 manifest.json、comments.jsonl、metrics.jsonl 和对应录像文件。\n先读取 segments.json，按 segment_name + segment_offset_ms 定位评论对应的录像。\n时间均含 UTC 绝对时间和毫秒偏移；保留来源及未匹配状态。\n建议先检查评论与声音/画面的延迟，再在采集台中校正并重新导出。\n本包未包含视频，未实现“回答前亮出对应弹幕”自动剪辑。\n')
    return out.getvalue(), mapping, chat, samples
