import base64
import hmac
import json
import os
import sqlite3
import psycopg
from psycopg.rows import dict_row
import urllib.error
import urllib.request
import urllib.parse
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

import asyncio
from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from typing import Literal

BASE = Path(__file__).parent
# Render persistent disks are mounted at /var/data. Prefer that mount automatically
# when it exists; VOICE_HQ_DB remains the explicit override for other hosts.
RENDER_DISK = Path("/var/data")
DEFAULT_DB = (RENDER_DISK / "voice_hq.db") if RENDER_DISK.is_dir() else (BASE / "voice_hq.db")
DB = Path(os.getenv("VOICE_HQ_DB", str(DEFAULT_DB)))
app = FastAPI(title="Voice HQ")


class DatabaseRow(dict):
    """PostgreSQL dict row with SQLite-compatible value iteration and indexing."""
    def __getitem__(self, key):
        if isinstance(key, int):
            return tuple(self.values())[key]
        return super().__getitem__(key)

    def __iter__(self):
        # sqlite3.Row iterates over values; preserve that behavior for existing call sites.
        return iter(self.values())


class PostgresCursor:
    def __init__(self, cursor):
        self._cursor = cursor

    def fetchone(self):
        row = self._cursor.fetchone()
        return DatabaseRow(row) if row is not None else None

    def fetchall(self):
        return [DatabaseRow(row) for row in self._cursor.fetchall()]

    def __iter__(self):
        for row in self._cursor:
            yield DatabaseRow(row)

    @property
    def rowcount(self):
        return self._cursor.rowcount


class PostgresConnection:
    """Small DB-API compatibility layer for the app's existing SQLite-style queries."""
    def __init__(self, connection):
        self._connection = connection

    def execute(self, sql, parameters=()):
        # All application placeholders are positional question marks; PostgreSQL uses %s.
        return PostgresCursor(self._connection.execute(sql.replace("?", "%s"), parameters or ()))

    def commit(self):
        self._connection.commit()

    def close(self):
        self._connection.close()


