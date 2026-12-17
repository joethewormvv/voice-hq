import base64
import json
import os
import sqlite3
import urllib.error
import urllib.request
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

BASE = Path(__file__).parent
DB = Path(os.getenv("VOICE_HQ_DB", str(BASE / "voice_hq.db")))
app = FastAPI(title="Voice HQ")


def db():
    conn = sqlite3.connect(DB)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS agent (
            id INTEGER PRIMARY KEY CHECK (id=1),
            business_name TEXT, agent_name TEXT, voice TEXT,
            greeting TEXT, instructions TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS calls (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            mode TEXT, transcript TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        INSERT OR IGNORE INTO agent
        VALUES (1,'My Business','Alex','default',
        'Thanks for calling! How can I help?',
        'Be friendly, helpful, and concise.')
    """)
    conn.commit()
    return conn


class Agent(BaseModel):
    business_name: str = Field(default="My Business", max_length=120)
    agent_name: str = Field(default="Alex", max_length=80)
    voice: str = Field(default="default", max_length=120)
    greeting: str = Field(default="Thanks for calling!", max_length=1000)
    instructions: str = Field(default="Be friendly and helpful.", max_length=4000)


class Chat(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    mode: str = Field(default="inbound", pattern="^(inbound|outbound)$")


class Speech(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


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


@app.get("/api/agent")
def get_agent():
    conn = db()
    row = conn.execute(
        "SELECT business_name,agent_name,voice,greeting,instructions FROM agent WHERE id=1"
    ).fetchone()
    conn.close()
    return dict(zip(
        ["business_name", "agent_name", "voice", "greeting", "instructions"], row
    ))


@app.post("/api/agent")
def save_agent(agent: Agent):
    conn = db()
    conn.execute("""
        UPDATE agent SET business_name=?,agent_name=?,voice=?,
        greeting=?,instructions=? WHERE id=1
    """, (agent.business_name, agent.agent_name, agent.voice,
          agent.greeting, agent.instructions))
    conn.commit()
    conn.close()
    return {"saved": True}


def generate_reply(agent, message, mode):
    business, name, greeting, instructions = agent
    system_prompt = (
        f"You are {name}, the voice assistant for {business}. "
        f"Call direction: {mode}. Your opening greeting is: {greeting} "
        f"Business instructions: {instructions} "
        "Speak naturally and concisely, as in a real phone conversation. "
        "Ask one question at a time. Never claim an appointment, purchase, "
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
                "contents": [{"role": "user", "parts": [{"text": message}]}],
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
def chat(payload: Chat):
    conn = db()
    agent = conn.execute(
        "SELECT business_name,agent_name,greeting,instructions FROM agent WHERE id=1"
    ).fetchone()
    reply, ai_status = generate_reply(agent, payload.message, payload.mode)
    transcript = f"Caller: {payload.message}\nAgent: {reply}"
    conn.execute(
        "INSERT INTO calls (mode,transcript) VALUES (?,?)",
        (payload.mode, transcript)
    )
    conn.commit()
    conn.close()
    return {"reply": reply, "ai_status": ai_status}



@app.post("/api/speak")
def speak(payload: Speech):
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise HTTPException(status_code=503, detail="Gemini API key is not configured.")

    conn = db()
    row = conn.execute("SELECT voice FROM agent WHERE id=1").fetchone()
    conn.close()
    voice = (row[0] if row else "Kore") or "Kore"
    if voice == "default":
        voice = "Kore"

    model = os.getenv("GEMINI_TTS_MODEL", "gemini-3.8-flash-lite-tts")
    body = json.dumps({
        "contents": [{
            "role": "user",
            "parts": [{
                "text": payload.text,
                "speechMetadata": {"style": "Warm, natural, friendly human conversation. Clear pronunciation, relaxed moderate pace, and natural pauses. Helpful and confident, never robotic."}
            }]
        }],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"voice": voice}}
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
        audio = next((p.get("inlineData") for p in parts if p.get("inlineData", {}).get("data")), None)
        if not audio:
            raise HTTPException(status_code=502, detail="Gemini TTS returned no audio. Try again or check TTS model access.")
        return {"audio": audio["data"], "mime_type": audio.get("mimeType", "audio/wav"), "voice": voice}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:700]
        raise HTTPException(status_code=exc.code, detail=f"Gemini voice error: {detail}")
    except urllib.error.URLError:
        raise HTTPException(status_code=502, detail="Voice service could not be reached. Please try again.")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Voice generation failed: {type(exc).__name__}")


@app.get("/api/calls")
def calls():
    conn = db()
    rows = conn.execute(
        "SELECT id,mode,transcript,created_at FROM calls ORDER BY id DESC LIMIT 50"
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
