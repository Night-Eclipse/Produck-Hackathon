"""Exercise the judge flow in Chromium. Default is offline, optional live mode uses one search."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import threading
from unittest.mock import patch

from playwright.sync_api import sync_playwright, expect
import providers
import server

ROOT = Path(__file__).resolve().parent
OUT = ROOT / 'benchmarks/results/studio'


def verify(key, live):
    checks = []
    errors = []
    os.environ.pop('PRODUCK_API_KEY', None)

    def stub_search(request):
        if request['_provider_key'] != key:
            raise ValueError('Missing tab credential')
        doc = dict(title='Subscription billing', url='https://docs.github.com/billing',
                   text='Subscriptions renew monthly. Cancellation does not trigger a refund.', role='primary')
        trace = [dict(phase=phase, provider=provider, status='ok', elapsed_ms=1)
                 for phase, provider in [('discover','tavily'), ('search','tavily'), ('discover','firecrawl'), ('extract','firecrawl')]]
        return [doc], [], 2, [], trace

    with ExitStack() as stack:
        if not live:
            stack.enter_context(patch.object(providers, 'probe_routes', side_effect=lambda k: dict(
                verified=k == key, routes={r: k == key for r in ('tavily','exa','firecrawl')})))
            stack.enter_context(patch.object(providers, 'research_search', side_effect=stub_search))
        app = stack.enter_context(server.Server(('127.0.0.1',0),server.Handler))
        threading.Thread(target=app.serve_forever,daemon=True).start()
        stack.callback(app.shutdown)
        base = 'http://127.0.0.1:' + str(app.server_address[1])
        pw = stack.enter_context(sync_playwright())
        browser = pw.chromium.launch(headless=True)
        stack.callback(browser.close)
        ctx = browser.new_context(viewport={'width':1360,'height':930})
        ctx.route('**/*', lambda r:r.continue_() if r.request.url.startswith(base + '/') else r.abort())
        page = ctx.new_page()
        page.on('pageerror',lambda _:errors.append(True))
        page.set_default_timeout(40000 if live else 6000)
        loc = page.locator
        page.goto(base)
        expect(loc('#review-math')).to_contain_text('$180.00')
        page.wait_for_timeout(200)
        if not live:
            page.screenshot(path=OUT/'desktop.png')
        loc('#run-demo').click()
        expect(loc('#connection')).to_be_visible()
        checks.append('setup from home')
        if not live:
            page.screenshot(path=OUT/'connection.png')
            loc('#connection-key').fill('invalid-synthetic-key')
            loc('#test-connection').click()
            expect(loc('#connection-report')).to_contain_text('No route verified')
            checks.append('rejected key')
        loc('#connection-key').fill(key)
        loc('#test-connection').click()
        expect(loc('#connection-report')).to_contain_text('Route check passed',timeout=25000)
        assert not app.vault.sessions
        checks.append('test leaves no session')
        loc('#connection-limit').select_option('1')
        loc('#connect-key').click()
        expect(loc('#connection-demo')).to_be_enabled(timeout=25000)
        expect(loc('#connection-key')).to_have_value('')
        assert len(app.vault.sessions)==1
        token = next(iter(app.vault.sessions))
        checks.append('connect clears password')
        other = ctx.new_page()
        other.goto(base)
        expect(other.locator('#connect-label')).to_have_text('Connect Produck')
        other.close()
        checks.append('independent tab')
        with page.expect_response('**/v1/search',timeout=40000) as demo:
            loc('#connection-demo').click()
        response = demo.value.json()
        if live:
            print('Live topics', [(i['label'],bool(i['evidence_id'])) for i in response['review']['coverage']])
            print('Cancellation wording present', any('cancel' in f['quote'].lower() for f in response['review']['findings']))
        expect(loc('#trace-label')).to_contain_text('Produck MCP',timeout=39000)
        expect(loc('#review-trace li')).to_have_count(4)
        assert loc('.evidence-card').count() > 0
        checks.append('demo shows evidence and four MCP steps')
        with page.expect_download() as export:
            loc('#trace-save').click()
        raw = export.value.path().read_text()
        receipt = json.loads(raw)
        assert receipt['mode']=='live' and receipt['usage']['calls']==2
        assert all(s['status']=='ok' for s in receipt['trace'])
        assert [s['phase'] for s in receipt['trace']]==['discover','search','discover','extract']
        checks.append('downloaded trace')
        if not live:
            expect(loc('.coverage-title')).to_contain_text('cited')
            loc('#review-coverage .link-btn').click()
            assert 'Minimum term' in loc('#query-input').input_value()
            assert len(app.vault.sessions)==1 and next(iter(app.vault.sessions.values())).remaining==0
            checks.append('follow-up draft with no automatic execution')
        storage = page.evaluate('JSON.stringify([localStorage,sessionStorage])')
        assert all(secret not in raw+page.content()+storage+page.url for secret in (key,token))
        checks.append('no credential in trace, DOM, URL or web storage')
        loc('#connect-open').click()
        expect(loc('#connection-demo')).to_be_disabled()
        checks.append('session allowance exhausted')
        loc('#disconnect-key').click()
        expect(loc('#connection-report')).to_contain_text('Disconnected')
        assert not app.vault.sessions
        checks.append('revoked on disconnect')
        loc('#connection-close').click()
        if not live:
            page.emulate_media(reduced_motion='reduce')
            assert page.evaluate('getComputedStyle(document.documentElement).scrollSnapType')=='none'
            checks.append('reduced motion')
            page.goto(base)
            for width in [320,360,390,430,600,768,912,1024,1280]:
                page.set_viewport_size(dict(width=width,height=844))
                expect(loc('#review-math')).to_contain_text('$180.00')
                page.wait_for_timeout(200)
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), width
                if width==390:
                    page.screenshot(path=OUT/'mobile.png')
                loc('#connect-open').click()
                assert loc('#connection').evaluate('(d)=>d.scrollWidth<=d.clientWidth'), width
                page.keyboard.press('Escape')
                checks.append(f'workspace and dialog at {width}px')
        assert not errors
        return dict(live=live, issues=[dict(label=i['label'],cited=bool(i['evidence_id'])) for i in response['review']['coverage']], checks=checks, trace=receipt['trace'] if live else [], passed=True)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--live',action='store_true')
    p.add_argument('--key-file',type=Path)
    args=p.parse_args()
    if args.live and (not args.key_file or args.key_file.stat().st_mode & 0o077):
        p.error('Live mode needs a private key file')
    OUT.mkdir(parents=True,exist_ok=True)
    result=verify(args.key_file.read_text().strip() if args.live else 'test-only-synthetic-key',args.live)
    (OUT/('browser-live.json' if args.live else 'browser.json')).write_text(json.dumps(result,indent=2))
    print(len(result['checks']),'passed')
