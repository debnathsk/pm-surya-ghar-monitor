"""Diagnose how the portal behaves from wherever this runs.

Run locally, or via the "Portal diagnostics" workflow to see what a GitHub
runner sees. Prints load timings, blocked or failed requests, how long the
Angular app takes to render, and saves a screenshot per page.

    python scripts/diagnose.py [--timeout 180]
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import time

from playwright.sync_api import sync_playwright

OUT = pathlib.Path("diagnostics")
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
PAGES = {
    "home": "https://pmsuryaghar.gov.in/",
    "consumer": "https://consumer.pmsuryaghar.gov.in/consumer/#/login",
}
ASSET = re.compile(r"\.(css|woff2?|png|jpe?g|svg|ico|gif|ttf)(\?|$)")


def diagnose(page, name: str, url: str, timeout_s: int) -> dict:
    problems: list[dict] = []
    api: list[dict] = []
    slow: list[dict] = []
    started = time.monotonic()

    def on_response(response):
        elapsed = round(time.monotonic() - started, 1)
        if response.status >= 400:
            problems.append({"at": elapsed, "status": response.status,
                             "url": response.url[:140]})
        if "/authenticate/" in response.url:
            api.append({"at": elapsed, "status": response.status,
                        "url": response.url.split("/authenticate/")[-1][:90]})
        if response.url.endswith(".js") and "pmsuryaghar" in response.url:
            slow.append({"at": elapsed, "url": response.url.split("/")[-1][:60]})

    page.on("response", on_response)
    page.on("requestfailed", lambda r: problems.append(
        {"at": round(time.monotonic() - started, 1), "failed": r.failure,
         "url": r.url[:140]}))

    report: dict = {"name": name, "url": url}
    try:
        response = page.goto(url, wait_until="domcontentloaded", timeout=timeout_s * 1000)
        report["http_status"] = response.status if response else None
        report["dom_content_loaded_after_s"] = round(time.monotonic() - started, 1)
    except Exception as exc:  # noqa: BLE001
        report["goto_error"] = f"{type(exc).__name__}: {exc}".splitlines()[0][:200]
        return _finish(page, name, report, problems, api, slow, started)

    # How long until Angular puts real content on the page?
    try:
        page.wait_for_function(
            "() => (document.body.innerText || '').length > 500",
            timeout=timeout_s * 1000,
        )
        report["rendered_after_s"] = round(time.monotonic() - started, 1)
    except Exception as exc:  # noqa: BLE001
        report["render_error"] = f"{type(exc).__name__}: {exc}".splitlines()[0][:200]

    # Then keep watching, so we can tell "slow" from "never".
    for _ in range(6):
        page.wait_for_timeout(10_000)
        if page.evaluate("() => document.querySelectorAll('li[role=menuitem]').length") or \
           page.evaluate("() => document.querySelectorAll('input').length"):
            break
    report["observed_for_s"] = round(time.monotonic() - started, 1)

    return _finish(page, name, report, problems, api, slow, started)


def _finish(page, name, report, problems, api, slow, started) -> dict:
    try:
        text = page.evaluate("() => document.body.innerText || ''")
        report["title"] = page.title()
        report["body_text_length"] = len(text)
        report["body_text_head"] = text[:400]
        report["marquees"] = page.evaluate(
            "() => [...document.querySelectorAll('marquee')].map(m => m.innerText.trim())"
        )
        report["menu_item_count"] = page.evaluate(
            "() => document.querySelectorAll('li[role=menuitem]').length"
        )
        report["input_count"] = page.evaluate("() => document.querySelectorAll('input').length")
        report["button_texts"] = page.evaluate(
            "() => [...document.querySelectorAll('button')].map(b => b.innerText.trim())"
            ".filter(Boolean).slice(0, 12)"
        )
        OUT.mkdir(exist_ok=True)
        page.screenshot(path=str(OUT / f"{name}.png"), full_page=False)
    except Exception as exc:  # noqa: BLE001
        report["capture_error"] = f"{type(exc).__name__}: {exc}".splitlines()[0][:200]

    report["api_calls"] = api
    report["problem_responses"] = problems[:25]
    report["js_chunks_loaded"] = len(slow)
    report["total_s"] = round(time.monotonic() - started, 1)
    return report


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--timeout", type=int, default=180)
    args = parser.parse_args()

    OUT.mkdir(exist_ok=True)
    reports = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(args=["--disable-dev-shm-usage", "--no-sandbox"])
        context = browser.new_context(
            user_agent=UA, viewport={"width": 1440, "height": 1200}, locale="en-IN"
        )
        for name, url in PAGES.items():
            page = context.new_page()
            try:
                reports.append(diagnose(page, name, url, args.timeout))
            finally:
                page.close()
        browser.close()

    payload = json.dumps(reports, indent=2)
    (OUT / "report.json").write_text(payload, encoding="utf-8")
    print(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
