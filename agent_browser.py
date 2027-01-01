"""Offline browser acceptance test for the session learner."""
from pathlib import Path
import json
import os
import threading
from playwright.sync_api import sync_playwright, expect
import server

OUT = Path(__file__).resolve().parent/'benchmarks/results/agent'


def main():
    os.environ.pop('PRODUCK_API_KEY',None)
    OUT.mkdir(parents=True,exist_ok=True)
    checks,errors,posts = [],[],[]
    with server.Server(('127.0.0.1',0),server.Handler) as app, sync_playwright() as pw:
        thread = threading.Thread(target=app.serve_forever,daemon=True)
        thread.start()
        browser=pw.chromium.launch(headless=True)
        try:
            origin='http://127.0.0.1:'+str(app.server_port)
            def new_page():
                page = browser.new_page(viewport={'width':1400,'height':950})
                page.route('**/*',lambda route:route.continue_() if route.request.url.startswith(origin+'/') else route.abort())
                page.on('pageerror',lambda e:errors.append(str(e)))
                page.on('request',lambda req:posts.append(req.url) if req.method=='POST' else None)
                page.goto(origin)
                expect(page.locator('#agent-focus')).to_be_visible()
                return page
            page=new_page()
            loc=page.locator
            expect(loc('#agent-focus')).to_have_text('Recurring price')
            expect(loc('#review-math')).to_contain_text('$180.00')
            checks.append('model focus and fixed calculation')
            page.screenshot(path=OUT/'workspace.png')
            loc('#coach-details summary').click()
            loc('#coach-topic').select_option('cancel')
            before=len(posts)
            loc('#coach-save').click()
            expect(loc('#agent-source')).to_have_text('From your feedback')
            expect(loc('#agent-focus')).to_have_text('Cancellation')
            expect(loc('#review-math')).to_contain_text('$180.00')
            assert posts[before:]==[origin+'/v1/coach']
            checks.append('one correction, no search or recalculation')
            loc('#agent-panel').evaluate("e=>e.scrollIntoView({block:'center'})")
            page.wait_for_timeout(250)
            page.screenshot(path=OUT/'coaching.png')
            with page.expect_download() as download:
                loc('#coach-export').click()
            example = json.loads(download.value.path().read_text())
            assert example=={'query':loc('#query-input').input_value(),'topic':'cancel'}
            checks.append('explicit export has only question and topic')
            loc('#agent-action').click()
            loc('#cite-submit').click()
            expect(loc('#cite-status')).to_have_text('Exact quotation found')
            checks.append('inspect suggestion and verify exact quote')
            loc('#drawer-close').click()
            page.reload()
            expect(loc('#agent-focus')).to_have_text('Cancellation')
            checks.append('repeat uses session feedback')
            other=new_page()
            expect(other.locator('#agent-focus')).to_have_text('Recurring price')
            other.close()
            checks.append('independent browser context stays unchanged')
            page.set_viewport_size({'width':390,'height':844})
            loc('#coach-details summary').click()
            loc('#agent-panel').evaluate("e=>e.scrollIntoView({block:'center'})")
            page.wait_for_timeout(250)
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.screenshot(path=OUT/'mobile.png')
            checks.append('390px correction layout')
            loc('#coach-reset').click()
            expect(loc('#agent-source')).to_have_text('Neural topic model')
            expect(loc('#coach-reset')).to_be_hidden()
            checks.append('reset restores model')
            page.goto(origin+'/?case=missing_terms')
            expect(loc('#agent-action')).to_have_text('Copy question')
            checks.append('missing evidence leads to a question')
            page.goto(origin+'/?case=dispute')
            expect(loc('#agent-action')).to_have_text('Compare passages')
            checks.append('conflicting evidence prompts comparison')
            assert not errors
            (OUT/'browser.json').write_text(json.dumps(dict(checks=checks,passed=True,offline=True),indent=2))
            print(len(checks),'passed')
        finally:
            browser.close()
            app.shutdown()
            thread.join()


if __name__=='__main__':
    main()
