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

The intended phone setup is **Bandwidth inbound calls only** and **Bandwidth outbound SMS only**. Voice HQ does not place outbound phone calls. Bandwidth Build provides limited trial credits; it is not a promise of permanently free phone or messaging service. Messages may be limited to US/Canada recipients and available credits, and production messaging may require registration.

### Bandwidth inbound voice

Set these Render environment variables:

- `BANDWIDTH_ACCOUNT_ID` — Bandwidth account ID.
- `BANDWIDTH_APPLICATION_ID` — Voice application ID assigned to the Bandwidth number.
- `APP_BASE_URL` — public Voice HQ URL.

Set the Bandwidth Voice application's **Call Initiated Callback URL** to:

`https://voice-hq-1.onrender.com/api/bandwidth/voice/initiate`

The callback must use POST and return Bandwidth XML (BXML). Voice HQ handles the initiate and speech Gather callbacks, looks up the business by the saved phone number, and uses the existing AI reply engine. Save the Bandwidth number in the signed-in Voice HQ business workspace.

### Bandwidth outbound SMS

Set these Render environment variables:

- `BANDWIDTH_CLIENT_ID` — OAuth API credential client ID.
- `BANDWIDTH_CLIENT_SECRET` — OAuth API credential client secret.
- `BANDWIDTH_MESSAGING_APPLICATION_ID` — Messaging application ID associated with the sender number.
- `BANDWIDTH_FROM_NUMBER` — optional; if omitted, Voice HQ uses the saved phone number.

Voice HQ obtains an OAuth 2.0 client-credentials token and sends SMS through the Bandwidth Build prepaid endpoint. Sending requires explicit customer consent and appends STOP opt-out wording when it is not already present. Bandwidth Build trial messaging has credit, destination, sender-number, opt-out, and rate-limit restrictions. A 402 response means there are not enough credits. Never commit client secrets to the repository or paste them into chat.

### Legacy provider compatibility

The previous Plivo inbound and Telnyx SMS integrations remain as fallback code when Bandwidth is not configured. Vapi support also remains available. Do not configure a paid provider unless the account owner explicitly chooses it.

## Install Voice HQ on Android

Voice HQ includes a web app manifest, icon, and service worker. On a supported browser, use the browser's **Install app** or **Add to Home screen** option when available. The app shell can be cached for faster reopening; account data, AI responses, and voice services still require an internet connection.

## Deployment

The app is a FastAPI service. Install dependencies from `requirements.txt` and start it with:

```bash
uvicorn server:app --host 0.0.0.0 --port 10000
```

The hosting platform should set the port as appropriate for its environment.

Voice HQ supports two storage modes:

- **Supabase PostgreSQL (recommended for hosted use):** set the Render secret environment variable `DATABASE_URL` to the Supabase Postgres connection string (use the Session pooler on port 5432 for persistent Render services, with SSL required). The app uses this connection when the variable is present.
- **SQLite fallback:** mount a persistent Render disk at `/var/data` and Voice HQ selects `/var/data/voice_hq.db`; otherwise local SQLite files may be cleared on restart or redeploy. `VOICE_HQ_DB` can override the SQLite file path.

Before enabling `DATABASE_URL` on the live service, apply the SQL in `migrations/001_widget_keys.sql` to the existing Supabase project. The other Voice HQ tables are expected to already exist. Never commit the database URL or its password. The `/api/health` endpoint reports `storage_mode: supabase_postgres` when the app is using PostgreSQL. A successful health check verifies connectivity, not a full account-data migration or restart test.


## Bandwidth inbound voice security

For Bandwidth Build or a standard Bandwidth Voice Application, configure callback Basic Auth on the voice application and set the matching Render secrets:

- `BANDWIDTH_CALLBACK_USERNAME`
- `BANDWIDTH_CALLBACK_PASSWORD`

Voice HQ rejects Bandwidth initiate and gather webhooks unless these credentials match. Also configure `BANDWIDTH_ACCOUNT_ID` and `BANDWIDTH_APPLICATION_ID`; those values validate the webhook payload but are not a substitute for callback authentication. Do not put these credentials in source control.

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

The PostgreSQL adapter has isolated unit coverage for placeholder conversion, row compatibility, and connection lifecycle. CI runs the same backend regression suite against the SQLite fallback; a real Supabase connection and persistence/restart test remain required before production rollout.
