# PHASE 1 — Portal Research Findings

Inspection performed: 2026-12-22 / 2026-12-23 IST, from a residential Indian IP,
using headless Chromium (Playwright) plus plain HTTPS requests.
Raw captures are in `research/out/` (DOM, innerText, network logs, screenshots).

---

## 1. Site architecture

| Property | Finding |
|---|---|
| Public site | `https://pmsuryaghar.gov.in/` — Angular 17 SPA, hash routing (`/#/benefits`) |
| HTML shell | 5,670 bytes, body is just `<app-root></app-root>`. **No content is server-rendered.** |
| Consumer app | `https://consumer.pmsuryaghar.gov.in/consumer/#/login` — separate Angular SPA |
| Other roles | `vendor.`, `discom.`, `admin.`, `govbuild.`, `partner.` subdomains |
| API gateway | `https://<host>/authenticate/api/verifyAccess/website/...` |
| Identity | Keycloak — realm `mnre-prod-realm`, client `auth-ms-client` |
| Front end CDN | CloudFront + AWS WAF |
| Build fingerprint today | `main.677b5b4f67c9eea8.js`, header chunk `5167.92faba11b89b4c8e.js` |

**Consequence:** a plain `requests` + BeautifulSoup fetch of the homepage returns
zero status information. JavaScript rendering is mandatory, so Playwright is a
requirement rather than an option.

## 2. Consumer registration entry point

Traced by clicking the real menu item (the anchor has no `href`; it is a PrimeNG
command handler, so URL guessing does not find it):

```
pmsuryaghar.gov.in  →  menu "Consumer" → "Apply Now"
   → window.open("https://consumer.pmsuryaghar.gov.in/consumer/#/login")
```

That page renders the real entry form, titled **"Apply For Rooftop Solar"**:

- `Mobile Number` input (prefix +91)
- `Human Check` — server-generated image CAPTCHA
  (`POST /authenticate/api/captcha/generate-captcha`, returns a base64 PNG)
- Guidelines acceptance checkbox
- `Verify` button — **rendered `disabled`** until the form is valid

It also lists the 6-step application process (mobile OTP → profile → vendor
choice → "Apply for Solar Rooftop" with state/district/DISCOM/consumer number →
feasibility → installation).

### Where the actual gate sits

The step that is actually blocked is **"Apply for Solar Rooftop"**, which lives
*behind* mobile-OTP authentication. Reaching it requires solving a CAPTCHA and
receiving an SMS OTP on a real consumer's number.

This is out of bounds. It would mean defeating a CAPTCHA and automating
authentication, and it would need your personal mobile number stored as a
secret. **The monitor will not attempt it.** Everything below is observable
without authenticating.

## 3. The CLOSED indicators (exact strings)

### Indicator A — hardcoded header marquee

Rendered on **both** `pmsuryaghar.gov.in` and `consumer.pmsuryaghar.gov.in`:

```html
<div style="background-color: #ec942c; padding: 7px;" class="ng-star-inserted">
  <div class="container-fluid">
    <div class="mb-0" style="font-size: 20px; color: #fff;">
      <marquee style="height: 22px;">
        Portal is now closed for accepting new Applications.
        Once the slots are available, notification will be published.
      </marquee>
    </div>
  </div>
</div>
```

I grepped the header component bundle (`5167.92faba11b89b4c8e.js`, 10.2 MB).
The string is **compiled into the bundle as a literal**, emitted by
`ɵɵtext(25, " Portal is now closed for accepting new Applications. ...")`.
There is exactly one `marquee` in the bundle and **no `*ngIf` alternate text**.

This matters a lot: the banner is not CMS content. MNRE cannot remove it without
**rebuilding and redeploying the Angular front end**, which changes the bundle
hashes. So the disappearance of this `<marquee>` is a high-signal event, not a
content edit someone could fat-finger.

### Indicator B — announcements API (CMS-driven, independent of A)

`GET /authenticate/api/verifyAccess/website/api/announcements` → JSON array of
HTML strings. Current contents include:

```
"Portal is now closed for accepting new Applications. Once the slots are available, notification will be published."
"PMSG:MBY PM Surya Ghar Muft Bijli Yojana: New applications paused, MNRE taking steps to remove stagnant applications to provide space for applicants. <a href=...>Click here</a>"
"New vendor registration for all categories (State, Multi-State and National) under PM Surya Ghar: Muft Bijli Yojana has been closed."
```

This is admin-editable, so it can change **before** a front end redeploy. A and B
are genuinely independent channels: one is a build artifact, the other is
database content.

### Indicator C — "What's New" notices

`GET /authenticate/api/verifyAccess/website/api/WhatsNewNotification/getNotificationList`

Confirms the policy context (and that this is a deliberate pause, not an outage):

