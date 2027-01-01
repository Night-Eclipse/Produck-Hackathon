"""Record a local judge walkthrough. Optional --live adds one production MCP search."""
import argparse
import asyncio
import os
from pathlib import Path
import tempfile
import threading

from playwright.async_api import async_playwright, expect
import server

ROOT = Path(__file__).resolve().parent


async def record(base, temp, live):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        view = {'width': 1440, 'height': 900}
        context = await browser.new_context(viewport=view, record_video_dir=temp, record_video_size=view)

        async def local_only(route):
            if route.request.url.startswith(base + '/'):
                await route.continue_()
            else:
                await route.abort()

        await context.route('**/*', local_only)
        page = await context.new_page()
        await page.goto(base + '/?case=commitment')
        await page.evaluate("""() => {
          const bar = document.createElement('div');
          bar.id = 'demo-caption';
          bar.innerHTML = '<span class="demo-tag">PROOFSEARCH · JUDGE DEMO</span><span class="demo-copy"></span>';
          bar.style.cssText = 'position:fixed;left:0;right:0;bottom:0;min-height:92px;box-sizing:border-box;background:linear-gradient(110deg,#101a2c 0%,#182a43 100%);color:#f8fafc;display:flex;align-items:center;gap:25px;padding:17px 34px;z-index:99999;pointer-events:none;border-top:3px solid #35cbb5;box-shadow:0 -8px 30px #07101d66;font:22px/1.35 system-ui,sans-serif';
          const style = document.createElement('style');
          style.textContent = '#demo-caption .demo-tag{font-size:13px;letter-spacing:1.4px;color:#5eead4;font-weight:800;white-space:nowrap}#demo-caption .demo-copy{font-size:21px;font-weight:550;max-width:1050px}';
          document.head.append(style); document.body.append(bar);
        }""")
        loc = page.locator

        async def caption(value, seconds=3):
            await loc('#demo-caption .demo-copy').evaluate('(el, text) => el.textContent = text', value)
            await page.wait_for_timeout(seconds * 1000)

        async def focus(selector):
            await loc(selector).evaluate("(el) => el.scrollIntoView({block:'center',behavior:'instant'})")

        await expect(loc('#review-math')).to_contain_text('$180.00')
        await caption('Would you choose a $15 plan for a four-month project? The monthly price hides a year-long commitment.', 4)
        await focus('#agent-panel')
        await expect(loc('#agent-focus')).to_have_text('Recurring price')
        await caption('The neural model focused on price. My real concern is cancellation. I can teach this session.', 4)
        await loc('#coach-details summary').click()
        await loc('#coach-topic').select_option('cancel')
        await loc('#coach-save').click()
        await expect(loc('#agent-source')).to_have_text('From your feedback')
        await caption('One correction changes the next step. The terms, quotations and calculation stay unchanged.', 4)
        await loc('#search-submit').click()
        await expect(loc('#coach-details')).not_to_have_attribute('open','')
        await expect(loc('#agent-focus')).to_have_text('Cancellation')
        await focus('#agent-panel')
        await caption('The agent remembers my focus when I repeat the review. No paid calls are needed.', 3)
        await focus('#review-whatif')
        await expect(loc('#remaining-base')).to_have_text('$120.00')
        await caption('Four months paid, $120 still scheduled. The actual exit fee depends on the terms.', 4)
        await loc('#flex-rate').fill('25')
        await expect(loc('#comparison-output')).to_contain_text('$80.00 less')
        await caption('A flexible $25 plan would cost $100 for four months. That is $80 below the full scheduled amount.', 4)
        await loc('#months-paid').fill('8')
        await expect(loc('#comparison-output')).to_contain_text('$20.00 more')
        await caption('At eight months the comparison flips. The flexible plan would cost $20 more.', 3)
        await loc('#months-paid').fill('4')
        await loc('#agent-action').click()
        await expect(loc('#inspector-drawer')).to_be_visible()
        await loc('#cite-submit').click()
        await expect(loc('#cite-status')).to_have_text('Exact quotation found')
        await caption('Check the cancellation wording against its saved snapshot, down to the exact character range.', 3)
        await loc('#cite-quote').fill('You may cancel at no cost.')
        await loc('#cite-submit').click()
        await expect(loc('#cite-res-quotation')).to_have_text('absent')
        await caption('A made-up promise fails the quotation check.', 3)
        await loc('#drawer-close').click()
        await focus('#review-trace')
        async with page.expect_download() as memo:
            await loc('#review-memo-save').click()
        assert '$80.00 less' in Path(await (await memo.value).path()).read_text()
        await caption('Export the cost assumptions and cited passages. The current case is synthetic.', 3)
        await loc('#trial-history summary').click()
        await focus('#trial-history')
        await caption('Three earlier live runs used Produck MCP. Tavily found the page and Firecrawl extracted it. Missing answers remain visible.', 5)
        await loc('#trial-history summary').click()
        await loc('#fault-history summary').click()
        await focus('#fault-history')
        await expect(loc('#fault-status')).to_contain_text('partial')
        await caption('Simulated outage. The fallback spends the second call, so a search snippet cannot justify a decision.', 4)
        await loc('#fault-select').select_option('exa_first')
        await caption('Starting with Exa leaves a call for Firecrawl in this offline test. The two-attempt limit stays in place.', 4)
        await loc('#fault-history summary').click()
        await loc('#mode-local-btn').click()
        await loc('#paste-example').click()
        await loc('#search-submit').click()
        await expect(loc('#review-math')).to_contain_text('$216.00')
        await focus('#local-input')
        await caption('Try your own terms. These two example documents go only to the local server. No provider key is needed.', 4)
        await loc('#terms-text').fill('You may terminate at any time without an exit charge.')
        await loc('#search-submit').click()
        await expect(loc('#review-panel')).to_be_visible()
        await expect(loc('#review-math')).to_be_hidden()
        await focus('#review-findings')
        await caption('Change the exit clause. The calculation disappears because a minimum payment is now uncertain.', 4)
        await focus('.bundle-panel')
        async with page.expect_download() as saved:
            await loc('#bundle-save').click()
        await loc('#bundle-file').set_input_files(await (await saved.value).path())
        await expect(loc('#bundle-status')).to_contain_text('File checked')
        await caption('Save and recheck the evidence offline. ProofSearch verifies the wording and leaves the decision with you.', 4)

        if live:
            await loc('#run-demo').click()
            await expect(loc('#use-host-wrap')).to_be_visible()
            await loc('#use-host').check()
            await loc('#connection-limit').select_option('1')
            await page.wait_for_timeout(2200)
            await loc('#connect-key').click()
            await expect(loc('#connection-demo')).to_be_enabled(timeout=25000)
            await page.wait_for_timeout(2600)
            await loc('#connection-demo').click()
            await caption('Now live. The browser starts one public GitHub Copilot cancellation search through Produck MCP.', 2)
            await expect(loc('#trace-label')).to_contain_text('Produck MCP', timeout=38000)
            await focus('#review-trace')
            async with page.expect_download() as receipt:
                await loc('#trace-save').click()
            import json
            result = json.loads(Path(await (await receipt.value).path()).read_text())
            if (result['mode'] != 'live' or result['usage']['calls'] != 2 or
                    [s['phase'] for s in result['trace']] != ['discover','search','discover','extract'] or
                    not all(s['status']=='ok' for s in result['trace'])):
                raise ValueError('Incomplete live workflow')
            await caption('Open the trace to see discovery, Tavily search and Firecrawl extraction. Only two provider attempts were used.', 5)
            await loc('#connect-open').click()
            await loc('#disconnect-key').click()
            await expect(loc('#connection-report')).to_contain_text('Disconnected')
            await page.wait_for_timeout(2000)
            await loc('#connection-close').click()
            await focus('#review-findings')
            await caption('The session is disconnected. Check cited wording and follow up on open questions before you decide.', 4)
        await context.close()
        video = page.video
        await video.save_as(OUTPUT)
        await browser.close()


if __name__ == '__main__':
    os.environ.pop('PRODUCK_API_KEY', None)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live',action='store_true')
    parser.add_argument('--key-file',type=Path)
    parser.add_argument('--output',type=Path,default=Path('ProofSearch-walkthrough.webm'))
    args = parser.parse_args()
    OUTPUT = args.output
    if OUTPUT.exists():
        parser.error('Choose a new recording file')
    if args.live:
        if not args.key_file or args.key_file.stat().st_mode & 0o077:
            parser.error('Live recording needs a private key file')
        os.environ['PRODUCK_API_KEY'] = args.key_file.read_text().strip()
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temp, server.Server(('127.0.0.1', 0), server.Handler) as app:
        thread = threading.Thread(target=app.serve_forever, daemon=True)
        thread.start()
        try:
            asyncio.run(record('http://127.0.0.1:' + str(app.server_address[1]), temp, args.live))
        finally:
            app.shutdown()
            thread.join()
