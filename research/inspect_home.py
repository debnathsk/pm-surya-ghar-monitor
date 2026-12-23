"""PHASE 1 research: render pmsuryaghar.gov.in and capture DOM + network."""
import json
import pathlib
import re
import sys

from playwright.sync_api import sync_playwright

OUT = pathlib.Path(__file__).parent / "out"
OUT.mkdir(exist_ok=True)

URL = sys.argv[1] if len(sys.argv) > 1 else "https://pmsuryaghar.gov.in/"
TAG = sys.argv[2] if len(sys.argv) > 2 else "home"

calls = []


def main():
    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context(
            user_agent=(
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1440, "height": 2000},
        )
        page = ctx.new_page()

        def on_response(resp):
            u = resp.url
            if re.search(r"\.(js|css|woff2?|png|jpg|svg|ico|gif)(\?|$)", u):
                return
            body = None
            try:
                if "json" in (resp.headers.get("content-type") or ""):
                    body = resp.text()[:4000]
            except Exception:
                pass
            calls.append(
                {"status": resp.status, "method": resp.request.method, "url": u, "body": body}
            )

        page.on("response", on_response)
        page.goto(URL, wait_until="networkidle", timeout=90_000)
        page.wait_for_timeout(4000)

        (OUT / f"{TAG}.dom.html").write_text(page.content(), encoding="utf-8")
        (OUT / f"{TAG}.text.txt").write_text(
            page.evaluate("document.body.innerText"), encoding="utf-8"
        )
        (OUT / f"{TAG}.network.json").write_text(
            json.dumps(calls, indent=2), encoding="utf-8"
        )
        page.screenshot(path=str(OUT / f"{TAG}.png"), full_page=True)

        links = page.evaluate(
            """() => [...document.querySelectorAll('a,button')].map(e => ({
                tag: e.tagName, text: (e.innerText||'').trim().slice(0,80),
                href: e.getAttribute('href'), routerLink: e.getAttribute('ng-reflect-router-link'),
                disabled: e.disabled === true || e.hasAttribute('disabled'),
                cls: (e.className||'').toString().slice(0,80)
            })).filter(e => e.text)"""
        )
        (OUT / f"{TAG}.controls.json").write_text(json.dumps(links, indent=2), encoding="utf-8")
        print(f"captured {TAG}: {len(calls)} non-asset responses, {len(links)} controls")
        b.close()


main()
