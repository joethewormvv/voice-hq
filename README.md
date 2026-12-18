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

The current zero-cost setup supports browser voice and the website receptionist widget. These use a browser microphone and speaker; they do **not** provide a public telephone number or connect to ordinary mobile/landline networks.

A Plivo integration is present in the backend for a future paid-carrier deployment. It is inactive unless `PLIVO_AUTH_ID`, `PLIVO_AUTH_TOKEN`, and a voice-enabled number are configured. Phone numbers and call minutes are carrier services and may incur charges. Voice HQ does not activate a paid phone service automatically.

Vapi currently offers one US inbound number without a saved payment method, but that number is inbound-only and call/model usage consumes prepaid credits. It is not integrated into this repository. See [Vapi free-number documentation](https://docs.vapi.ai/free-telephony) and [Vapi pricing](https://vapi.ai/pricing). Do not describe this as permanently free calling.

The existing Plivo endpoints are:

- `POST /api/phone/outbound` starts an outbound call for the signed-in business.
- `POST /api/phone/inbound` is the inbound Plivo answer webhook.
- `GET /api/phone/answer` supplies call instructions for outbound calls.
- `POST /api/phone/input` receives Plivo speech recognition and sends the transcript to the business's Gemini/OpenAI agent.
- `GET /api/phone/status` reports provider credentials and the saved business number.
- Plivo V3 webhook signatures are verified before call instructions or caller speech are processed.

These endpoints are not active in the current $0 deployment. A production PSTN launch still needs a chosen carrier, a provisioned number, usage budget, call consent/recording controls, carrier event callbacks, monitoring, and load/security testing.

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
