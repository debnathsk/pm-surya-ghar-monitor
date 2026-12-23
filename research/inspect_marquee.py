"""PHASE 1 research: find the data source behind the closure marquee banner."""
import json
import pathlib

from playwright.sync_api import sync_playwright

OUT = pathlib.Path(__file__).parent / "out"
bodies = {}
PHRASE = "Portal is now closed"

with sync_playwright() as p:
    b = p.chromium.launch()
    ctx = b.new_context(user_agent=(
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"))
    page = ctx.new_page()

    def on_response(resp):
        try:
            txt = resp.text()
        except Exception:
            return
        if PHRASE in txt:
            bodies[resp.url] = {"status": resp.status, "len": len(txt),
                                "where": txt.find(PHRASE), "excerpt": txt[max(0, txt.find(PHRASE) - 400):txt.find(PHRASE) + 400]}

    page.on("response", on_response)
    page.goto("https://pmsuryaghar.gov.in/", wait_until="domcontentloaded", timeout=60_000)
    page.wait_for_timeout(10_000)

    marquee = page.evaluate(
        """() => [...document.querySelectorAll('marquee')].map(m => ({
            text: m.innerText.trim(),
            parentStyle: m.parentElement.parentElement.parentElement.getAttribute('style')
        }))"""
    )
    (OUT / "marquee.json").write_text(
        json.dumps({"marquee": marquee, "sources": bodies}, indent=2), encoding="utf-8")
    print("marquee elements:", json.dumps(marquee, indent=2))
    print("\nresponses containing the phrase:")
    for u, v in bodies.items():
        print(f"  {v['status']} {u}  (len {v['len']})")
        print(f"    ...{v['excerpt'][:500]}...")
    b.close()
