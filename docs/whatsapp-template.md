# WhatsApp message template

Meta only allows **business-initiated** messages to be sent from a
pre-approved template. The body text is fixed when the template is approved;
only the `{{1}}` placeholder varies at send time. So the message below lives in
your Meta Business account, not in this repository, and the monitor just fills
in the timestamp.

## The template to create

| Field | Value |
|---|---|
| **Name** | `pmsg_applications_open` |
| **Category** | `UTILITY` (see the note below) |
| **Language** | `English` (code `en`) |

### Body

Paste exactly this, including the asterisks, which WhatsApp renders as bold:

```
🚨 *PM SURYA GHAR: APPLICATIONS OPEN* 🚨

THE PORTAL IS NOW ACCEPTING *NEW CONSUMER APPLICATIONS*.

VERIFIED: {{1}}

*APPLY NOW — SLOTS ARE LIMITED.*
```

### Sample value for `{{1}}`

Meta requires a sample before it will approve the template:

```
23 Dec 2026, 10:05 IST
```

### Button

Add one button, type **Visit website** (static URL):

| Field | Value |
|---|---|
| Button text | `APPLY NOW` |
| URL | `https://pmsuryaghar.gov.in/` |

### How it arrives

> 🚨 **PM SURYA GHAR: APPLICATIONS OPEN** 🚨
>
> THE PORTAL IS NOW ACCEPTING **NEW CONSUMER APPLICATIONS**.
>
> VERIFIED: 23 Dec 2026, 10:05 IST
>
> **APPLY NOW — SLOTS ARE LIMITED.**
>
> `[ APPLY NOW ]`

## On the category

Submit as **UTILITY**. It is a status update about something you explicitly
asked to be notified of, which is what that category is for, and it is the
cheaper rate.

Meta may still reclassify it as **MARKETING**, which costs more per message.
If the submission is rejected, resubmit as MARKETING rather than reworking the
wording; at one message per opening event the price difference is irrelevant.

## If the template is not ready

`allow_plain_text_fallback: true` in `config/settings.yaml` makes the monitor
retry as a plain text message when Meta rejects the template (error codes
132000–132068). That only succeeds inside a 24-hour customer service window,
meaning you messaged the business number within the last 24 hours. It is a
long shot, but it costs nothing to try and the Telegram alert goes out either
way.

The fallback text matches the template, and lives in
`src/whatsapp_notifier.py` as `PLAIN_TEXT_FALLBACK`.

## Testing the template without waiting for the portal to open

Once the secrets are in place, send yourself a test from your own machine:

```bash
cd pm-surya-ghar-monitor
export WHATSAPP_ACCESS_TOKEN=... WHATSAPP_PHONE_NUMBER_ID=... WHATSAPP_RECIPIENT_NUMBER=...
.venv/bin/python -c "
from src.config import Credentials
from src.whatsapp_notifier import WhatsAppNotifier
c = Credentials.from_env()
n = WhatsAppNotifier(c.whatsapp_access_token, c.whatsapp_phone_number_id,
                     c.whatsapp_recipient_number)
print(n.send_opening_alert('TEST - 23 Dec 2026, 10:05 IST'))
"
```

A `DeliveryResult(ok=True, ...)` and a message on your phone means the
critical path works. Do this before you rely on it; discovering a template
problem at the moment the portal opens defeats the point.
