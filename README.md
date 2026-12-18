# Voice HQ

Voice HQ is a customizable AI receptionist prototype for businesses.

## Current features

- Business profile, agent name, greeting, voice preference, and instructions.
- AI chat endpoint using Gemini or OpenAI when an API key is configured.
- Saved conversation transcripts in SQLite.
- Free browser voice testing in supported browsers:
  - Speech recognition through the browser's Web Speech API.
  - Spoken replies through Gemini 3.8 Flash TTS using the selected Gemini voice and per-business natural-delivery metadata through the documented Gemini Interactions API, with device speech as a fallback.
  - Gemini 3.8 TTS returns WAV audio for browser playback. The TTS request uses the documented Interactions endpoint and v1beta API.
  - Optional hands-free back-and-forth testing.
- Health endpoint: `/api/health`.

## Free browser voice mode

Open the deployed website in a supported browser (Chrome on Android is a good first test), allow microphone access, then use **Talk to agent** or **Hands-free**. Browser speech recognition support varies by browser and device. Speech playback uses the device's available voices. This mode does not require a Twilio account or a paid phone number.

## AI provider configuration

For AI-generated responses and optional Gemini natural speech, configure a provider key as a secret environment variable on the hosting service:

- `GEMINI_API_KEY` (recommended for this prototype), or
- `OPENAI_API_KEY`

Never commit API keys to this repository or paste them into chat. If no key is configured, the app can still demonstrate browser speech playback, but it cannot generate genuine AI replies.

## Phone service status

Voice HQ is configured for **inbound phone calls only** through Vapi and **outbound SMS follow-ups only** through Telnyx. Outbound phone calls are not part of the user-facing phone workflow.

### Vapi inbound calls

- Voice HQ exposes POST /api/vapi/server as the Vapi Server URL.
- Save the Vapi-managed US number in the signed-in business workspace using the Phone service panel.
- In Vapi, create one free US Vapi number. Leave its Assistant unassigned, then set the number's Server URL to the URL shown in Voice HQ.
- Vapi sends an assistant-request; Voice HQ returns a transient assistant built from the business profile, greeting, services, FAQs, and instructions.
- The current default phone voice is Vapi Elliot V2, with Google Gemini 2.5 Flash as the model and Deepgram Nova 3 as the transcriber.
- Vapi's number can be provisioned without a payment method, but call minutes and AI usage are billable. A free number does not mean free calls.
- Optional webhook authentication: set VAPI_WEBHOOK_TOKEN in Render and configure the matching Bearer Token credential on the Vapi Server URL.

### Telnyx outbound SMS

Set these Render environment variables:

- TELNYX_API_KEY — Telnyx API key.
- TELNYX_FROM_NUMBER — an SMS-enabled Telnyx number in E.164 format.

Voice HQ exposes GET /api/sms/status and authenticated POST /api/sms/send. Sending requires an explicit consent_confirmed value and the UI requires the operator to confirm the customer's opt-in. Outbound messages append STOP opt-out wording when it is not already present. US business messaging may require A2P 10DLC registration or toll-free verification; complete the applicable carrier registration before sending production traffic. Number rental, SMS usage, and carrier fees are paid services.

### Legacy Plivo code

Older Plivo inbound webhook helpers remain in the backend for compatibility. The Plivo outbound-call endpoint has been removed; outbound calling is not part of the Vapi + Telnyx setup. Do not configure Plivo for this setup.

## Install Voice HQ on Android

Voice HQ includes a web app manifest, icon, and service worker. On a supported browser, use the browser's **Install app** or **Add to Home screen** option when available. The app shell can be cached for faster reopening; account data, AI responses, and voice services still require an internet connection.

## Deployment

The app is a FastAPI service. Install dependencies from `requirements.txt` and start it with:

```bash
uvicorn server:app --host 0.0.0.0 --port 10000
```

The hosting platform should set the port as appropriate for its environment.

For Render, mount a persistent disk at `/var/data`. Voice HQ automatically selects `/var/data/voice_hq.db` when that mount exists. Without a persistent disk, it falls back to the application filesystem, which may be cleared during a redeploy or restart. You can override the database location with `VOICE_HQ_DB`. The `/api/health` endpoint reports whether storage is writable and whether the app detected the Render persistent-disk path.


## Business onboarding and customer management

Each account has its own business profile, including business type, website, address, service area, operating hours, services and approved pricing, FAQs, greeting, voice, and receptionist instructions. This information is supplied to the AI when it answers customers. Leads can be tracked through new, contacted, qualified, closed, and lost stages and exported as CSV. Conversation history is saved per account.

## Subscription billing

Voice HQ includes Stripe Billing integration scaffolding:

- Hosted Stripe Checkout for recurring subscriptions.
- Stripe Customer Portal for payment methods and subscription management.
- Signed webhook verification with a five-minute timestamp tolerance.
- Local subscription status updates from subscription lifecycle and invoice events.
- Payment-risk flags for disputes, refunds, and early fraud warnings.

Configure these Render environment variables to activate billing:

- `STRIPE_SECRET_KEY` — preferably a restricted key with only the required customer, checkout-session, and billing-portal permissions.
- `STRIPE_PRICE_ID` — the recurring Price ID for the Voice HQ plan.
- `STRIPE_WEBHOOK_SECRET` — signing secret for the webhook endpoint.
- `APP_BASE_URL` — public app URL, for example `https://voice-hq-1.onrender.com`.

Create a Stripe webhook endpoint at `/api/billing/webhook` and subscribe it to:

- `customer.subscription.created`
- `customer.subscription.updated`
- `customer.subscription.deleted`
- `invoice.paid`
- `invoice.payment_failed`
- `charge.dispute.created`
- `charge.refunded`
- `radar.early_fraud_warning.created`

The webhook signing secret must match the endpoint's Stripe signing secret. Do not place secret keys in source control or in browser code. Test in a Stripe sandbox before switching to live payments. Configure Stripe Tax and registrations as required before collecting tax; enabling automatic tax without active registrations does not ensure tax is collected.

Billing remains inactive until the Stripe environment variables, recurring Price, and webhook are configured in the Stripe account and hosting environment.