def db():
    database_url = os.getenv("DATABASE_URL", "").strip()
    if database_url:
        if not database_url.startswith(("postgres://", "postgresql://")):
            raise RuntimeError("DATABASE_URL must be a PostgreSQL connection URL.")
        connection = psycopg.connect(
            database_url,
            connect_timeout=10,
            sslmode="require",
            row_factory=dict_row,
        )
        return PostgresConnection(connection)

    DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB, timeout=20)
    conn.execute("PRAGMA busy_timeout=20000")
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
            business_name TEXT, agent_name TEXT, voice TEXT, voice_style TEXT DEFAULT 'Warm, natural, confident American receptionist; relaxed conversational pace and clear pronunciation.',
            greeting TEXT, instructions TEXT,
            business_type TEXT DEFAULT '', website TEXT DEFAULT '',
            address TEXT DEFAULT '', service_area TEXT DEFAULT '',
            business_hours TEXT DEFAULT '', services TEXT DEFAULT '',
            faqs TEXT DEFAULT ''
        )
    """)
    agent_columns = [row["name"] for row in conn.execute("PRAGMA table_info(agents)")]
    for column, definition in (
        ("business_type", "TEXT DEFAULT ''"),
        ("website", "TEXT DEFAULT ''"),
        ("address", "TEXT DEFAULT ''"),
        ("service_area", "TEXT DEFAULT ''"),
        ("business_hours", "TEXT DEFAULT ''"),
        ("services", "TEXT DEFAULT ''"),
        ("faqs", "TEXT DEFAULT ''"),
        ("voice_style", "TEXT DEFAULT 'Warm, natural, confident American receptionist; relaxed conversational pace and clear pronunciation.'")
    ):
        if column not in agent_columns:
            conn.execute(f"ALTER TABLE agents ADD COLUMN {column} {definition}")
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
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sms_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            recipient TEXT NOT NULL,
            message TEXT NOT NULL,
            provider_message_id TEXT,
            status TEXT NOT NULL DEFAULT 'sent',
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
    # Phone integration metadata for Plivo-backed real PSTN calls.
    agent_columns = [row["name"] for row in conn.execute("PRAGMA table_info(agents)")]
    if "phone_number" not in agent_columns:
        conn.execute("ALTER TABLE agents ADD COLUMN phone_number TEXT DEFAULT ''")
    if "vapi_phone_number" not in agent_columns:
        conn.execute("ALTER TABLE agents ADD COLUMN vapi_phone_number TEXT DEFAULT ''")
    call_columns = [row["name"] for row in conn.execute("PRAGMA table_info(calls)")]
    if "call_uuid" not in call_columns:
        conn.execute("ALTER TABLE calls ADD COLUMN call_uuid TEXT")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_calls_call_uuid ON calls(call_uuid) WHERE call_uuid IS NOT NULL")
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
    voice: str = Field(default="Kore", max_length=120)
    voice_style: str = Field(default="Warm, natural, confident American receptionist; relaxed conversational pace and clear pronunciation.", max_length=400)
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


class SMSMessage(BaseModel):
    to: str = Field(min_length=7, max_length=40)
    message: str = Field(min_length=1, max_length=1200)
    consent_confirmed: bool = False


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



def plivo_xml(body):
    return Response(content='<?xml version="1.0" encoding="UTF-8"?>' + body,
                    media_type="application/xml")


def plivo_signature_valid(request, body=b""):
    auth_token = os.getenv("PLIVO_AUTH_TOKEN")
    if not auth_token:
        return False
    nonce = request.headers.get("X-Plivo-Signature-V3-Nonce", "")
    signatures = [
        value.strip()
        for header in ("X-Plivo-Signature-V3", "X-Plivo-Signature-Ma-V3")
        for value in request.headers.get(header, "").split(",")
        if value.strip()
    ]
    if not nonce or not signatures:
        return False
    signed = str(request.url)
    if request.method.upper() == "POST":
        params = urllib.parse.parse_qsl(body.decode(errors="replace"), keep_blank_values=True)
        signed += "." + "".join(key + value for key, value in sorted(params, key=lambda pair: pair[0]))
    signed += "." + nonce
    expected = __import__("base64").b64encode(
        __import__("hmac").new(auth_token.encode(), signed.encode(), __import__("hashlib").sha256).digest()
    ).decode()
    return any(__import__("hmac").compare_digest(expected, value) for value in signatures)


async def require_plivo_webhook(request: Request):
    body = await request.body() if request.method.upper() == "POST" else b""
    if not plivo_signature_valid(request, body):
        raise HTTPException(status_code=403, detail="Invalid Plivo webhook signature.")
    return body


def plivo_env():
    auth_id = os.getenv("PLIVO_AUTH_ID")
    auth_token = os.getenv("PLIVO_AUTH_TOKEN")
    if not auth_id or not auth_token:
        raise HTTPException(status_code=503, detail="Plivo is not configured. Add PLIVO_AUTH_ID and PLIVO_AUTH_TOKEN in Render.")
    return auth_id, auth_token


def phone_public_base(request):
    return os.getenv("APP_BASE_URL", str(request.base_url).rstrip("/")).rstrip("/")


@app.get("/api/phone/status")
def phone_status(request: Request):
    user_id = session_user(request)
    conn = db()
    row = conn.execute("SELECT phone_number FROM agents WHERE user_id=?", (user_id,)).fetchone()
    conn.close()
    bandwidth_ready = bool(os.getenv("BANDWIDTH_ACCOUNT_ID") and os.getenv("BANDWIDTH_APPLICATION_ID"))
    bandwidth_sms_ready = bool(
        os.getenv("BANDWIDTH_CLIENT_ID")
        and os.getenv("BANDWIDTH_CLIENT_SECRET")
        and os.getenv("BANDWIDTH_MESSAGING_APPLICATION_ID")
    )
    plivo_ready = bool(os.getenv("PLIVO_AUTH_ID") and os.getenv("PLIVO_AUTH_TOKEN"))
    provider = "bandwidth" if bandwidth_ready else ("plivo" if plivo_ready else None)
    inbound_webhook = (
        phone_public_base(request) + "/api/bandwidth/voice/initiate" if bandwidth_ready
        else (phone_public_base(request) + "/api/phone/inbound" if plivo_ready else None)
    )
    return {
        "provider": provider,
        "configured": bandwidth_ready or plivo_ready,
        "phone_number": (row["phone_number"] or "") if row else "",
        "inbound_webhook": inbound_webhook,
        "sms_outbound_configured": bandwidth_sms_ready,
        "outbound_calls_enabled": False
    }


@app.post("/api/phone/config")
async def phone_config(request: Request):
    user_id = session_user(request)
    payload = await request.json()
    number = str(payload.get("phone_number", "")).strip()
    if number and (not number.startswith("+") or not number[1:].isdigit() or len(number) < 8 or len(number) > 16):
        raise HTTPException(status_code=400, detail="Use an international phone number format, such as +12135551234.")
    conn = db()
    conn.execute("UPDATE agents SET phone_number=? WHERE user_id=?", (number, user_id))
    conn.commit()
    conn.close()
    return {"saved": True, "phone_number": number}


@app.get("/api/vapi/status")
def vapi_status(request: Request):
    user_id = session_user(request)
    conn = db()
    row = conn.execute("SELECT vapi_phone_number FROM agents WHERE user_id=?", (user_id,)).fetchone()
    conn.close()
    return {
        "provider": "vapi",
        "phone_number": (row["vapi_phone_number"] or "") if row else "",
        "server_url": phone_public_base(request) + "/api/vapi/server",
        "ready": bool(row and row["vapi_phone_number"])
    }


@app.post("/api/vapi/config")
async def vapi_config(request: Request):
    user_id = session_user(request)
    payload = await request.json()
    number = str(payload.get("phone_number", "")).strip()
    if number and (not number.startswith("+") or not number[1:].isdigit() or len(number) < 8 or len(number) > 16):
        raise HTTPException(status_code=400, detail="Use an international phone number format, such as +12135551234.")
    conn = db()
    conn.execute("UPDATE agents SET vapi_phone_number=? WHERE user_id=?", (number, user_id))
    conn.commit()
    conn.close()
    return {"saved": True, "phone_number": number}


@app.post("/api/vapi/server")
async def vapi_server(request: Request):
    secret = os.getenv("VAPI_WEBHOOK_TOKEN")
    if secret and request.headers.get("authorization", "") != "Bearer " + secret:
        raise HTTPException(status_code=401, detail="Invalid Vapi webhook credential.")
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid Vapi event payload.")
    message = payload.get("message", {}) if isinstance(payload, dict) else {}
    event_type = message.get("type", "")
    call = message.get("call", {}) or {}
    phone_info = message.get("phoneNumber") or call.get("phoneNumber") or {}
    called_number = str(phone_info.get("number", "") if isinstance(phone_info, dict) else phone_info).strip()
    if not called_number:
        called_number = str(call.get("phoneNumberNumber", "")).strip()
    if event_type == "assistant-request":
        conn = db()
        row = conn.execute(
            "SELECT user_id,business_name,agent_name,greeting,instructions,business_type,website,address,service_area,business_hours,services,faqs "
            "FROM agents WHERE vapi_phone_number=?",
            (called_number,)
        ).fetchone()
        conn.close()
        if not row:
            return {"error": "This phone number is not connected to a Voice HQ business yet."}
        context = [
            "Business: " + (row["business_name"] or "the business"),
            "Business type: " + (row["business_type"] or "general"),
            "Website: " + (row["website"] or "not provided"),
            "Address: " + (row["address"] or "not provided"),
            "Service area: " + (row["service_area"] or "not provided"),
            "Hours: " + (row["business_hours"] or "not provided"),
            "Services and approved pricing: " + (row["services"] or "not provided"),
            "FAQs: " + (row["faqs"] or "not provided"),
            "Business instructions: " + (row["instructions"] or "Be friendly and helpful.")
        ]
        system_prompt = (
            "You are " + (row["agent_name"] or "Alex") + ", the natural, professional phone receptionist for this business. "
            "Answer inbound callers only. Never place outbound calls. Be warm, concise, conversational, and accurate. "
            "Ask one question at a time. Never invent prices, availability, policies, or services. "
            "If you cannot answer, take a message and offer a follow-up. Do not claim an appointment is booked unless a booking tool confirms it. "
            "If a caller asks for a text follow-up, collect the number and ask permission; do not send texts yourself. "
            "Business context:\n" + "\n".join(context)
        )
        return {
            "assistant": {
                "name": (row["business_name"] or "Business") + " Receptionist",
                "firstMessage": row["greeting"] or "Thanks for calling! How can I help you today?",
                "model": {
                    "provider": "google",
                    "model": "gemini-2.5-flash",
                    "messages": [{"role": "system", "content": system_prompt}]
                },
                "voice": {"provider": "vapi", "voiceId": "Elliot", "version": 2},
                "transcriber": {"provider": "deepgram", "model": "nova-3", "language": "en"},
                "maxDurationSeconds": 600
            }
        }
    if event_type == "end-of-call-report":
        transcript = (message.get("artifact") or {}).get("transcript") or message.get("transcript") or ""
        if called_number and transcript:
            conn = db()
            row = conn.execute("SELECT user_id FROM agents WHERE vapi_phone_number=?", (called_number,)).fetchone()
            if row:
                conn.execute(
                    "INSERT INTO calls (user_id,mode,transcript,call_uuid) VALUES (?,?,?,?)",
                    (row["user_id"], "inbound", str(transcript)[:20000], call.get("id"))
                )
                conn.commit()
            conn.close()
    return {"received": True}


def bandwidth_access_token():
    client_id = os.getenv("BANDWIDTH_CLIENT_ID", "").strip()
    client_secret = os.getenv("BANDWIDTH_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        raise HTTPException(status_code=503, detail="Bandwidth SMS credentials are not configured.")
    credentials = __import__("base64").b64encode((client_id + ":" + client_secret).encode()).decode()
    req = urllib.request.Request(
        "https://api.bandwidth.com/api/v1/oauth2/token",
        data=b"grant_type=client_credentials",
        headers={
            "Authorization": "Basic " + credentials,
            "Content-Type": "application/x-www-form-urlencoded"
        },
        method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as response:
            result = json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:400]
        raise HTTPException(status_code=502, detail="Bandwidth authentication failed: " + detail)
    except urllib.error.URLError:
        raise HTTPException(status_code=502, detail="Could not reach Bandwidth authentication.")
    token = result.get("access_token") if isinstance(result, dict) else None
    if not token:
        raise HTTPException(status_code=502, detail="Bandwidth did not return an access token.")
    return token


@app.get("/api/sms/status")
def sms_status(request: Request):
    user_id = session_user(request)
    conn = db()
    row = conn.execute("SELECT phone_number FROM agents WHERE user_id=?", (user_id,)).fetchone()
    conn.close()
    bandwidth_ready = bool(
        os.getenv("BANDWIDTH_ACCOUNT_ID") and
        os.getenv("BANDWIDTH_CLIENT_ID") and
        os.getenv("BANDWIDTH_CLIENT_SECRET") and
        os.getenv("BANDWIDTH_MESSAGING_APPLICATION_ID")
    )
    from_number = os.getenv("BANDWIDTH_FROM_NUMBER", "").strip() or ((row["phone_number"] or "") if row else "")
    if bandwidth_ready:
        return {
            "provider": "bandwidth",
            "configured": bool(from_number),
            "from_number": from_number,
            "note": "" if from_number else "Bandwidth credentials are present, but no sending number is configured."
        }

    telnyx_from = os.getenv("TELNYX_FROM_NUMBER", "").strip()
    telnyx_ready = bool(os.getenv("TELNYX_API_KEY") and telnyx_from)
    if telnyx_ready:
        return {
            "provider": "telnyx",
            "configured": True,
            "from_number": telnyx_from,
            "note": ""
        }

    return {
        "provider": None,
        "configured": False,
        "from_number": "",
        "note": "No SMS provider is configured."
    }


@app.post("/api/sms/send")
def sms_send(payload: SMSMessage, request: Request):
    user_id = session_user(request)
    if not payload.consent_confirmed:
        raise HTTPException(status_code=400, detail="Confirm that the customer explicitly agreed to receive this text before sending.")
    destination = payload.to.strip()
    if not destination.startswith("+") or not destination[1:].isdigit() or len(destination) < 8 or len(destination) > 16:
        raise HTTPException(status_code=400, detail="Enter the recipient in international format, e.g. +12135551234.")
    text_body = payload.message.strip()
    if not text_body:
        raise HTTPException(status_code=400, detail="Enter a text message.")
    if "reply stop" not in text_body.lower():
        text_body += "\\nReply STOP to opt out."

    bandwidth_account = os.getenv("BANDWIDTH_ACCOUNT_ID", "").strip()
    bandwidth_app = os.getenv("BANDWIDTH_MESSAGING_APPLICATION_ID", "").strip()
    bandwidth_ready = bool(
        bandwidth_account and bandwidth_app and
        os.getenv("BANDWIDTH_CLIENT_ID") and os.getenv("BANDWIDTH_CLIENT_SECRET")
    )
    if bandwidth_ready:
        conn = db()
        row = conn.execute("SELECT phone_number FROM agents WHERE user_id=?", (user_id,)).fetchone()
        conn.close()
        sender = os.getenv("BANDWIDTH_FROM_NUMBER", "").strip() or ((row["phone_number"] or "") if row else "")
        if not sender:
            raise HTTPException(status_code=503, detail="Save the Bandwidth phone number in Voice HQ before sending texts.")
        token = bandwidth_access_token()
        body = json.dumps({
            "to": [destination],
            "from": sender,
            "text": text_body,
            "applicationId": bandwidth_app
        }).encode()
        endpoint = "https://api.bandwidth.com/v1/build/accounts/" + urllib.parse.quote(bandwidth_account, safe="") + "/messages"
        req = urllib.request.Request(
            endpoint,
            data=body,
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
            method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as response:
                result = json.loads(response.read().decode())
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:500]
            raise HTTPException(status_code=502, detail="Bandwidth could not send the text: " + detail)
        except urllib.error.URLError:
            raise HTTPException(status_code=502, detail="Could not reach Bandwidth messaging.")
        message_id = result.get("id") if isinstance(result, dict) else None
        conn = db()
        conn.execute(
            "INSERT INTO sms_messages (user_id,recipient,message,provider_message_id,status) VALUES (?,?,?,?,?)",
            (user_id, destination, text_body, message_id, "accepted")
        )
        conn.commit()
        conn.close()
        return {"sent": True, "message_id": message_id, "message": "Text accepted by Bandwidth."}

    api_key = os.getenv("TELNYX_API_KEY")
    sender = os.getenv("TELNYX_FROM_NUMBER")
    if not api_key or not sender:
        raise HTTPException(status_code=503, detail="SMS is not connected. Configure Bandwidth SMS credentials or Telnyx.")
    body = json.dumps({"from": sender, "to": destination, "text": text_body}).encode()
    req = urllib.request.Request(
        "https://api.telnyx.com/v2/messages",
        data=body,
        headers={"Authorization": "Bearer " + api_key, "Content-Type": "application/json"},
        method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as response:
            result = json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:500]
        raise HTTPException(status_code=502, detail="Telnyx could not send the text: " + detail)
    except urllib.error.URLError:
        raise HTTPException(status_code=502, detail="Could not reach Telnyx.")
    data = result.get("data", {}) if isinstance(result, dict) else {}
    message_id = data.get("id")
    conn = db()
    conn.execute(
        "INSERT INTO sms_messages (user_id,recipient,message,provider_message_id,status) VALUES (?,?,?,?,?)",
        (user_id, destination, text_body, message_id, "accepted")
    )
    conn.commit()
    conn.close()
    return {"sent": True, "message_id": message_id, "message": "Text accepted by Telnyx."}


def phone_agent_for_user(user_id):
    conn = db()
    row = conn.execute(
        "SELECT business_name,agent_name,greeting,instructions,business_type,website,address,service_area,business_hours,services,faqs "
        "FROM agents WHERE user_id=?", (user_id,)
    ).fetchone()
    conn.close()
    return row


def phone_prompt_xml(user_id, call_uuid, prompt):
    base = os.getenv("APP_BASE_URL", "https://voice-hq-1.onrender.com").rstrip("/")
    action = f"{base}/api/phone/input?user_id={user_id}&call_uuid={urllib.parse.quote(call_uuid or '')}"
    safe_prompt = xml_escape(prompt or "Hello! How can I help you today?")
    safe_action = xml_escape(action, {'"': "&quot;"})
    return plivo_xml(
        f'<Response><GetInput action="{safe_action}" method="POST" inputType="speech" '
        f'speechModel="phone_call" language="en-US" executionTimeout="25" speechEndTimeout="5" '
        f'redirect="true"><Speak>{safe_prompt}</Speak></GetInput>'
        f'<Speak>Sorry, I did not hear anything. Please call again. Goodbye.</Speak><Hangup/></Response>'
    )


@app.get("/api/phone/answer")
async def phone_answer(request: Request, user_id: int):
    await require_plivo_webhook(request)
    call_uuid = request.query_params.get("CallUUID", "")
    agent = phone_agent_for_user(user_id)
    if not agent:
        return plivo_xml("<Response><Speak>This business is not configured yet. Goodbye.</Speak><Hangup/></Response>")
    conn = db()
    conn.execute(
        "INSERT INTO calls (user_id,mode,transcript,call_uuid) VALUES (?,?,?,?)",
        (user_id, "outbound", "", call_uuid or None)
    )
    conn.commit()
    conn.close()
    return phone_prompt_xml(user_id, call_uuid, agent["greeting"] or "Hello! How can I help you today?")


@app.post("/api/phone/inbound")
async def phone_inbound(request: Request):
    body = await require_plivo_webhook(request)
    form = urllib.parse.parse_qs(body.decode(errors="replace"))
    to_number = (form.get("To") or [""])[0].strip()
    call_uuid = (form.get("CallUUID") or [""])[0]
    conn = db()
    row = conn.execute("SELECT user_id FROM agents WHERE phone_number=?", (to_number,)).fetchone()
    conn.close()
    if not row:
        return plivo_xml("<Response><Speak>This number is not connected to a Voice HQ agent. Goodbye.</Speak><Hangup/></Response>")
    user_id = row["user_id"]
    agent = phone_agent_for_user(user_id)
    conn = db()
    conn.execute(
        "INSERT INTO calls (user_id,mode,transcript,call_uuid) VALUES (?,?,?,?)",
        (user_id, "inbound", "", call_uuid or None)
    )
    conn.commit()
    conn.close()
    return phone_prompt_xml(user_id, call_uuid, agent["greeting"] or "Hello! How can I help you today?")


@app.post("/api/phone/input")
async def phone_input(request: Request, user_id: int, call_uuid: str = ""):
    body = await require_plivo_webhook(request)
    form = urllib.parse.parse_qs(body.decode(errors="replace"))
    caller_text = (form.get("Speech") or [""])[0].strip()
    if not caller_text:
        agent = phone_agent_for_user(user_id)
        if not agent:
            return plivo_xml("<Response><Speak>Sorry, this agent is unavailable. Goodbye.</Speak><Hangup/></Response>")
        return phone_prompt_xml(user_id, call_uuid, "Sorry, I missed that. Please say that again. " + (agent["greeting"] or "How can I help you?"))
    agent = phone_agent_for_user(user_id)
    if not agent:
        return plivo_xml("<Response><Speak>Sorry, this agent is unavailable. Goodbye.</Speak><Hangup/></Response>")
    conn = db()
    call = conn.execute(
        "SELECT id,transcript FROM calls WHERE call_uuid=? AND user_id=? ORDER BY id DESC LIMIT 1",
        (call_uuid, user_id)
    ).fetchone() if call_uuid else None
    if not call:
        conn.close()
        return plivo_xml("<Response><Speak>Sorry, this call session expired. Goodbye.</Speak><Hangup/></Response>")
    history = []
    for line in (call["transcript"] or "").splitlines()[-12:]:
        if line.startswith("Caller: "):
            history.append(ChatTurn(role="user", content=line[8:]))
        elif line.startswith("Agent: "):
            history.append(ChatTurn(role="assistant", content=line[7:]))
    reply, ai_status = generate_reply(agent, caller_text, "inbound", history)
    transcript = (call["transcript"] or "") + f"Caller: {caller_text}\nAgent: {reply}\n"
    conn.execute("UPDATE calls SET transcript=? WHERE id=?", (transcript, call["id"]))
    conn.commit()
    conn.close()
    if ai_status != "connected":
        reply = "I'm having trouble reaching my assistant right now. Please leave your name and number after the tone. Goodbye."
        return plivo_xml(f"<Response><Speak>{xml_escape(reply)}</Speak><Hangup/></Response>")
    return phone_prompt_xml(user_id, call_uuid, reply)


def bandwidth_xml(body):
    return Response(
        content='<?xml version="1.0" encoding="UTF-8"?>' + body,
        media_type="application/xml"
    )


def require_bandwidth_webhook(request):
    expected_username = os.getenv("BANDWIDTH_CALLBACK_USERNAME", "")
    expected_password = os.getenv("BANDWIDTH_CALLBACK_PASSWORD", "")
    if not expected_username or not expected_password:
        raise HTTPException(status_code=503, detail="Bandwidth webhook authentication is not configured.")

    authorization = request.headers.get("authorization", "")
    scheme, separator, encoded = authorization.partition(" ")
    if not separator or scheme.lower() != "basic" or not encoded.strip():
        raise HTTPException(
            status_code=401,
            detail="Bandwidth webhook authentication required.",
            headers={"WWW-Authenticate": "Basic"},
        )
    try:
        decoded = base64.b64decode(encoded.strip(), validate=True).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(status_code=401, detail="Invalid webhook credentials.")

    supplied_username, separator, supplied_password = decoded.partition(":")
    if (
        not separator
        or not hmac.compare_digest(supplied_username, expected_username)
        or not hmac.compare_digest(supplied_password, expected_password)
    ):
        raise HTTPException(status_code=401, detail="Invalid webhook credentials.")
    

def bandwidth_event(payload):
    expected_account = os.getenv("BANDWIDTH_ACCOUNT_ID", "").strip()
    expected_app = os.getenv("BANDWIDTH_APPLICATION_ID", "").strip()
    if not expected_account or not expected_app:
        raise HTTPException(status_code=503, detail="Bandwidth is not configured on the server.")
    if str(payload.get("accountId", "")).strip() != expected_account:
        raise HTTPException(status_code=403, detail="Unexpected Bandwidth account.")
    if str(payload.get("applicationId", "")).strip() != expected_app:
        raise HTTPException(status_code=403, detail="Unexpected Bandwidth application.")
    if payload.get("direction") != "inbound":
        raise HTTPException(status_code=403, detail="Only inbound calls are enabled.")


def bandwidth_prompt_xml(user_id, call_id, prompt):
    base = os.getenv("APP_BASE_URL", "https://voice-hq-1.onrender.com").rstrip("/")
    action = base + "/api/bandwidth/voice/gather"
    safe_action = xml_escape(action, {'"': "&quot;"})
    safe_prompt = xml_escape(prompt or "Hello! How can I help you today?")
    return bandwidth_xml(
        f'<Response><Gather input="speech" speechModel="phone_call" language="en-US" '
        f'speechTimeout="8" gatherUrl="{safe_action}" gatherMethod="POST">'
        f'<SpeakSentence>{safe_prompt}</SpeakSentence></Gather>'
        f'<SpeakSentence>Sorry, I did not hear anything. Please call again. Goodbye.</SpeakSentence>'
        f'<Hangup/></Response>'
    )


@app.post("/api/bandwidth/voice/initiate")
async def bandwidth_voice_initiate(request: Request):
    require_bandwidth_webhook(request)
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid Bandwidth event payload.")
    if not isinstance(payload, dict) or payload.get("eventType") != "initiate":
        raise HTTPException(status_code=400, detail="Expected a Bandwidth initiate event.")
    bandwidth_event(payload)
    to_number = str(payload.get("to", "")).strip()
    call_id = str(payload.get("callId", "")).strip()
    if not to_number or not call_id:
        raise HTTPException(status_code=400, detail="Bandwidth event is missing the called number or call ID.")
    conn = db()
    row = conn.execute("SELECT user_id FROM agents WHERE phone_number=?", (to_number,)).fetchone()
    if not row:
        conn.close()
        return bandwidth_xml("<Response><SpeakSentence>This number is not connected to a Voice HQ business. Goodbye.</SpeakSentence><Hangup/></Response>")
    user_id = row["user_id"]
    existing = conn.execute("SELECT id FROM calls WHERE call_uuid=? AND user_id=?", (call_id, user_id)).fetchone()
    if not existing:
        conn.execute(
            "INSERT INTO calls (user_id,mode,transcript,call_uuid) VALUES (?,?,?,?)",
            (user_id, "inbound", "", call_id)
        )
        conn.commit()
    conn.close()
    agent = phone_agent_for_user(user_id)
    return bandwidth_prompt_xml(user_id, call_id, agent["greeting"] or "Hello! How can I help you today?")


@app.post("/api/bandwidth/voice/gather")
async def bandwidth_voice_gather(request: Request):
    require_bandwidth_webhook(request)
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid Bandwidth gather payload.")
    if not isinstance(payload, dict) or payload.get("eventType") != "gather":
        raise HTTPException(status_code=400, detail="Expected a Bandwidth gather event.")
    bandwidth_event(payload)
    call_id = str(payload.get("callId", "")).strip()
    to_number = str(payload.get("to", "")).strip()
    caller_text = str(payload.get("text", "")).strip()
    if not call_id or not to_number:
        raise HTTPException(status_code=400, detail="Bandwidth gather event is missing the call ID or called number.")
    conn = db()
    row = conn.execute(
        "SELECT user_id,business_name,agent_name,greeting,instructions,business_type,website,address,service_area,business_hours,services,faqs "
        "FROM agents WHERE phone_number=?", (to_number,)
    ).fetchone()
    if not row:
        conn.close()
        return bandwidth_xml("<Response><SpeakSentence>This number is not connected to a Voice HQ business. Goodbye.</SpeakSentence><Hangup/></Response>")
    user_id = row["user_id"]
    call = conn.execute(
        "SELECT id,transcript FROM calls WHERE call_uuid=? AND user_id=? ORDER BY id DESC LIMIT 1",
        (call_id, user_id)
    ).fetchone()
    if not call:
        conn.close()
        return bandwidth_xml("<Response><SpeakSentence>Sorry, this call session expired. Goodbye.</SpeakSentence><Hangup/></Response>")
    if not caller_text or caller_text.lower().startswith("speech timeout"):
        conn.close()
        return bandwidth_prompt_xml(user_id, call_id, "Sorry, I missed that. Could you say that again?")
    history = []
    for line in (call["transcript"] or "").splitlines()[-12:]:
        if line.startswith("Caller: "):
            history.append(ChatTurn(role="user", content=line[8:]))
        elif line.startswith("Agent: "):
            history.append(ChatTurn(role="assistant", content=line[7:]))
    agent = tuple(row[key] for key in (
        "business_name", "agent_name", "greeting", "instructions", "business_type",
        "website", "address", "service_area", "business_hours", "services", "faqs"
    ))
    reply, ai_status = generate_reply(agent, caller_text, "inbound", history)
    transcript = (call["transcript"] or "") + f"Caller: {caller_text}\\nAgent: {reply}\\n"
    conn.execute("UPDATE calls SET transcript=? WHERE id=?", (transcript, call["id"]))
    conn.commit()
    conn.close()
    if ai_status != "connected":
        return bandwidth_xml("<Response><SpeakSentence>I'm having trouble reaching my assistant right now. Please try again later. Goodbye.</SpeakSentence><Hangup/></Response>")
    return bandwidth_prompt_xml(user_id, call_id, reply)


@app.get("/api/health")
def health():
    storage_writable = False
    try:
        conn = db()
        conn.execute("SELECT 1").fetchone()
        conn.close()
        storage_writable = True
    except (OSError, sqlite3.Error, psycopg.Error):
        storage_writable = False

    bandwidth_inbound_configured = bool(
        os.getenv("BANDWIDTH_ACCOUNT_ID") and os.getenv("BANDWIDTH_APPLICATION_ID")
    )
    bandwidth_sms_configured = bool(
        os.getenv("BANDWIDTH_CLIENT_ID")
        and os.getenv("BANDWIDTH_CLIENT_SECRET")
        and os.getenv("BANDWIDTH_MESSAGING_APPLICATION_ID")
    )
    plivo_configured = bool(os.getenv("PLIVO_AUTH_ID") and os.getenv("PLIVO_AUTH_TOKEN"))

    if bandwidth_inbound_configured:
        phone_provider = "bandwidth"
        phone_note = "Bandwidth inbound voice is configured at the environment level; confirm the number and callback in Bandwidth. Outbound voice calls are disabled."
    elif plivo_configured:
        phone_provider = "plivo"
        phone_note = "Legacy Plivo credentials are present. Voice HQ's intended phone path is Bandwidth inbound voice; outbound voice calls are disabled."
    else:
        phone_provider = None
        phone_note = "No inbound phone carrier is configured. Browser voice works without a phone number."

    return {
        "ok": storage_writable,
        "service": "Voice HQ",
        "ai_configured": bool(os.getenv("GEMINI_API_KEY") or os.getenv("OPENAI_API_KEY")),
        "ai_provider": "gemini" if os.getenv("GEMINI_API_KEY") else ("openai" if os.getenv("OPENAI_API_KEY") else None),
        "browser_voice_available": True,
        "phone_calls_configured": bandwidth_inbound_configured or plivo_configured,
        "phone_calls_provider": phone_provider,
        "phone_calls_note": phone_note,
        "phone_inbound_configured": bandwidth_inbound_configured or plivo_configured,
        "sms_outbound_configured": bandwidth_sms_configured,
        "outbound_voice_calls_enabled": False,
        "storage_writable": storage_writable,
        "storage_mode": "supabase_postgres" if os.getenv("DATABASE_URL") else ("render_persistent_disk" if str(DB).startswith("/var/data/") else "local_filesystem")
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
    cur = conn.execute("INSERT INTO users(email,password_hash) VALUES (?,?) RETURNING id",
                       (email, password_hash(payload.password)))
    user_id = cur.fetchone()["id"]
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
        "SELECT business_name,agent_name,voice,voice_style,greeting,instructions,business_type,website,address,service_area,business_hours,services,faqs,phone_number FROM agents WHERE user_id=?",
        (user_id,)
    ).fetchone()
    conn.close()
    return dict(zip(["business_name", "agent_name", "voice", "voice_style", "greeting", "instructions", "business_type", "website", "address", "service_area", "business_hours", "services", "faqs", "phone_number"], row))


@app.post("/api/agent")
def save_agent(agent: Agent, request: Request):
    user_id = session_user(request)
    conn = db()
    conn.execute("""
        UPDATE agents SET business_name=?,agent_name=?,voice=?,voice_style=?,
        greeting=?,instructions=?,business_type=?,website=?,address=?,
        service_area=?,business_hours=?,services=?,faqs=? WHERE user_id=?
    """, (agent.business_name, agent.agent_name, agent.voice, agent.voice_style,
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
        f"Business instructions: {instructions} " + business_context +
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
    row = conn.execute("SELECT voice,voice_style FROM agents WHERE user_id=?", (user_id,)).fetchone()
    conn.close()
    voice = (row["voice"] if row else "Kore") or "Kore"
    voice_style = (row["voice_style"] if row else "") or "Warm, natural, confident American receptionist; relaxed conversational pace and clear pronunciation."
    if voice == "default":
        voice = "Kore"

    model = os.getenv("GEMINI_TTS_MODEL", "gemini-3.8-flash-tts")
    body = json.dumps({
        "model": model,
        "input": [{
            "type": "user_input",
            "content": [{
                "type": "text",
                "text": payload.text,
                "annotations": [{
                    "type": "speech_metadata",
                    "style": (
                        voice_style
                    )
                }]
            }]
        }],
        "response_format": {"type": "audio"},
        "generation_config": {
            "speech_config": [{"voice": voice}]
        }
    }).encode()
    req = urllib.request.Request(
        "https://generativelanguage.googleapis.com/v1beta/interactions",
        data=body,
        headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
        method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=45) as response:
            result = json.loads(response.read().decode())

        audio_parts = []
        for step in result.get("steps", []):
            if step.get("type") == "model_output":
                audio_parts.extend(
                    item for item in step.get("content", [])
                    if item.get("type") == "audio" and item.get("data")
                )
        if audio_parts:
            return {
                "audio": audio_parts[-1]["data"],
                "mime_type": audio_parts[-1].get("mime_type", "audio/wav"),
                "voice": voice
            }
        raise HTTPException(status_code=502, detail="Gemini TTS completed without returning audio.")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:700]
        raise HTTPException(status_code=exc.code, detail=f"Gemini voice error: {detail}")
    except urllib.error.URLError:
        raise HTTPException(status_code=502, detail="Voice service could not be reached. Please try again.")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Voice generation failed: {type(exc).__name__}")


@app.websocket("/api/live")
async def live_voice(websocket: WebSocket):
    """Authenticated browser microphone stream using the Gemini 3.8 Live model."""
    try:
        user_id = session_user(websocket)
    except HTTPException:
        await websocket.close(code=4401, reason="Please sign in.")
        return

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        await websocket.close(code=4403, reason="Gemini API key is not configured.")
        return

    conn = db()
    row = conn.execute(
        "SELECT business_name,agent_name,voice,voice_style,greeting,instructions,business_type,website,address,service_area,business_hours,services,faqs FROM agents WHERE user_id=?",
        (user_id,)
    ).fetchone()
    conn.close()
    if not row:
        await websocket.close(code=4404, reason="Business profile not found.")
        return

    voice = (row["voice"] or "Kore").strip()
    if voice == "default":
        voice = "Kore"
    business_context = "\n".join([
        "Business: " + (row["business_name"] or "the business"),
        "Business type: " + (row["business_type"] or "general"),
        "Website: " + (row["website"] or "not provided"),
        "Address: " + (row["address"] or "not provided"),
        "Service area: " + (row["service_area"] or "not provided"),
        "Hours: " + (row["business_hours"] or "not provided"),
        "Services and approved pricing: " + (row["services"] or "not provided"),
        "FAQs: " + (row["faqs"] or "not provided"),
        "Business instructions: " + (row["instructions"] or "Be friendly and helpful.")
    ])
    system_prompt = (
        "You are " + (row["agent_name"] or "Alex") + ", the warm, natural, professional voice receptionist for "
        + (row["business_name"] or "this business") + ". "
        "You are answering an inbound customer conversation. Never place outbound calls. "
        "Speak naturally and concisely, like a helpful human receptionist. Ask one question at a time. "
        "Never invent prices, availability, policies, or services. Do not claim an appointment or transaction is confirmed. "
        "If you cannot answer, offer to take a message. If a customer requests a text follow-up, collect their number "
        "and ask permission; do not send a text yourself. Opening greeting: "
        + (row["greeting"] or "Thanks for calling! How can I help you today?")
        + "\n\nBusiness information:\n" + business_context
    )

    await websocket.accept()
    try:
        # Import lazily so the rest of Voice HQ still starts if the SDK is unavailable.
        from google import genai
        from google.genai import types

        client = genai.Client(
            api_key=api_key,
            http_options={"api_version": "v1beta"}
        )
        config = types.LiveConnectConfig(
            response_modalities=[types.Modality.AUDIO],
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice)
                )
            ),
            system_instruction=types.Content(
                parts=[types.Part(text=system_prompt)]
            )
        )

        async with client.aio.live.connect(model="gemini-3.8-live", config=config) as session:
            async def browser_to_gemini():
                while True:
                    audio_chunk = await websocket.receive_bytes()
                    if audio_chunk:
                        await session.send_realtime_input(
                            audio=types.Blob(
                                data=audio_chunk,
                                mime_type="audio/pcm;rate=16000"
                            )
                        )

            async def gemini_to_browser():
                async for event in session.receive():
                    content = event.server_content
                    if not content:
                        continue
                    if content.interrupted:
                        await websocket.send_json({"type": "interrupted"})
                    if content.input_transcription:
                        await websocket.send_json({
                            "type": "transcript",
                            "speaker": "You",
                            "text": content.input_transcription.text or ""
                        })
                    if content.output_transcription:
                        await websocket.send_json({
                            "type": "transcript",
                            "speaker": "Agent",
                            "text": content.output_transcription.text or ""
                        })
                    if content.model_turn:
                        for part in content.model_turn.parts:
                            if part.inline_data and part.inline_data.data:
                                audio_data = part.inline_data.data
                                if isinstance(audio_data, str):
                                    audio_data = __import__("base64").b64decode(audio_data)
                                await websocket.send_bytes(audio_data)
                    if content.turn_complete:
                        await websocket.send_json({"type": "turn_complete"})

            incoming = asyncio.create_task(browser_to_gemini())
            outgoing = asyncio.create_task(gemini_to_browser())
            done, pending = await asyncio.wait(
                {incoming, outgoing},
                return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                error = task.exception()
                if error and not isinstance(error, WebSocketDisconnect):
                    raise error
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        try:
            await websocket.send_json({
                "type": "error",
                "message": "Live voice could not start: " + type(exc).__name__
            })
            await websocket.close(code=1011)
        except Exception:
            pass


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
        "INSERT INTO leads (user_id,name,phone,email,request,follow_up) VALUES (?,?,?,?,?,?) RETURNING id",
        (user_id, name, phone, email, request_text, follow_up)
    )
    lead_id = cur.fetchone()["id"]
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


@app.get("/service-worker.js")
def service_worker():
    return FileResponse(
        BASE / "static" / "sw.js",
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/"}
    )


app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")


from public_widget import router as public_widget_router
app.include_router(public_widget_router)
