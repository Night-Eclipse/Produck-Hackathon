"""Optional browser rehearsal; requires an installed Playwright and Chromium.

Core ProofSearch uses only the standard library. No provider calls are made.
"""
import asyncio
import json
import os
from pathlib import Path
import sys
import threading
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import check_bundle
import engine
import server
from playwright.async_api import async_playwright, expect

async def main():
    os.environ.pop('PRODUCK_API_KEY', None)
    output = ROOT / 'benchmarks/results/continuation'
    output.mkdir(parents=True, exist_ok=True)
    entered, cancelled = threading.Event(), threading.Event()
    original = server.run_search
    def run(request):
        if request['query'] == 'Cancellation probe':
            entered.set()
            if request['_cancelled'].wait(4):
                cancelled.set()
        if request['query'] == 'Markup probe':
            return engine.search(request, [dict(url='https://inert.example/record',
                title='<img src=x onerror="window.injected=true">',
                text='Markup probe text remains inert. <script>window.injected=true</script>', access_status='ok')])
        return original(request)
    checks = []
    with patch.object(server, 'run_search', side_effect=run), server.Server(('127.0.0.1', 0), server.Handler) as app:
        thread = threading.Thread(target=app.serve_forever, daemon=True)
        thread.start()
        try:
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(headless=True)
                context = await browser.new_context(viewport={'width': 1440, 'height': 1000})
                page = await context.new_page()
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                base = 'http://127.0.0.1:' + str(app.server_address[1])
                await context.route('**/*', lambda route: route.continue_() if route.request.url.startswith(base + '/') else route.abort())
                await page.goto(base)
                await expect(page.locator('#review-math')).to_contain_text('$180.00')
                checks.append('landing page opens the synthetic commitment case')
                await page.goto(base + '/?case=battery')
                await page.locator('#status-badge').filter(has_text='status: ok').wait_for()
                assert await page.locator('.evidence-card').count() == 3
                checks.append('battery fixture search')
                async with page.expect_download() as download:
                    await page.locator('#bundle-save').click()
                path = await (await download.value).path()
                bundle = json.loads(path.read_text())
                assert check_bundle.verify(bundle) == 3
                await page.locator('#bundle-file').set_input_files(path)
                await expect(page.locator('#bundle-status')).to_contain_text('File checked · 3/3')
                await page.locator('#quote-audit summary').click()
                await page.locator('#audit-lines').fill('8 hours at −10 °C\n12 hours at −10 °C')
                await expect(page.locator('#audit-report li').first).to_contain_text('Exact · Record 1')
                await expect(page.locator('#audit-report li').last).to_contain_text('Absent')
                checks.append('batch draft quote lookup with exact and absent spans')
                await page.screenshot(path=str(output / 'desktop.png'))
                bundle['records'][0]['evidence']['passage'] += '!'
                try:
                    check_bundle.verify(bundle)
                except ValueError:
                    pass
                else:
                    raise AssertionError('Altered bundle accepted')
                await page.locator('#bundle-file').set_input_files({
                    'name':'changed.json','mimeType':'application/json','buffer':json.dumps(bundle).encode()})
                await expect(page.locator('#bundle-status')).to_contain_text('Record 1 failed')
                checks.append('export, local browser and Python check, altered passage rejection')
                await page.locator('.inspect-cta').first.click()
                await page.locator('#drawer-loading').wait_for(state='hidden')
                assert 'not 12' in await page.locator('#snapshot-active-mark').inner_text()
                await page.locator('#cite-submit').click()
                await page.locator('#cite-status').filter(has_text='Exact quotation found').wait_for()
                assert await page.locator('#cite-res-support').inner_text() == 'not_checked'
                await page.locator('#cite-quote').fill('The Aurora battery lasts 12 hours at −10 °C.')
                await expect(page.locator('#cite-result')).to_be_hidden()
                await page.locator('#cite-submit').click()
                await page.locator('#cite-res-quotation').filter(has_text='absent').wait_for()
                await page.keyboard.press('Escape')
                await page.locator('#inspector-drawer').wait_for(state='hidden')
                checks.append('snapshot, exact quote, fabricated quote, support labels, Escape')
                for scenario, status in [('hostile', 'ok'), ('stale', 'ok'), ('locked', 'failed'), ('partial', 'partial'), ('unicode', 'ok')]:
                    await page.locator('.sample-btn[data-scenario="' + scenario + '"]').click()
                    await page.locator('#search-submit').wait_for(state='visible')
                    await expect(page.locator('#search-submit')).to_be_enabled()
                    assert (await page.locator('#status-badge').inner_text()) == 'status: ' + status
                    if scenario == 'hostile':
                        assert 'possible_prompt_injection' in await page.locator('.evidence-card').first.inner_text()
                    if scenario == 'stale':
                        assert '25 MB' in await page.locator('.card-passage').first.inner_text()
                    if scenario == 'locked':
                        assert await page.locator('.evidence-card').count() == 0
                    checks.append(scenario + ' fixture')
                await page.locator('#query-input').fill('Cancellation probe')
                await page.locator('#search-submit').click()
                for _ in range(100):
                    if entered.is_set(): break
                    await asyncio.sleep(0.02)
                assert entered.is_set()
                await page.locator('#search-cancel').click()
                await page.locator('#state-title').filter(has_text='Search cancelled').wait_for()
                for _ in range(100):
                    if cancelled.is_set(): break
                    await asyncio.sleep(0.02)
                assert cancelled.is_set()
                checks.append('Cancel button reaches backend')
                await page.locator('#query-input').fill('Markup probe')
                await page.locator('#search-submit').click()
                await expect(page.locator('#search-submit')).to_be_enabled()
                assert '<img src=x' in await page.locator('.card-title').first.inner_text()
                assert await page.locator('.card-title img, .card-passage script').count() == 0
                assert not await page.evaluate('Boolean(window.injected)')
                checks.append('hostile HTML rendered as text')
                await page.goto(base + '/?case=commitment')
                await expect(page.locator('#review-math')).to_contain_text('$180.00')
                await expect(page.locator('#review-trace li')).to_have_count(3)
                coverage = page.locator('#review-coverage')
                await expect(coverage).to_contain_text('Monthly price')
                await expect(coverage).to_contain_text('Minimum term')
                await expect(coverage).to_contain_text('Cancellation')
                assert await coverage.locator('.coverage-cited').count() >= 3
                whatif = page.locator('#review-whatif')
                await expect(whatif).to_be_visible()
                await expect(page.locator('#months-paid')).to_have_value('4')
                await expect(page.locator('#paid-base')).to_have_text('$60.00')
                await expect(page.locator('#remaining-base')).to_have_text('$120.00')
                await page.locator('#flex-rate').fill('25')
                await page.locator('#review-panel').evaluate(
                    "(panel) => window.scrollBy({top:panel.getBoundingClientRect().top-74,behavior:'instant'})")
                await page.screenshot(path=str(output / 'research.png'), animations='disabled')
                for invalid in ('', '1.5', '-1', '13'):
                    await page.locator('#months-paid').fill(invalid)
                    await expect(page.locator('#remaining-base')).to_have_text('—')
                    await expect(page.locator('#months-paid')).to_have_attribute('aria-invalid', 'true')
                checks.append('invalid month counts clear scheduled amounts')
                await page.locator('#flex-rate').fill('25')
                await page.locator('#months-paid').fill('6')
                await expect(page.locator('#comparison-output')).to_contain_text('$150.00')
                await expect(page.locator('#comparison-output')).to_contain_text('month 8')
                await page.locator('#flex-rate').fill('bad')
                await expect(page.locator('#comparison-output')).to_contain_text('positive dollar')
                await page.locator('#flex-rate').fill('25')
                checks.append('flexible price comparison, crossover, invalid input')
                await expect(page.locator('#paid-base')).to_have_text('$90.00')
                await expect(page.locator('#remaining-base')).to_have_text('$90.00')
                await page.locator('#months-paid').fill('4')
                async with page.expect_download() as memo_download:
                    await page.locator('#review-memo-save').click()
                memo = (await (await memo_download.value).path()).read_text()
                assert 'Synthetic fixture' in memo and '$60.00' in memo and '$120.00' in memo
                assert '$100.00' in memo and '$80.00 less' in memo
                assert 'Full scheduled base: $180.00' in memo and 'Snapshot digest: Unavailable' not in memo
                assert 'Cited wording' in memo and 'Snapshot offsets:' in memo
                assert 'actual exit fees' in memo or 'actual exit fee' in memo
                assert 'Suggested next question' in memo
                checks.append('cancellation what-if amounts and downloadable reviewer memo')
                history = page.locator('#trial-history')
                await history.locator('summary').click()
                await expect(history.locator('article')).to_have_count(3)
                await expect(history).to_contain_text('Firecrawl · extract')
                await expect(history).to_contain_text('Missing wording')
                await history.locator('summary').click()
                checks.append('archived live receipts and missing issues displayed separately')
                await page.locator('#fault-history summary').click()
                await expect(page.locator('#fault-status')).to_contain_text('partial')
                await page.locator('#fault-select').select_option('exa_first')
                await expect(page.locator('#fault-status')).to_contain_text('2/2 attempts · ok')
                await page.locator('#fault-select').select_option('budget_disabled')
                await expect(page.locator('#fault-status')).to_contain_text('0/2 attempts')
                await page.locator('#fault-history summary').click()
                checks.append('fault panel shows simulated fallback, Exa-first and budget outcomes')
                await coverage.locator('.coverage-link').first.click()
                await expect(page.locator('#inspector-drawer')).to_be_visible()
                await expect(page.locator('#cite-quote')).not_to_be_empty()
                await page.keyboard.press('Escape')
                await expect(page.locator('#inspector-drawer')).to_be_hidden()
                checks.append('requested issues show cited wording and link to exact finding')
                async with page.expect_download() as receipt:
                    await page.locator('#trace-save').click()
                trace = json.loads((await (await receipt.value).path()).read_text())
                assert trace['mode'] == 'fixture' and trace['usage']['calls'] == 0 and len(trace['trace']) == 3
                await page.locator('.finding-link').last.click()
                await page.locator('#cite-submit').click()
                await expect(page.locator('#cite-status')).to_have_text('Exact quotation found')
                await page.keyboard.press('Escape')
                checks.append('review calculation, simulated trace export and cited finding')
                async with page.expect_download() as exported:
                    await page.locator('#bundle-save').click()
                result = json.loads((await (await exported.value).path()).read_text())
                assert check_bundle.verify(result) == 2 and result['findings']
                result['findings'][0]['quote'] += 'changed'
                try:
                    check_bundle.verify(result)
                except ValueError:
                    pass
                else:
                    raise AssertionError('Altered research quote was accepted')
                await page.locator('#bundle-file').set_input_files({
                    'name':'edited.json', 'mimeType':'application/json','buffer':json.dumps(result).encode()})
                await expect(page.locator('#bundle-status')).to_contain_text('review quote failed')
                checks.append('altered review quote rejected by both verifiers')
                await page.locator('[data-scenario="dispute"]').click()
                await expect(page.locator('#review-title')).to_have_text('Different terms found')
                await expect(page.locator('#review-math')).to_be_hidden()
                await expect(page.locator('#review-whatif')).to_be_hidden()
                await expect(page.locator('#months-paid')).to_have_count(0)
                await page.locator('[data-scenario="missing_terms"]').click()
                await expect(page.locator('#review-title')).to_have_text('Insufficient evidence')
                await expect(page.locator('#review-whatif')).to_be_hidden()
                await expect(page.locator('#months-paid')).to_have_count(0)
                await expect(page.locator('#review-trace')).to_contain_text('failed')
                assert await page.locator('#review-coverage .coverage-open').count() >= 1
                for row in await page.locator('#review-coverage .coverage-open').all():
                    await expect(row).to_contain_text('No cited wording')
                checks.append('conflicting prices and open issue in missing terms')
                await page.locator('#mode-live-btn').click()
                await page.locator('#live-research').check()
                await page.locator('#search-submit').click()
                await expect(page.locator('#form-error')).to_contain_text('one public hostname')
                checks.append('live research requires host before network request')
                requests = []
                page.on('request', lambda req: requests.append(req.url) if req.method == 'POST' else None)
                await page.locator('#research-example').click()
                await expect(page.locator('#research-host')).to_have_value('docs.github.com')
                await expect(page.locator('#timeout-ms-input')).to_have_value('30000')
                await expect(page.locator('#form-error')).to_be_hidden()
                assert not requests
                checks.append('live example fills query and budget without execution')
                await page.locator('#research-provider').select_option('exa')
                assert not requests
                checks.append('Exa-first selected without automatic calls')
                await page.locator('#mode-local-btn').click()
                await page.locator('#search-submit').click()
                await expect(page.locator('#form-error')).to_contain_text('Paste')
                await page.locator('#paste-example').click()
                async with page.expect_request('**/v1/search') as posted:
                    await page.locator('#search-submit').click()
                body = (await posted.value).post_data_json
                assert body['mode'] == 'local' and len(body['documents']) == 2
                assert 'search_provider' not in body and 'include_domains' not in body
                await expect(page.locator('#review-math')).to_contain_text('$216.00')
                await expect(page.locator('#trace-label')).to_contain_text('no provider calls')
                await expect(page.locator('#review-origin')).to_contain_text('Supplied text')
                await page.locator('#flex-rate').fill('26.25')
                await expect(page.locator('#comparison-output')).to_contain_text('$105.00')
                await page.locator('#toast').wait_for(state='hidden')
                await page.screenshot(path=str(ROOT / 'benchmarks/results/showcase/local.png'), animations='disabled')
                async with page.expect_download() as saved:
                    await page.locator('#bundle-save').click()
                bundle = json.loads((await (await saved.value).path()).read_text())
                assert bundle['mode']=='local' and check_bundle.verify(bundle)==2
                checks.append('two supplied documents, no web filters or calls, independently verified bundle')
                await page.locator('#terms-text').fill('You can terminate at any time without an exit charge.')
                await expect(page.locator('#review-panel')).to_be_hidden()
                await expect(page.locator('#bundle-save')).to_be_disabled()
                await page.locator('#search-submit').click()
                await expect(page.locator('#review-panel')).to_be_visible()
                await expect(page.locator('#review-math')).to_be_hidden()
                await expect(page.locator('#review-findings')).to_contain_text('without an exit charge')
                checks.append('editing terms clears stale numbers and at-will exit suppresses minimum')
                await page.locator('#mode-live-btn').click()
                await expect(page.locator('#query-input')).to_have_value('')
                await expect(page.locator('#offer-text')).to_have_value('')
                checks.append('leaving document mode clears local question and inputs')
                await page.goto(base + '/?case=commitment')
                await expect(page.locator('#review-title')).to_be_visible()
                await page.set_viewport_size({'width': 390, 'height': 844})
                assert await page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                await page.screenshot(path=str(output / 'mobile.png'), full_page=True)
                checks.append('390px viewport without horizontal overflow')
                await page.locator('#mode-local-btn').click()
                await page.locator('#paste-example').click()
                await page.locator('#search-submit').click()
                await expect(page.locator('#review-math')).to_contain_text('$216.00')
                assert await page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                checks.append('mobile paste and review without horizontal overflow')
                assert not errors, errors
                report = dict(status='passed', browser=browser.version, checks=checks, page_errors=errors,
                              scope='Single headless Chromium, fixtures and supplied synthetic text, same-author delayed cancellation probe; no live provider or cross-browser certification.')
                (output / 'browser.json').write_text(json.dumps(report, indent=2) + '\n')
                print(json.dumps(report, indent=2))
                await browser.close()
        finally:
            app.shutdown()
            thread.join()

asyncio.run(main())
