
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel
from pathlib import Path
import sqlite3
import json
import urllib.request

BASE = Path(__file__).parent
DB = BASE / "voice_hq.db"

app = FastAPI(title="Voice HQ")

def db():
    conn = sqlite3.connect(DB)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS agent (
            id INTEGER PRIMARY KEY CHECK (id=1),
            business_name TEXT,
            agent_name TEXT,
            voice TEXT,
            greeting TEXT,
            instructions TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS calls (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            mode TEXT,
            transcript TEXT,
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
    business_name: str = "My Business"
    agent_name: str = "Alex"
    voice: str = "default"
    greeting: str = "Thanks for calling!"
    instructions: str = "Be friendly and helpful."

class Chat(BaseModel):
    message: str
    mode: str = "inbound"

@app.get("/api/health")
def health():
    return {"ok": True, "service": "Voice HQ"}

@app.get("/api/agent")
def get_agent():
    conn = db()
    row = conn.execute(
        "SELECT business_name,agent_name,voice,greeting,instructions FROM agent WHERE id=1"
    ).fetchone()
    conn.close()
    return dict(zip(
        ["business_name","agent_name","voice","greeting","instructions"], row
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

@app.post("/api/chat")
def chat(payload: Chat):
    conn = db()
    row = conn.execute(
        "SELECT agent_name,instructions FROM agent WHERE id=1"
    ).fetchone()
    agent_name, instructions = row

    prompt = (
        f"You are {agent_name}, a business phone assistant. "
        f"Instructions: {instructions}\nCaller: {payload.message}"
    )

    answer = (
        "Thanks for reaching out. I can take a message "
        "and have the business follow up."
    )

    try:
        req = urllib.request.Request(
            "http://127.0.0.1:11434/api/chat",
            data=json.dumps({
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": prompt}],
                "stream": False
            }).encode(),
            headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=2) as response:
            answer = json.loads(response.read().decode())["message"]["content"]
    except Exception:
        pass

    conn.execute(
        "INSERT INTO calls (mode,transcript) VALUES (?,?)",
        (payload.mode, payload.message)
    )
    conn.commit()
    conn.close()
    return {"reply": answer}

@app.get("/api/calls")
def calls():
    conn = db()
    rows = conn.execute(
        "SELECT id,mode,transcript,created_at FROM calls ORDER BY id DESC LIMIT 50"
    ).fetchall()
    conn.close()
    return [
        {"id":r[0],"mode":r[1],"transcript":r[2],"created_at":r[3]}
        for r in rows
    ]

@app.get("/")
def home():
    return FileResponse(BASE / "static" / "index.html")

app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
