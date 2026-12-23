"""PHASE 1 research: capture the public OAuth bootstrap request the portal uses."""
import json
import pathlib

from playwright.sync_api import sync_playwright

OUT = pathlib.Path(__file__).parent / "out"
reqs = []

with sync_playwright() as p:
    b = p.chromium.launch()
    ctx = b.new_context(user_agent=(
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"))
    page = ctx.new_page()

    def on_request(req):
        if "/authenticate/" not in req.url:
            return
        reqs.append({
            "method": req.method,
            "url": req.url,
            "headers": dict(req.headers),
            "post_data": (req.post_data or "")[:1000],
        })

    page.on("request", on_request)
    page.goto("https://pmsuryaghar.gov.in/", wait_until="domcontentloaded", timeout=60_000)
    page.wait_for_timeout(8000)
    (OUT / "auth.requests.json").write_text(json.dumps(reqs, indent=2), encoding="utf-8")
    for r in reqs:
        print(r["method"], r["url"])
        print("  headers:", json.dumps(r["headers"], indent=4)[:1200])
        print("  post:", r["post_data"][:400])
        print()
    b.close()