- 2026-12-21 — "OM — Rationalization of application timelines and phased archiving of inactive applications"
- 2026-12-18 — "New applications paused, MNRE taking steps to remove stagnant applications to provide space for applicants" ([PIB PRID 2351419](https://www.pib.gov.in/PressReleasePage.aspx?PRID=2351419&V=8&reg=48&lang=2))
- 2026-11-23 — "Implementation of phased archiving of inactive applications"

The stated mechanism is: MNRE is archiving stagnant applications **to free up
slots**, then new applications resume. That is consistent with "Once the slots
are available, notification will be published."

### Indicator D — live counters (context only, never a status source)

`GET /authenticate/api/verifyAccess/website/api/dashboard/info?stateId=NT`

```json
{"applicationCount":9531102,"houseHoldNumber":7484395,"installationCount":6376568,
 "installationCapacity":21863496.086,"subsidyAmount":395220955237.2,"stateId":"NT"}
```

`GET .../api/dashboard/details`

```json
{"totalNoOfRegistrations":14343089,"totalNoOfApplications":3157993,
 "capacityInPipeline":1388.66,"totalSubsidyReleased":736.6,
 "totalUniqueVendorsReg":6196,"totalDiscomsOnBoard":88}
```

Note the numbers you have been watching move: `applicationCount` is labelled
**"Updated Daily"** on the page, and MNRE is *archiving* applications right now,
so it can move in either direction for reasons unrelated to new intake.
**These counters are reported as context in notifications but never used to
decide OPEN/CLOSED.**

## 4. State and DISCOM selection

`GET .../api/discom/getStateDistrict` returns all 36 states/UTs with districts,
unauthenticated, and it works normally today. DISCOM selection happens *after*
OTP login, inside "Apply for Solar Rooftop".

There is no evidence of per-state or per-DISCOM registration windows: the
closure banner is national, on every page, for every visitor. **Detection is
therefore national-level.** If MNRE later reopens state-by-state, this monitor
would see the national banner change, which is still the right trigger for
"go look at the portal now".

## 5. Technical restrictions found

0. **The portal is geo-restricted to India.** Confirmed from a GitHub-hosted
   runner on 2026-12-23: both hosts return

   ```
   403 ERROR - The request could not be satisfied.
   The Amazon CloudFront distribution is configured to block access from your country.
   ```

   This was not visible during the original research, which ran from an Indian
   residential IP. It is the single most consequential finding for deployment:
   the monitor must execute from inside India, which rules out GitHub-hosted
   runners entirely. See `docs/self-hosted-runner.md`. Reproduce with the
   "Portal diagnostics" workflow.

1. **WAF also blocks non-browser clients.** `curl` against
   `consumer.pmsuryaghar.gov.in` returns CloudFront `403 Request blocked`,
   while headless Chromium gets `200`. The apex domain tolerates `curl` for
   static files but the APIs do not.

2. **The APIs are protected by client-side crypto, and I did not reverse it.**
   Every API call carries two headers the Angular app computes in JS:

   - `Authorization: Bearer <JWT>` from `POST /authenticate/OAuth/t/g`, whose
     request body is `crd=<AES-encrypted client credential blob>`
   - `x-ts: <base64>:<base64>` — a per-request signed/encrypted token

   Reimplementing `crd` and `x-ts` in Python would mean extracting the embedded
   key from obfuscated bundle code. That is circumventing an access-control
   mechanism and it is explicitly off the table. **The monitor loads the real
   pages in a real browser and reads the site's own responses**, which is
   ordinary visiting, no forged credentials.

3. **No `robots.txt`.** Both hosts return the SPA shell for `/robots.txt`
   (200 on the apex, 403 on the consumer host). No crawl directives exist to
   violate; one page load per 5 minutes is well below any reasonable threshold.

4. **`networkidle` never settles** on these pages (chat widget / ArcGIS keep
   polling). Waiting on it times out at 90 s. The checker must wait on specific
   DOM selectors instead.

5. **No public endpoint exposes a registration-open flag.** There is no
   `isPortalOpen`-style field anywhere in the unauthenticated surface. The
   banner and the announcements list are genuinely the best available signals.

## 6. Proposed detection strategy

Four signals per check, collected from two independent page loads
(apex homepage + consumer login page) in one browser session:

| # | Signal | Source | Role |
|---|---|---|---|
| A | header `<marquee>` text | rendered DOM, both hosts | closure evidence (build-level) |
| B | announcements payload | the page's own API response | closure evidence (CMS-level) |
| C | registration entry point health | "Apply For Rooftop Solar" + mobile input + CAPTCHA + Verify button present on consumer login | reachability precondition |
| D | structural sanity markers | app shell hydrated, menu rendered, dashboard counters numeric | anti-false-positive guard |

Decision rules, in order:

```
if any transport/render failure, or D's markers are missing   -> UNKNOWN
elif A or B contains a closure phrase                         -> CLOSED
elif A and B were both collected successfully
     and neither contains a closure phrase
     and C is healthy                                         -> OPEN  (then re-verify)
else                                                          -> UNKNOWN
```

Three deliberate properties:

- **OPEN requires positive evidence, not absent evidence.** A blank page, a WAF
  block, or a redesign that breaks the selectors yields UNKNOWN, because D's
  markers must be *found* before OPEN can be returned. A UI change can never
  produce a false "applications are open" alert.
- **Closure phrases are matched as a list of normalised patterns**, not one
  exact string, so minor rewording still reads as CLOSED rather than OPEN.
- **OPEN is re-verified** with a second independent page load (~20 s later,
  fresh browser context) before the WhatsApp alert fires. Both must agree.

Every check records its evidence (which signals fired, what text matched, the
bundle fingerprint, the counters) into the state file, so any alert is auditable
after the fact.

### Bonus early-warning signal

The front end build fingerprint (`main.<hash>.js` from the HTML shell) is stored
in state. Because the closure banner can only be removed by a redeploy, a
**fingerprint change is an early heads-up that something shipped**. This is sent
as a Telegram-only informational message, never as an OPEN alert.

## 7. What this monitor can and cannot tell you

**Can:** detect, within roughly 5–15 minutes, that MNRE has removed the national
"Portal is now closed for accepting new Applications" messaging from the public
site and/or the announcements feed, and that the consumer registration entry
point is reachable.

**Cannot:** prove that a brand-new application will actually submit
successfully. That is only provable by completing CAPTCHA + OTP + the full form
as a real consumer, which this monitor deliberately does not do. Treat the OPEN
alert as "go try now", not as a guarantee.

The gap matters in one direction only, and it is the harmless one: the portal
could remove the banner slightly before, or slightly after, the backend actually
accepts applications. You will be told to go look either way.
