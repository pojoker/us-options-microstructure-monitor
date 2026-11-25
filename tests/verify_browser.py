"""Exercise the UI in Chromium using a private copy of the backfilled history."""
import argparse
import shutil
import tempfile
from pathlib import Path
from threading import Thread

from playwright.sync_api import expect, sync_playwright

from app import make_server
from data_engine.service import DashboardService
from data_engine.storage import Storage
from tests.test_engine import CHAIN, FakeSources, NOW


def check_browser(origin, screenshot_dir):
    errors = []
    with sync_playwright() as pw, pw.chromium.launch() as browser:
        for width, height in ((1440, 1000), (390, 844), (320, 750)):
            page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=1)
            if width == 1440:
                page.clock.install()
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(origin, wait_until="networkidle")
            expect(page.locator("#active-date")).to_contain_text("实时最新")
            expect(page.locator("canvas")).to_have_count(3)
            expect(page.locator(".indicator-range")).to_have_count(14)
            expect(page.locator(".scenario-btn")).to_have_count(5)
            expect(page.locator("#stage-cards .stage-card")).to_have_count(4)
            expect(page.locator("input[type=checkbox]")).to_have_count(9)
            expect(page.locator("#live-spx-pcr")).to_contain_text("1.40")
            assert page.evaluate("document.documentElement.scrollWidth === innerWidth"), width
            if screenshot_dir:
                page.evaluate("document.fonts.ready")
                page.screenshot(path=screenshot_dir / f"options-monitor-{width}.png", full_page=True)
            if width == 1440:
                with page.expect_response(lambda response: response.url.endswith("/api/dashboard")) as automatic:
                    page.clock.fast_forward(60000)
                assert automatic.value.ok

            for tab in page.get_by_role("tab").all():
                tab.click()
                expect(tab).to_have_attribute("aria-selected", "true")
                assert page.locator("#history-chart").evaluate("(node) => !!Chart.getChart(node)")
            point = page.locator("#history-chart").evaluate("""node => {
                const chart = Chart.getChart(node);
                return {x: chart.scales.x.getPixelForValue(6), y: (chart.chartArea.top + chart.chartArea.bottom) / 2,
                        date: chart.data.labels[6]};
            }""")
            page.locator("#history-chart").click(position={"x": point["x"], "y": point["y"]})
            expect(page.locator("#active-date")).to_contain_text(point["date"])
            expect(page.locator(".monitor-header")).to_have_attribute("data-mode", "replay")
            page.locator("#previous-date").click()
            assert point["date"] not in page.locator("#active-date").inner_text()
            page.locator("#next-date").click()
            expect(page.locator("#active-date")).to_contain_text(point["date"])
            page.locator("#replay-range").press("Home")
            earliest = page.locator("#replay-date").input_value()
            assert earliest < point["date"]
            page.locator("#replay-date").select_option(point["date"])
            expect(page.locator("#active-date")).to_contain_text(point["date"])

            page.locator(".history-details summary").click()
            assert page.locator("#daily-rows tr").count() >= 35
            first_row = page.locator("#daily-rows tr").first
            first_row.get_by_role("button").click()
            expect(page.locator("#active-date")).to_contain_text(first_row.get_attribute("data-date"))
            assert page.evaluate("document.documentElement.scrollWidth === innerWidth"), width
            page.locator(".history-details summary").click()

            with page.expect_response(lambda response: "/api/refresh" in response.url) as refresh:
                page.locator("#refresh").click()
            assert refresh.value.ok
            expect(page.locator("#active-date")).to_contain_text("历史回放")
            page.locator("#auto-refresh").uncheck()
            assert not page.locator("#auto-refresh").is_checked()

            slider = page.locator("#range-vix")
            slider.press("End")
            expect(page.locator(".monitor-header")).to_have_attribute("data-mode", "whatif")
            page.locator("#btn-reset").click()
            expect(page.locator(".monitor-header")).to_have_attribute("data-mode", "replay")

            page.locator('#num-vix').fill("32.3")
            page.locator('#num-vix').press("Tab")
            page.locator("#btn-save").click()
            expect(page.locator("#source-vix")).to_have_text("手动")
            expect(page.locator("#num-vix")).to_have_value("32.3")
            page.locator("#clear-override").click()
            expect(page.locator("#source-vix")).to_have_text("EOD")

            page.locator('[data-scenario="stage3_ext"]').click()
            expect(page.locator("#stress-score")).to_have_text("99")
            expect(page.locator("#macro-defense-pill")).to_be_visible()
            page.locator("#open-provenance").click()
            expect(page.locator("#provenance-dialog")).to_be_visible()
            expect(page.locator('[id^="prov-"]')).to_have_count(14)
            expect(page.locator("#prov-vix")).to_contain_text("压力测试")
            page.keyboard.press("Escape")
            page.locator("#go-live").click()
            expect(page.locator(".monitor-header")).to_have_attribute("data-mode", "live")
            assert page.evaluate("Object.keys(Chart.instances).length === 3"), width
            assert page.evaluate("document.documentElement.scrollWidth === innerWidth"), width
            page.close()
            print(f"Chromium {width}×{height}: replay, 5 chart tabs, sliders, override save/clear, provenance, no page overflow")

    assert not errors, errors
    print("0 browser console errors")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        storage = Storage(folder)
        shutil.copyfile(args.data_dir / "history.jsonl", storage.history_file)
        service = DashboardService(storage, FakeSources(), lambda *_: dict(CHAIN), lambda: NOW)
        service.refresh_quotes()
        service.refresh_chain()
        with make_server(service, 0) as server:
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                check_browser(f"http://127.0.0.1:{server.server_port}", args.screenshots)
            finally:
                server.shutdown()
                worker.join()


if __name__ == "__main__":
    main()
