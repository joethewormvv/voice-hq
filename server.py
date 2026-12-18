import base64
import json
import io
import wave
import os
import sqlite3
import urllib.error
import urllib.request
import urllib.parse
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from typing import Literal

BASE = Path(__file__).parent
DB = Path(os.getenv("VOICE_HQ_DB", str(BASE / "voice_hq.db")))
app = FastAPI(title="Voice HQ")


def db():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            token_hash TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            expires_at INTEGER NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS agents (
            user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            business_name TEXT, agent_name TEXT, voice TEXT,
            greeting TEXT, instructions TEXT,
            business_type TEXT DEFAULT '', website TEXT DEFAULT '',
            address TEXT DEFAULT '', service_area TEXT DEFAULT '',
            business_hours TEXT DEFAULT '', services TEXT DEFAULT '',
            faqs TEXT DEFAULT ''
        )
    """)
    agent_columns = [row["name"] for row in conn.execute("PRAGMA table_info(agents)")]
    for column in ("business_type", "website", "address", "service_area", "business_hours", "services", "faqs"):
        if column not in agent_columns:
            conn.execute(f"ALTER TABLE agents ADD COLUMN {column} TEXT DEFAULT ''")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS calls (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
            mode TEXT, transcript TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS subscriptions (
            user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            stripe_customer_id TEXT UNIQUE,
            stripe_subscription_id TEXT,
            status TEXT NOT NULL DEFAULT 'inactive',
            current_period_end INTEGER,
            cancel_at_period_end INTEGER NOT NULL DEFAULT 0,
            attention_required INTEGER NOT NULL DEFAULT 0,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS leads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            phone TEXT,
            email TEXT,
            request TEXT NOT NULL,
            follow_up TEXT,
            status TEXT NOT NULL DEFAULT 'new',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """)
    columns = [row["name"] for row in conn.execute("PRAGMA table_info(calls)")]
    if "user_id" not in columns:
        conn.execute("ALTER TABLE calls ADD COLUMN user_id INTEGER REFERENCES users(id)")
    # Preserve the original single-business setup for the first account owner.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS legacy_agent (
            id INTEGER PRIMARY KEY, business_name TEXT, agent_name TEXT,
            voice TEXT, greeting TEXT, instructions TEXT
        )
    """)
    old_agent = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='agent'").fetchone()
    if old_agent:
        conn.execute("INSERT OR IGNORE INTO legacy_agent SELECT * FROM agent")
        conn.execute("DROP TABLE agent")
    conn.commit()
    return conn


def password_hash(password, salt=None):
    salt = salt or os.urandom(16)
    digest = __import__("hashlib").pbkdf2_hmac("sha256", password.encode(), salt, 310000)
    return salt.hex() + ":" + digest.hex()


def verify_password(password, stored):
    try:
        salt_hex, digest_hex = stored.split(":", 1)
        candidate = password_hash(password, bytes.fromhex(salt_hex)).split(":", 1)[1]
        return __import__("hmac").compare_digest(candidate, digest_hex)
    except (ValueError, TypeError):
        return False


def session_user(request):
    token = request.cookies.get("voice_hq_session")
    if not token:
        raise HTTPException(status_code=401, detail="Please sign in.")
    token_hash = __import__("hashlib").sha256(token.encode()).hexdigest()
    conn = db()
    row = conn.execute(
        "SELECT user_id FROM sessions WHERE token_hash=? AND expires_at>?",
        (token_hash, int(__import__("time").time()))
    ).fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=401, detail="Your session expired. Please sign in again.")
    return row["user_id"]


class Account(BaseModel):
    email: str = Field(min_length=5, max_length=254)
    password: str = Field(min_length=10, max_length=200)


class Agent(BaseModel):
    business_name: str = Field(default="My Business", max_length=120)
    agent_name: str = Field(default="Alex", max_length=80)
    voice: str = Field(default="default", max_length=120)
    greeting: str = Field(default="Thanks for calling!", max_length=1000)
    instructions: str = Field(default="Be friendly and helpful.", max_length=4000)
    business_type: str = Field(default="", max_length=120)
    website: str = Field(default="", max_length=300)
    address: str = Field(default="", max_length=300)
    service_area: str = Field(default="", max_length=300)
    business_hours: str = Field(default="", max_length=1000)
    services: str = Field(default="", max_length=3000)
    faqs: str = Field(default="", max_length=4000)


class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class Chat(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    mode: str = Field(default="inbound", pattern="^(inbound|outbound)$")
    history: list[ChatTurn] = Field(default_factory=list, max_length=12)


class Lead(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    phone: str = Field(default="", max_length=40)
    email: str = Field(default="", max_length=254)
    request: str = Field(min_length=1, max_length=2000)
    follow_up: str = Field(default="", max_length=500)


class Speech(BaseModel):
    text: str = Field(min_length=1, max_length=4000)

class LeadStatus(BaseModel):
    status: Literal["new", "contacted", "qualified", "closed", "lost"]


def stripe_request(path, form=None, method="POST"):
    key = os.getenv("STRIPE_SECRET_KEY")
    if not key:
        raise HTTPException(status_code=503, detail="Billing is not configured yet.")
    data = urllib.parse.urlencode(form or {}).encode() if form is not None else None
    req = urllib.request.Request(
        "https://api.stripe.com/v1/" + path,
        data=data,
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/x-www-form-urlencoded"},
        method=method
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as response:
            return json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:500]
        raise HTTPException(status_code=502, detail="Stripe request failed: " + detail)
    except urllib.error.URLError:
        raise HTTPException(status_code=502, detail="Could not reach the billing service.")


@app.get("/api/billing/status")
def billing_status(request: Request):
    user_id = session_user(request)
    conn = db()
    row = conn.execute(
        "SELECT status,current_period_end,cancel_at_period_end,attention_required FROM subscriptions WHERE user_id=?",
        (user_id,)
    ).fetchone()
    conn.close()
    return {
        "configured": bool(os.getenv("STRIPE_SECRET_KEY") and os.getenv("STRIPE_PRICE_ID") and os.getenv("STRIPE_WEBHOOK_SECRET")),
        "status": row["status"] if row else "inactive",
        "current_period_end": row["current_period_end"] if row else None,
        "cancel_at_period_end": bool(row["cancel_at_period_end"]) if row else False,
        "attention_required": bool(row["attention_required"]) if row else False
    }


@app.post("/api/billing/checkout")
def billing_checkout(request: Request):
    user_id = session_user(request)
    price_id = os.getenv("STRIPE_PRICE_ID")
    if not price_id:
        raise HTTPException(status_code=503, detail="Set STRIPE_PRICE_ID to the Voice HQ subscription price in Stripe.")
    conn = db()
    user = conn.execute("SELECT email FROM users WHERE id=?", (user_id,)).fetchone()
    sub = conn.execute("SELECT stripe_customer_id FROM subscriptions WHERE user_id=?", (user_id,)).fetchone()
    customer_id = sub["stripe_customer_id"] if sub else None
    if not customer_id:
        customer = stripe_request("customers", {
            "email": user["email"],
            "metadata[user_id]": str(user_id),
            "metadata[app]": "voice_hq"
        })
        customer_id = customer["id"]
        conn.execute(
            "INSERT INTO subscriptions (user_id,stripe_customer_id) VALUES (?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET stripe_customer_id=excluded.stripe_customer_id",
            (user_id, customer_id)
        )
        conn.commit()
    conn.close()
    base = os.getenv("APP_BASE_URL", str(request.base_url).rstrip("/"))
    session = stripe_request("checkout/sessions", {
        "mode": "subscription",
        "customer": customer_id,
        "line_items[0][price]": price_id,
        "line_items[0][quantity]": "1",
        "client_reference_id": str(user_id),
        "subscription_data[metadata][user_id]": str(user_id),
        "success_url": base + "/?billing=success",
        "cancel_url": base + "/?billing=cancelled",
    })
    return {"url": session["url"]}


@app.post("/api/billing/portal")
def billing_portal(request: Request):
    user_id = session_user(request)
    conn = db()
    row = conn.execute("SELECT stripe_customer_id FROM subscriptions WHERE user_id=?", (user_id,)).fetchone()
    conn.close()
    if not row or not row["stripe_customer_id"]:
        raise HTTPException(status_code=404, detail="No billing customer exists yet. Start a subscription first.")
    base = os.getenv("APP_BASE_URL", str(request.base_url).rstrip("/"))
    session = stripe_request("billing_portal/sessions", {
        "customer": row["stripe_customer_id"],
        "return_url": base + "/"
    })
    return {"url": session["url"]}


@app.post("/api/billing/webhook")
async def billing_webhook(request: Request):
    secret = os.getenv("STRIPE_WEBHOOK_SECRET")
    if not secret:
        raise HTTPException(status_code=503, detail="Billing webhook is not configured.")
    raw = await request.body()
    signature = request.headers.get("stripe-signature", "")
    parts = dict(item.split("=", 1) for item in signature.split(",") if "=" in item)
    timestamp = parts.get("t", "")
    signatures = [value for key, value in (item.split("=", 1) for item in signature.split(",") if "=" in item) if key == "v1"]
    try:
        signed_payload = timestamp.encode() + b"." + raw
        expected = __import__("hmac").new(secret.encode(), signed_payload, __import__("hashlib").sha256).hexdigest()
        valid_time = abs(int(__import__("time").time()) - int(timestamp)) <= 300
        valid_signature = any(__import__("hmac").compare_digest(expected, value) for value in signatures)
    except (ValueError, TypeError):
        valid_time, valid_signature = False, False
    if not (valid_time and valid_signature):
        raise HTTPException(status_code=400, detail="Invalid webhook signature.")
    event = json.loads(raw.decode())
    event_type = event.get("type", "")
    obj = event.get("data", {}).get("object", {})
    customer_id = obj.get("customer")
    if event_type in ("charge.dispute.created", "radar.early_fraud_warning.created"):
        charge_id = obj.get("charge")
        if charge_id:
            charge = stripe_request("charges/" + charge_id, method="GET")
            customer_id = charge.get("customer")
    conn = db()
    if event_type in ("customer.subscription.created", "customer.subscription.updated", "customer.subscription.deleted"):
        status = obj.get("status", "inactive")
        conn.execute(
            "INSERT INTO subscriptions (user_id,stripe_customer_id,stripe_subscription_id,status,current_period_end,cancel_at_period_end) "
            "SELECT user_id,?, ?, ?, ?, ? FROM subscriptions WHERE stripe_customer_id=? "
            "ON CONFLICT(user_id) DO UPDATE SET stripe_subscription_id=excluded.stripe_subscription_id,status=excluded.status,"
            "current_period_end=excluded.current_period_end,cancel_at_period_end=excluded.cancel_at_period_end,updated_at=CURRENT_TIMESTAMP",
            (customer_id, obj.get("id"), status, obj.get("current_period_end"),
             int(bool(obj.get("cancel_at_period_end"))), customer_id)
        )
    elif event_type == "invoice.paid" and customer_id:
        conn.execute("UPDATE subscriptions SET status='active',updated_at=CURRENT_TIMESTAMP WHERE stripe_customer_id=?", (customer_id,))
    elif event_type == "invoice.payment_failed" and customer_id:
        conn.execute("UPDATE subscriptions SET status='past_due',updated_at=CURRENT_TIMESTAMP WHERE stripe_customer_id=?", (customer_id,))
    elif event_type in ("charge.dispute.created", "charge.refunded", "radar.early_fraud_warning.created") and customer_id:
        conn.execute("UPDATE subscriptions SET attention_required=1,updated_at=CURRENT_TIMESTAMP WHERE stripe_customer_id=?", (customer_id,))
    conn.commit()
    conn.close()
    return {"received": True}


@app.get("/api/health")
def health():
    return {
        "ok": True,
        "service": "Voice HQ",
        "ai_configured": bool(os.getenv("GEMINI_API_KEY") or os.getenv("OPENAI_API_KEY")),
        "ai_provider": "gemini" if os.getenv("GEMINI_API_KEY") else ("openai" if os.getenv("OPENAI_API_KEY") else None),
        "browser_voice_available": True,
        "phone_calls_configured": False,
        "phone_calls_note": "Browser voice testing works without a phone carrier. Real public phone numbers require a carrier."
    }


@app.post("/api/auth/register")
def register(payload: Account, response: Response):
    email = payload.email.strip().lower()
    if "@" not in email or "." not in email.rsplit("@", 1)[-1]:
        raise HTTPException(status_code=400, detail="Enter a valid email address.")
    conn = db()
    if conn.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
        conn.close()
        raise HTTPException(status_code=409, detail="An account with this email already exists.")
    cur = conn.execute("INSERT INTO users(email,password_hash) VALUES (?,?)",
                       (email, password_hash(payload.password)))
    user_id = cur.lastrowid
    legacy = conn.execute("SELECT business_name,agent_name,voice,greeting,instructions FROM legacy_agent WHERE id=1").fetchone()
    if legacy and conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"] == 1:
        values = tuple(legacy)
    else:
        values = ("My Business", "Alex", "default", "Thanks for calling! How can I help?", "Be friendly, helpful, and concise.")
    conn.execute(
        "INSERT INTO agents (user_id,business_name,agent_name,voice,greeting,instructions) VALUES (?,?,?,?,?,?)",
        (user_id, *values)
    )
    conn.execute("UPDATE calls SET user_id=? WHERE user_id IS NULL", (user_id,))
    token = __import__("secrets").token_urlsafe(32)
    conn.execute("INSERT INTO sessions VALUES (?,?,?)",
                 (__import__("hashlib").sha256(token.encode()).hexdigest(), user_id,
                  int(__import__("time").time()) + 60 * 60 * 24 * 30))
    conn.commit()
    conn.close()
    response.set_cookie("voice_hq_session", token, httponly=True, secure=True, samesite="lax", max_age=60*60*24*30)
    return {"signed_in": True, "email": email}


@app.post("/api/auth/login")
def login(payload: Account, response: Response):
    email = payload.email.strip().lower()
    conn = db()
    row = conn.execute("SELECT id,password_hash FROM users WHERE email=?", (email,)).fetchone()
    if not row or not verify_password(payload.password, row["password_hash"]):
        conn.close()
        raise HTTPException(status_code=401, detail="Email or password is incorrect.")
    token = __import__("secrets").token_urlsafe(32)
    conn.execute("INSERT INTO sessions VALUES (?,?,?)",
                 (__import__("hashlib").sha256(token.encode()).hexdigest(), row["id"],
                  int(__import__("time").time()) + 60 * 60 * 24 * 30))
    conn.commit()
    conn.close()
    response.set_cookie("voice_hq_session", token, httponly=True, secure=True, samesite="lax", max_age=60*60*24*30)
    return {"signed_in": True, "email": email}


@app.post("/api/auth/logout")
def logout(request: Request, response: Response):
    token = request.cookies.get("voice_hq_session")
    if token:
        conn = db()
        conn.execute("DELETE FROM sessions WHERE token_hash=?",
                     (__import__("hashlib").sha256(token.encode()).hexdigest(),))
        conn.commit()
        conn.close()
    response.delete_cookie("voice_hq_session")
    return {"signed_out": True}


@app.get("/api/auth/me")
def auth_me(request: Request):
    user_id = session_user(request)
    conn = db()
    row = conn.execute("SELECT email FROM users WHERE id=?", (user_id,)).fetchone()
    conn.close()
    return {"signed_in": True, "email": row["email"]}


@app.get("/api/agent")
def get_agent(request: Request):
    user_id = session_user(request)
    conn = db()
    row = conn.execute(
        "SELECT business_name,agent_name,voice,greeting,instructions,business_type,website,address,service_area,business_hours,services,faqs FROM agents WHERE user_id=?",
        (user_id,)
    ).fetchone()
    conn.close()
    return dict(zip(["business_name", "agent_name", "voice", "greeting", "instructions", "business_type", "website", "address", "service_area", "business_hours", "services", "faqs"], row))


@app.post("/api/agent")
def save_agent(agent: Agent, request: Request):
    user_id = session_user(request)
    conn = db()
    conn.execute("""
        UPDATE agents SET business_name=?,agent_name=?,voice=?,
        greeting=?,instructions=?,business_type=?,website=?,address=?,
        service_area=?,business_hours=?,services=?,faqs=? WHERE user_id=?
    """, (agent.business_name, agent.agent_name, agent.voice,
          agent.greeting, agent.instructions, agent.business_type, agent.website,
          agent.address, agent.service_area, agent.business_hours, agent.services,
          agent.faqs, user_id))
    conn.commit()
    conn.close()
    return {"saved": True}


def generate_reply(agent, message, mode, history=None):
    business, name, greeting, instructions, business_type, website, address, service_area, business_hours, services, faqs = agent
    business_context = (
        f"Business type: {business_type}. Website: {website}. Address: {address}. "
        f"Service area: {service_area}. Business hours: {business_hours}. "
        f"Services and pricing approved by the business: {services}. "
        f"Frequently asked questions and approved answers: {faqs}. "
    )
    system_prompt = (
        f"You are {name}, the voice assistant for {business}. "
        f"Call direction: {mode}. Your opening greeting is: {greeting} "
        f"Business instructions: {instructions} " + business_context
        "Speak naturally and concisely, as in a real phone conversation. "
        "Ask one question at a time. For genuine customer inquiries, politely collect their name and a callback phone number or email, plus a concise description of what they need and the best follow-up time. Do not pressure callers who decline. Never claim an appointment, purchase, "
        "refund, or other action is completed unless the system confirms it. "
        "If you do not know something, say so and offer to take a message."
    )

    gemini_key = os.getenv("GEMINI_API_KEY")
    gemini_model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    openai_key = os.getenv("OPENAI_API_KEY")
    try:
        if gemini_key:
            body = json.dumps({
                "system_instruction": {"parts": [{"text": system_prompt}]},
                "contents": [
                    *[{"role": "model" if turn.role == "assistant" else "user", "parts": [{"text": turn.content}]} for turn in (history or [])],
                    {"role": "user", "parts": [{"text": message}]}
                ],
                "generationConfig": {"temperature": 0.6, "maxOutputTokens": 220}
            }).encode()
            req = urllib.request.Request(
                f"https://generativelanguage.googleapis.com/v1beta/models/{gemini_model}:generateContent",
                data=body,
                headers={"Content-Type": "application/json", "x-goog-api-key": gemini_key},
                method="POST"
            )
            with urllib.request.urlopen(req, timeout=25) as response:
                result = json.loads(response.read().decode())
            candidates = result.get("candidates") or []
            if not candidates:
                feedback = result.get("promptFeedback", {})
                reason = feedback.get("blockReason", "No response candidate returned")
                return f"Gemini did not return a reply: {reason}. Check the prompt or model access.", "provider_error"
            parts = candidates[0].get("content", {}).get("parts", [])
            reply = " ".join(part.get("text", "") for part in parts if part.get("text")).strip()
            if not reply:
                reason = candidates[0].get("finishReason", "empty response")
                return f"Gemini returned no text ({reason}). Please try a shorter message.", "provider_error"
            return reply, "connected"

        if openai_key:
            body = json.dumps({
                "model": os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
                "messages": [
                    {"role": "system", "content": system_prompt},
                    *[{"role": turn.role, "content": turn.content} for turn in (history or [])],
                    {"role": "user", "content": message}
                ],
                "temperature": 0.6,
                "max_tokens": 220
            }).encode()
            req = urllib.request.Request(
                "https://api.openai.com/v1/chat/completions",
                data=body,
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {openai_key}"},
                method="POST"
            )
            with urllib.request.urlopen(req, timeout=25) as response:
                result = json.loads(response.read().decode())
            return result["choices"][0]["message"]["content"].strip(), "connected"

        return (
            "AI isn't connected yet. A free Gemini API key can be added as GEMINI_API_KEY in Render Environment. Your test message was saved.",
            "not_configured"
        )
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:700]
        return f"AI provider error ({exc.code}). Check model access, API key permissions, and free-tier quota. {detail}", "provider_error"
    except Exception as exc:
        return f"AI connection error: {type(exc).__name__}. Please try again.", "connection_error"


@app.post("/api/chat")
def chat(payload: Chat, request: Request):
    user_id = session_user(request)
    conn = db()
    agent = conn.execute(
        "SELECT business_name,agent_name,greeting,instructions,business_type,website,address,service_area,business_hours,services,faqs FROM agents WHERE user_id=?",
        (user_id,)
    ).fetchone()
    reply, ai_status = generate_reply(agent, payload.message, payload.mode, payload.history)
    transcript_lines = []
    for turn in payload.history[-10:]:
        speaker = "Caller" if turn.role == "user" else "Agent"
        transcript_lines.append(f"{speaker}: {turn.content}")
    transcript_lines.extend([f"Caller: {payload.message}", f"Agent: {reply}"])
    transcript = "\n".join(transcript_lines)
    conn.execute(
        "INSERT INTO calls (user_id,mode,transcript) VALUES (?,?,?)",
        (user_id, payload.mode, transcript)
    )
    conn.commit()
    conn.close()
    return {"reply": reply, "ai_status": ai_status}



@app.post("/api/speak")
def speak(payload: Speech, request: Request):
    user_id = session_user(request)
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise HTTPException(status_code=503, detail="Gemini API key is not configured.")

    conn = db()
    row = conn.execute("SELECT voice FROM agents WHERE user_id=?", (user_id,)).fetchone()
    conn.close()
    voice = (row[0] if row else "Kore") or "Kore"
    if voice == "default":
        voice = "Kore"

    # Use Gemini's documented generateContent TTS endpoint. It returns a
    # complete WAV file, which the browser can play without transcoding.
    model = os.getenv("GEMINI_TTS_MODEL", "gemini-3.8-flash-lite-tts")
    # Gemini 3.8 TTS expects delivery guidance in the text prompt and
    # the selected prebuilt voice under prebuiltVoiceConfig.voiceName.
    spoken_prompt = (
        "Read the following words as a warm, natural, friendly business receptionist. "
        "Use clear pronunciation, a relaxed moderate pace, natural pauses, and confident helpful delivery. "
        "Do not add words or commentary.\n\n"
        + payload.text
    )
    body = json.dumps({
        "contents": [{
            "role": "user",
            "parts": [{"text": spoken_prompt}]
        }],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "voiceConfig": {
                    "prebuiltVoiceConfig": {"voiceName": voice}
                }
            }
        }
    }).encode()
    req = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        data=body,
        headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
        method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=45) as response:
            result = json.loads(response.read().decode())

        candidates = result.get("candidates") or []
        parts = candidates[0].get("content", {}).get("parts", []) if candidates else []
        for part in parts:
            inline = part.get("inlineData") or part.get("inline_data") or {}
            audio_data = inline.get("data")
            if audio_data:
                # Gemini returns raw 24 kHz, 16-bit mono PCM (not a WAV
                # container). Wrap it so browsers can play it reliably.
                pcm = base64.b64decode(audio_data)
                wav_buffer = io.BytesIO()
                with wave.open(wav_buffer, "wb") as wav_file:
                    wav_file.setnchannels(1)
                    wav_file.setsampwidth(2)
                    wav_file.setframerate(24000)
                    wav_file.writeframes(pcm)
                return {
                    "audio": base64.b64encode(wav_buffer.getvalue()).decode("ascii"),
                    "mime_type": "audio/wav",
                    "voice": voice
                }
        feedback = result.get("promptFeedback", {})
        reason = feedback.get("blockReason") or "No audio returned by the TTS model."
        raise HTTPException(status_code=502, detail=f"Gemini TTS returned no audio: {reason}")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:700]
        raise HTTPException(status_code=exc.code, detail=f"Gemini voice error: {detail}")
    except urllib.error.URLError:
        raise HTTPException(status_code=502, detail="Voice service could not be reached. Please try again.")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Voice generation failed: {type(exc).__name__}")


@app.post("/api/leads")
def create_lead(payload: Lead, request: Request):
    user_id = session_user(request)
    name = payload.name.strip()
    phone = payload.phone.strip()
    email = payload.email.strip().lower()
    request_text = payload.request.strip()
    follow_up = payload.follow_up.strip()
    if not name or not request_text:
        raise HTTPException(status_code=400, detail="Name and customer request are required.")
    digits = "".join(character for character in phone if character.isdigit())
    if phone and len(digits) < 7:
        raise HTTPException(status_code=400, detail="Enter a valid callback phone number.")
    if email and ("@" not in email or "." not in email.rsplit("@", 1)[-1]):
        raise HTTPException(status_code=400, detail="Enter a valid email address.")
    if not phone and not email:
        raise HTTPException(status_code=400, detail="Add a phone number or email so the business can follow up.")
    conn = db()
    cur = conn.execute(
        "INSERT INTO leads (user_id,name,phone,email,request,follow_up) VALUES (?,?,?,?,?,?)",
        (user_id, name, phone, email, request_text, follow_up)
    )
    lead_id = cur.lastrowid
    conn.commit()
    conn.close()
    return {"saved": True, "id": lead_id}


@app.get("/api/leads")
def list_leads(request: Request):
    user_id = session_user(request)
    conn = db()
    rows = conn.execute(
        "SELECT id,name,phone,email,request,follow_up,status,created_at FROM leads WHERE user_id=? ORDER BY id DESC LIMIT 100",
        (user_id,)
    ).fetchall()
    conn.close()
    return [
        {"id": row["id"], "name": row["name"], "phone": row["phone"],
         "email": row["email"], "request": row["request"],
         "follow_up": row["follow_up"], "status": row["status"],
         "created_at": row["created_at"]}
        for row in rows
    ]


@app.patch("/api/leads/{lead_id}")
def update_lead_status(lead_id: int, payload: LeadStatus, request: Request):
    user_id = session_user(request)
    conn = db()
    cur = conn.execute(
        "UPDATE leads SET status=? WHERE id=? AND user_id=?",
        (payload.status, lead_id, user_id)
    )
    conn.commit()
    conn.close()
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="Lead not found.")
    return {"updated": True, "id": lead_id, "status": payload.status}


@app.get("/api/calls")
def calls(request: Request):
    user_id = session_user(request)
    conn = db()
    rows = conn.execute(
        "SELECT id,mode,transcript,created_at FROM calls WHERE user_id=? ORDER BY id DESC LIMIT 50", (user_id,)
    ).fetchall()
    conn.close()
    return [
        {"id": r[0], "mode": r[1], "transcript": r[2], "created_at": r[3]}
        for r in rows
    ]


@app.get("/")
def home():
    return FileResponse(BASE / "static" / "index.html")


app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
