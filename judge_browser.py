"""Check the Pages preview and a running Docker app without sending a key."""
import argparse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading

from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parent


class PreviewHandler(SimpleHTTPRequestHandler):
    def copyfile(self, source, outputfile):
        try:
            super().copyfile(source, outputfile)
        except (ConnectionResetError, BrokenPipeError):
            # Chromium may stop a partial media request after reading metadata.
            if self.path != '/demo.webm':
                raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--screenshot', type=Path)
    args = parser.parse_args()
    for source in ['review/commitment.json', 'benchmarks/results/agent/live.json']:
        if (ROOT / source).read_bytes() != (ROOT / 'docs' / Path(source).name).read_bytes():
            raise ValueError('Stale preview data')
    handler = partial(PreviewHandler, directory=str(ROOT / 'docs'))
    with ThreadingHTTPServer(('127.0.0.1', 0), handler) as preview, sync_playwright() as pw:
        threading.Thread(target=preview.serve_forever, daemon=True).start()
        browser = pw.chromium.launch()
        try:
            page = browser.new_page(viewport={'width': 1280, 'height': 960})
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            origin = f'http://127.0.0.1:{preview.server_port}/'
            app = 'http://127.0.0.1:8765/'
            page.route('**/*', lambda r: r.continue_() if r.request.url.startswith((origin, app)) else r.abort())
            page.goto(origin)
            loc = page.locator
            expect(loc('#difference')).to_contain_text('$80 less')
            expect(loc('#verify')).to_be_enabled()
            expect(loc('#run option')).to_have_count(6)
            loc('#verify').click()
            expect(loc('#result')).to_contain_text('Exact match')
            if args.screenshot:
                page.screenshot(path=args.screenshot, full_page=True)
            loc('#quote').fill(loc('#quote').input_value().replace('may', 'will'))
            expect(loc('#result')).to_contain_text('Ready')
            loc('#verify').click()
            expect(loc('#result')).to_contain_text('Mismatch')
            loc('#price').click()
            loc('#verify').click()
            expect(loc('#result')).to_contain_text('Exact match')
            loc('#months').press('End')
            expect(loc('#difference')).to_contain_text('Acme Pro costs $120 less')
            for i in range(6):
                loc('#run').select_option(index=i)
                expect(loc('#steps li')).to_have_count(4)
                expect(loc('#summary')).to_contain_text('2 provider attempts')
            loc('summary').click()
            for width in (320, 390, 768, 880, 1280):
                page.set_viewport_size({'width': width, 'height': 880})
                if page.evaluate('document.documentElement.scrollWidth > innerWidth'):
                    raise ValueError(f'Overflow at {width}')
            print('PASS preview, quote changes, calculator, six recorded traces and five viewport widths')
            page.goto(origin + 'watch.html')
            page.wait_for_function('document.querySelector("video").readyState >= 1')
            duration = loc('video').evaluate('video => video.duration')
            if not 98 < duration < 99:
                raise ValueError('Unexpected video duration')
            loc('video').evaluate('video => { video.muted = true; return video.play(); }')
            page.wait_for_function('document.querySelector("video").currentTime > 0.5')
            print('PASS video playback and duration', duration)
            page.goto(app)
            expect(loc('#agent-focus')).to_have_text('Recurring price')
            expect(loc('#review-math')).to_contain_text('$180.00')
            loc('#coach-details summary').click()
            loc('#coach-topic').select_option('cancel')
            loc('#coach-save').click()
            expect(loc('#agent-focus')).to_have_text('Cancellation')
            loc('#agent-action').click()
            loc('#cite-submit').click()
            expect(loc('#cite-status')).to_have_text('Exact quotation found')
            loc('#drawer-close').click()
            loc('#connect-open').click()
            expect(loc('#connection-key')).to_have_attribute('type', 'password')
            expect(loc('#connection-demo')).to_be_disabled()
            if errors:
                raise RuntimeError(errors)
            print('PASS Docker session, calculation, correction, citation and credential panel')
        finally:
            browser.close()
            preview.shutdown()


if __name__ == '__main__':
    main()
