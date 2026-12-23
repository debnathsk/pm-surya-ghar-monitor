"""PHASE 1 research: follow the consumer 'Apply Now' / 'Consumer Login' workflow."""
import json
import pathlib
import re

from playwright.sync_api import sync_playwright

OUT = pathlib.Path(__file__).parent / "out"
OUT.mkdir(exist_ok=True)

ASSET = re.compile(r"\.(js|css|woff2?|png|jpe?g|svg|ico|gif|ttf)(\?|$)")
calls = []
navs = []


def hook(page, label):
    def on_response(resp):
        if ASSET.search(resp.url):
            return
        body = None
        try:
            if "json" in (resp.headers.get("content-type") or ""):
                body = resp.text()[:3000]
        except Exception:
            pass
        calls.append({"from": label, "status": resp.status,
                      "method": resp.request.method, "url": resp.url, "body": body})

    page.on("response", on_response)
    page.on("framenavigated", lambda f: navs.append({"from": label, "url": f.url}))


def capture(pg, label):
    try:
        pg.wait_for_timeout(3000)
        (OUT / f"{label}.dom.html").write_text(pg.content(), encoding="utf-8")
        (OUT / f"{label}.text.txt").write_text(
            pg.evaluate("document.body.innerText"), encoding="utf-8")
        pg.screenshot(path=str(OUT / f"{label}.png"), full_page=True)
        ctrl = pg.evaluate(
            """() => [...document.querySelectorAll('a,button,input,select')].map(e => ({
                tag: e.tagName, type: e.getAttribute('type'),
                text: (e.innerText || e.value || '').trim().slice(0,80),
                name: e.getAttribute('formcontrolname') || e.getAttribute('name'),
                placeholder: e.getAttribute('placeholder'),
                href: e.getAttribute('href'),
                disabled: e.disabled === true || e.hasAttribute('disabled')
            })).filter(e => e.text || e.name || e.placeholder)"""
        )
        (OUT / f"{label}.controls.json").write_text(json.dumps(ctrl, indent=2), encoding="utf-8")
        print(f"[{label}] url={pg.url}")
        return True
    except Exception as e:
        print(f"[{label}] capture failed: {e}")
        return False


with sync_playwright() as p:
    b = p.chromium.launch()
    ctx = b.new_context(
        user_agent=("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
        viewport={"width": 1440, "height": 1200},
    )
    popups = []
    ctx.on("page", lambda pg: popups.append(pg))

    page = ctx.new_page()
    hook(page, "home")
    page.goto("https://pmsuryaghar.gov.in/", wait_until="domcontentloaded", timeout=60_000)
    page.wait_for_selector("text=Apply Now", state="attached", timeout=60_000)
    page.wait_for_timeout(2500)

    # Dump every menu item that has no href -> these are JS commands.
    menu = page.evaluate(
        """() => [...document.querySelectorAll('li[role=menuitem]')].map(li => ({
            label: li.getAttribute('aria-label'), id: li.id,
            href: (li.querySelector('a')||{}).getAttribute ? li.querySelector('a').getAttribute('href') : null
        }))"""
    )
    (OUT / "menu.json").write_text(json.dumps(menu, indent=2), encoding="utf-8")

    target = next((m for m in menu if (m["label"] or "").strip() == "Apply Now"), None)
    print("Apply Now menuitem:", target)

    if target:
        page.evaluate(
            "id => document.querySelector(`#${CSS.escape(id)} a`).click()", target["id"]
        )
        page.wait_for_timeout(9000)

    capture(page, "after_apply_click")
    for i, pg in enumerate(popups):
        hook(pg, f"popup{i}")
        capture(pg, f"popup{i}")

    (OUT / "apply.network.json").write_text(json.dumps(calls, indent=2), encoding="utf-8")
    (OUT / "apply.navs.json").write_text(json.dumps(navs, indent=2), encoding="utf-8")
    print("navs:", json.dumps(navs, indent=2)[:2000])
    b.close()
