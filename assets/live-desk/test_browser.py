"""Browser/API smoke test with an isolated database; requires local Chrome."""
import json
import io
import zipfile
import sqlite3
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright
from providers import OBSERVER

BASE = Path(__file__).resolve().parent


def main():
    with tempfile.TemporaryDirectory() as root:
        proc = subprocess.Popen([sys.executable, str(BASE / 'app.py'), '--port', '8877', '--no-open', '--data', root], stdout=subprocess.PIPE)
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(channel='chrome', headless=True)
                page = browser.new_page(viewport={'width': 1440, 'height': 1000}, device_scale_factor=1)
                errors = []
                page.on('pageerror', lambda err: errors.append(str(err)))
                for _ in range(50):
                    try:
                        urllib.request.urlopen('http://127.0.0.1:8877/api/state', timeout=1)
                        break
                    except Exception:
                        time.sleep(.2)
                page.goto('http://127.0.0.1:8877/')
                page.get_by_text('添加你的第一个直播间', exact=True).wait_for()
                page.locator('#depth-toggle').click()
                assert page.locator('body').get_attribute('data-depth')=='off'
                page.reload()
                assert page.locator('body').get_attribute('data-depth')=='off'
                page.locator('#depth-toggle').click()
                # Every transport stage is actionable and reflects actual state.
                assert page.locator('#pipeline-service').inner_text()=='本机后台已连接'
                page.locator('#focus-toggle').click()
                assert page.locator('body').get_attribute('data-focus')=='on'
                assert not page.locator('.overview-heading').is_visible()
                page.locator('#focus-toggle').click()
                assert page.locator('.overview-heading').is_visible()
                page.locator('[data-pipeline=archive]').click()
                page.locator('#library-count').filter(has_text='共 0 场').wait_for()
                page.locator('[data-view=overview]').click()
                page.locator('[data-pipeline=chat]').click()
                assert page.locator('#view-comments').is_visible()
                page.locator('[data-view=overview]').click()
                page.screenshot(path=str(BASE / 'preview.png'), full_page=True)
                page.get_by_role('button', name='＋ 添加监控账号', exact=True).first.click()
                form = page.locator('#account-form')
                form.locator('[name=name]').fill('测试主播 <script>')
                form.locator('[name=url]').fill('https://live.douyin.com/12345')
                assert form.locator('[name=start_after_save]').is_checked()
                form.locator('[name=start_after_save]').uncheck()
                form.get_by_role('button', name='保存账号', exact=True).click()
                page.locator('.account-name').filter(has_text='测试主播 <script>').wait_for()
                page.get_by_role('button',name='开始监控',exact=True).wait_for()
                assert page.get_by_text('1 个账号尚未开启监控',exact=True).is_visible()
                page.locator('#account-search').fill('不存在的主播')
                assert page.get_by_text('没有符合条件的账号，请调整搜索或筛选条件。',exact=True).is_visible()
                page.locator('#clear-filters').click()
                assert page.locator('#account-search').input_value()==''
                assert not errors, errors
                # No CSRF token => reject mutations.
                response = page.request.post('http://127.0.0.1:8877/api/accounts', data={'name': 'bad'})
                assert response.status == 403
                # Test new chat arrivals, excluding pre-existing history.
                fixture = browser.new_page()
                fixture.set_content('<div id="chat"><div class="comment-item">旧历史</div></div>')
                fixture.evaluate(OBSERVER, {'selector': '.comment-item', 'sessionStart': 0})
                assert fixture.evaluate('window.__captureQueue.length') == 0
                fixture.evaluate('''() => {
                    const e=document.createElement('div'); e.className='comment-item';
                    e.innerHTML='<span class="nickname">用户甲</span><span class="content">新评论</span>';
                    document.querySelector('#chat').appendChild(e);
                }''')
                fixture.wait_for_timeout(200)
                rows=fixture.evaluate('window.__captureQueue')
                assert len(rows)==1 and rows[0]['user']=='用户甲' and rows[0]['text']=='新评论', rows
                fixture.evaluate('''() => {
                    const e=document.createElement('div');e.className='comment-item';
                    e.innerHTML='<div class="webcast-chatroom__room-message">系统安全提示</div>';
                    document.querySelector('#chat').appendChild(e);
                }''')
                fixture.wait_for_timeout(100)
                assert fixture.evaluate('window.__captureQueue.length')==1
                # Add demo through the public API and verify actual media plus CSV downloads.
                token=page.locator('meta[name=csrf-token]').get_attribute('content')
                headers={'X-CSRF-Token':token}
                response=page.request.post('http://127.0.0.1:8877/api/accounts', headers=headers,
                    data={'name':'本地模拟流程', 'platform':'demo', 'config':{'interval':10,'segment_minutes':1,'comments':True}})
                assert response.status==201, response.text()
                aid=response.json()['id']
                assert page.request.post(f'http://127.0.0.1:8877/api/accounts/{aid}/start', headers=headers, data={}).ok
                page.get_by_text('本地模拟流程',exact=True).first.wait_for()
                page.wait_for_timeout(8000)
                data=page.request.get('http://127.0.0.1:8877/api/state').json()
                s=next(s for s in data['sessions'] if s['account_id']==aid)
                assert s['bytes']>1000 and s['comment_count']>0, s
                assert page.locator('.live-card').count()==1
                assert page.locator('.live-timer').is_visible()
                page.screenshot(path=str(BASE / 'preview-recording.png'), full_page=True)
                page.locator('#stop-all').click()
                for _ in range(30):
                    detail=page.request.get(f"http://127.0.0.1:8877/api/sessions/{s['id']}").json()
                    if detail['session']['ended']:
                        break
                    page.wait_for_timeout(500)
                assert detail['session']['status']=='stopped', detail['session']
                assert any(f['name']=='session.json' for f in detail['files']), detail['files']
                csv=page.request.get(f"http://127.0.0.1:8877/api/sessions/{s['id']}/export?type=comments")
                assert csv.ok and '本地测试评论' in csv.text()
                page.locator(f'[data-session="{s["id"]}"]').first.click()
                page.locator('#session-dialog[open]').wait_for()
                assert not page.locator('#recording-video').get_attribute('src')
                page.locator('#prepare-preview').click()
                page.wait_for_function("document.querySelector('#recording-video').readyState >= 1")
                video=page.locator('#recording-video')
                assert video.evaluate('(v)=>v.duration') > 0
                media_url=video.get_attribute('src')
                ranged=page.request.get('http://127.0.0.1:8877'+media_url, headers={'Range':'bytes=0-127'})
                assert ranged.status==206 and len(ranged.body())==128
                invalid=page.request.get('http://127.0.0.1:8877'+media_url, headers={'Range':'bytes=999999999999-'})
                assert invalid.status==416
                video.evaluate('(v)=>{v.muted=true;return v.play()}')
                page.wait_for_timeout(800)
                position=video.evaluate('(v)=>v.currentTime')
                page.wait_for_timeout(3500)
                assert video.get_attribute('src')==media_url
                assert video.evaluate('(v)=>v.currentTime') > position
                page.screenshot(path=str(BASE / 'preview-player.png'), full_page=True)
                page.get_by_role('button',name='数据与弹幕',exact=True).click()
                assert page.locator('.metric-card').count()==3
                for name in ['在线人数趋势','点赞趋势','累计观看趋势']:
                    page.get_by_role('button',name=name,exact=True).click()
                    assert page.get_by_text('平台暂未提供',exact=False).first.is_visible()
                page.get_by_text('本地测试评论',exact=False).first.wait_for()
                # Synthetic metrics belong only to this isolated demo session.
                with sqlite3.connect(Path(root)/'capture.sqlite3') as db:
                    now=time.time()
                    db.executemany('INSERT INTO metrics(session_id,timestamp,offset_ms,online,likes,views,source) VALUES(?,?,?,?,?,?,?)', [
                        (s['id'],now-2,1000,128,0,1000,'demo'),
                        (s['id'],now-1,2000,None,None,None,'demo'),
                        (s['id'],now,3000,96,0,1200,'demo')])
                page.wait_for_function("document.querySelector('.metric-card:nth-child(3) strong')?.textContent==='1,200'")
                assert page.locator('.metric-card:nth-child(1) strong').inner_text()=='96'
                assert page.locator('.metric-card:nth-child(2) strong').inner_text()=='0'
                assert '在线峰值 128' in page.locator('#metric-summary').inner_text()
                for name in ['在线人数趋势','点赞趋势','累计观看趋势']:
                    page.get_by_role('button',name=name,exact=True).click()
                    assert page.locator('#metric-chart svg').is_visible()
                assert '模拟数据' in page.locator('#metric-source').inner_text()
                page.screenshot(path=str(BASE / 'preview-session.png'), full_page=True)
                page.get_by_role('button', name='时间与 AI 导出', exact=True).click()
                assert page.locator('#timeline-summary').inner_text().find('录像分段') >= 0
                page.locator('#alignment-seconds').fill('1.2')
                page.get_by_role('button', name='保存时间校正', exact=True).click()
                page.wait_for_function("document.querySelector('#toast').textContent.includes('时间校正已保存')")
                bundle=page.request.get(f"http://127.0.0.1:8877/api/sessions/{s['id']}/ai-bundle")
                assert bundle.ok and 'zip' in bundle.headers['content-type']
                with zipfile.ZipFile(io.BytesIO(bundle.body())) as archive:
                    manifest=json.loads(archive.read('manifest.json'))
                    assert manifest['timing']['alignment_ms']==1200
                    assert not manifest['videos_included']
                    chat=[json.loads(r) for r in archive.read('comments.jsonl').decode().splitlines()]
                    assert chat and chat[0]['recording_offset_ms']==chat[0]['offset_ms']+1200
                page.screenshot(path=str(BASE / 'preview-ai-alignment.png'), full_page=True)
                page.get_by_role('button',name='数据与弹幕',exact=True).click()
                page.locator('.seek-comment').first.click()
                page.wait_for_function("document.querySelector('#playback-message').textContent.includes('已定位到本段')")
                assert video.evaluate('(v)=>v.currentTime') > 1
                page.get_by_role('button',name='数据与弹幕',exact=True).click()
                page.set_viewport_size({'width':390,'height':844})
                page.wait_for_timeout(200)
                assert page.locator('#session-dialog').evaluate('(d)=>d.scrollWidth <= d.clientWidth+1')
                page.screenshot(path=str(BASE / 'preview-mobile-data.png'), full_page=True)
                page.get_by_role('button',name='时间与 AI 导出',exact=True).click()
                assert page.locator('#session-dialog').evaluate('(d)=>d.scrollWidth <= d.clientWidth+1')
                page.screenshot(path=str(BASE / 'preview-ai-alignment-mobile.png'), full_page=True)
                page.locator('[data-close=session-dialog]').click()
                page.set_viewport_size({'width':390,'height':844})
                page.wait_for_timeout(300)
                page.screenshot(path=str(BASE / 'preview-mobile.png'), full_page=False)
                assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                # Resume creates a new recording; stopping it must preserve the archive.
                first_bytes=sum(f.stat().st_size for f in Path(detail['session']['folder']).glob('*.ts'))
                assert page.request.post(f'http://127.0.0.1:8877/api/accounts/{aid}/start',headers=headers,data={}).ok
                for _ in range(70):
                    snapshot=page.request.get('http://127.0.0.1:8877/api/state').json()
                    next_session=next((x for x in snapshot['sessions'] if x['account_id']==aid and x['id']!=s['id']),None)
                    if next_session and next_session['bytes']>1000:break
                    page.wait_for_timeout(200)
                assert next_session and next_session['bytes']>1000
                page.set_viewport_size({'width':1440,'height':1000})
                page.evaluate('refresh()');page.locator('#stop-all').click()
                for _ in range(50):
                    resumed=page.request.get(f"http://127.0.0.1:8877/api/sessions/{next_session['id']}").json()['session']
                    if resumed['ended']:break
                    page.wait_for_timeout(200)
                assert resumed['status']=='stopped'
                assert sum(f.stat().st_size for f in Path(detail['session']['folder']).glob('*.ts'))==first_bytes
                # Loss of the API must not leave a green, apparently live control panel.
                page.route('**/api/state',lambda route:route.fulfill(status=503,content_type='application/json',body='{"error":"isolated offline test"}'))
                page.evaluate('refresh()')
                assert page.locator('body').get_attribute('data-online')=='false'
                assert page.locator('#pipeline-service').inner_text()=='连接已断开'
                page.unroute('**/api/state');page.evaluate('refresh()')
                assert page.locator('body').get_attribute('data-online')=='true'
                assert not errors, errors
                browser.close()
                print('PASS: pipeline navigation, resume/new session, archive preservation, offline/reconnect, AI bundle, calibration, comment-to-video seek, video decode/play/Range/poll persistence, metric tabs, account form, escaping, CSRF, recording, exports, mobile layout')
        finally:
            proc.terminate()
            proc.wait(timeout=30)


if __name__=='__main__':
    main()
