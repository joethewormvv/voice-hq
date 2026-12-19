from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
import secrets
import json
import os
import urllib.request
import urllib.error

from server import db, session_user, generate_reply, ChatTurn

router = APIRouter()
from collections import defaultdict, deque
import time

_request_windows = defaultdict(deque)

def enforce_public_rate_limit(request: Request):
    ip = request.client.host if request.client else "unknown"
    now = time.time()
    window = _request_windows[ip]
    while window and now - window[0] > 60:
        window.popleft()
    if len(window) >= 20:
        raise HTTPException(status_code=429, detail="Too many messages. Please wait a minute and try again.")
    window.append(now)


class PublicChat(BaseModel):
    message: str = Field(min_length=1, max_length=1200)
    history: list[ChatTurn] = Field(default_factory=list, max_length=8)

@router.get("/api/widget/key")
def widget_key(request: Request):
    user_id = session_user(request)
    conn = db()
    conn.execute("CREATE TABLE IF NOT EXISTS widget_keys (user_id INTEGER PRIMARY KEY, widget_id TEXT UNIQUE NOT NULL)")
    row = conn.execute("SELECT widget_id FROM widget_keys WHERE user_id=?", (user_id,)).fetchone()
    if not row:
        token = secrets.token_urlsafe(24)
        conn.execute("INSERT INTO widget_keys(user_id,widget_id) VALUES (?,?)", (user_id, token))
        conn.commit()
    else:
        token = row["widget_id"]
    conn.close()
    base = str(request.base_url).rstrip("/")
    return {"widget_id": token, "url": f"{base}/widget/{token}", "script": f'<script src="{base}/static/widget.js" data-widget="{token}" defer></script>'}

@router.post("/api/widget/key/rotate")
def rotate_widget_key(request: Request):
    user_id = session_user(request)
    token = secrets.token_urlsafe(24)
    conn = db()
    conn.execute("CREATE TABLE IF NOT EXISTS widget_keys (user_id INTEGER PRIMARY KEY, widget_id TEXT UNIQUE NOT NULL)")
    conn.execute("INSERT INTO widget_keys(user_id,widget_id) VALUES (?,?) ON CONFLICT(user_id) DO UPDATE SET widget_id=excluded.widget_id", (user_id, token))
    conn.commit()
    conn.close()
    base = str(request.base_url).rstrip("/")
    return {"widget_id": token, "url": f"{base}/widget/{token}", "script": f'<script src="{base}/static/widget.js" data-widget="{token}" defer></script>'}

@router.get("/widget/{widget_id}", response_class=HTMLResponse)
def widget_frame(widget_id: str):
    conn = db()
    conn.execute("CREATE TABLE IF NOT EXISTS widget_keys (user_id INTEGER PRIMARY KEY, widget_id TEXT UNIQUE NOT NULL)")
    owner = conn.execute("SELECT user_id FROM widget_keys WHERE widget_id=?", (widget_id,)).fetchone()
    conn.close()
    if not owner:
        raise HTTPException(status_code=404, detail="This Voice HQ widget is not available.")
    return HTMLResponse("""<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><style>
*{box-sizing:border-box}body{margin:0;background:#10182b;color:#f7f8ff;font:15px Arial,sans-serif}header{padding:14px;background:#202d4b;font-weight:bold}#log{height:290px;overflow:auto;padding:12px}.bubble{padding:10px 12px;border-radius:12px;margin:8px 0;white-space:pre-wrap;line-height:1.4;max-width:92%}.bot{background:#253452}.user{background:#4c4f9b;margin-left:auto}footer{padding:10px;display:flex;gap:7px;border-top:1px solid #34415d}textarea{min-width:0;flex:1;resize:none;border-radius:9px;padding:10px;background:#0b1222;color:white;border:1px solid #465574}button{border:0;border-radius:9px;padding:10px;background:#9da5ff;color:#10152a;font-weight:bold}small{display:block;padding:0 12px 10px;color:#aebbd5}</style></head><body>
<header id="brand">Talk to our AI assistant</header><div id="log"><div class="bubble bot" id="welcome">Hi! How can I help you today?</div></div><small>AI assistant · Browser voice available · Not a phone call</small>
<footer><textarea id="msg" rows="2" placeholder="Type your message…"></textarea><button id="send">Send</button><button id="mic" title="Speak">🎙</button></footer>
<script>
const wid=location.pathname.split('/').pop(),log=document.getElementById('log');let history=[];
function add(t,c){const d=document.createElement('div');d.className='bubble '+c;d.textContent=t;log.appendChild(d);log.scrollTop=log.scrollHeight;return d}
async function send(){const box=document.getElementById('msg'),message=box.value.trim();if(!message)return;box.value='';add(message,'user');const wait=add('One moment…','bot');document.getElementById('send').disabled=true;try{const r=await fetch('/api/widget/'+encodeURIComponent(wid)+'/chat',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({message,history:history.slice(-8)})});const d=await r.json();if(!r.ok)throw Error(d.detail||'Could not connect');wait.textContent=d.reply;history.push({role:'user',content:message},{role:'assistant',content:d.reply});try{const vr=await fetch('/api/widget/'+encodeURIComponent(wid)+'/speak',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({message:d.reply})});if(vr.ok){const vd=await vr.json();const audio=new Audio('data:'+vd.mime_type+';base64,'+vd.audio);await audio.play()}else if('speechSynthesis'in window){speechSynthesis.cancel();const u=new SpeechSynthesisUtterance(d.reply);u.rate=.96;speechSynthesis.speak(u)}}catch(voiceError){if('speechSynthesis'in window){const u=new SpeechSynthesisUtterance(d.reply);speechSynthesis.speak(u)}}}catch(e){wait.textContent='Sorry, the assistant is temporarily unavailable. Please try again.'}finally{document.getElementById('send').disabled=false}}
document.getElementById('send').onclick=send;document.getElementById('msg').addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();send()}});document.getElementById('welcome').textContent='Hi! How can I help you today?';
const SR=window.SpeechRecognition||window.webkitSpeechRecognition;if(SR){document.getElementById('mic').onclick=()=>{const rec=new SR();rec.lang='en-US';rec.onresult=e=>{document.getElementById('msg').value=e.results[0][0].transcript;send()};rec.start()}}else{document.getElementById('mic').disabled=true}
fetch('/api/widget/'+encodeURIComponent(wid)+'/config').then(r=>r.json()).then(d=>{if(d.business_name){document.getElementById('brand').textContent='Talk to '+d.business_name;document.getElementById('welcome').textContent=d.greeting||'Hi! How can I help?'}}).catch(()=>{});
</script></body></html>""")

@router.get("/api/widget/{widget_id}/config")
def widget_config(widget_id: str):
    conn = db()
    conn.execute("CREATE TABLE IF NOT EXISTS widget_keys (user_id INTEGER PRIMARY KEY, widget_id TEXT UNIQUE NOT NULL)")
    owner = conn.execute("SELECT user_id FROM widget_keys WHERE widget_id=?", (widget_id,)).fetchone()
    if not owner:
        conn.close()
        raise HTTPException(status_code=404, detail="Widget not found.")
    row = conn.execute("SELECT business_name,greeting FROM agents WHERE user_id=?", (owner["user_id"],)).fetchone()
    conn.close()
    return {"business_name": row["business_name"] or "our business", "greeting": row["greeting"] or "Hi! How can I help you today?"}

@router.post("/api/widget/{widget_id}/chat")
def public_widget_chat(widget_id: str, payload: PublicChat, request: Request):
    enforce_public_rate_limit(request)
    conn = db()
    conn.execute("CREATE TABLE IF NOT EXISTS widget_keys (user_id INTEGER PRIMARY KEY, widget_id TEXT UNIQUE NOT NULL)")
    owner = conn.execute("SELECT user_id FROM widget_keys WHERE widget_id=?", (widget_id,)).fetchone()
    if not owner:
        conn.close()
        raise HTTPException(status_code=404, detail="Widget not found.")
    agent = conn.execute("SELECT business_name,agent_name,greeting,instructions,business_type,website,address,service_area,business_hours,services,faqs FROM agents WHERE user_id=?", (owner["user_id"],)).fetchone()
    if not agent:
        conn.close()
        raise HTTPException(status_code=404, detail="Business assistant not configured.")
    reply, status = generate_reply(agent, payload.message, "website visitor", payload.history)
    transcript = "\\n".join([("Visitor: " if t.role == "user" else "Assistant: ") + t.content for t in payload.history[-8:]] + ["Visitor: " + payload.message, "Assistant: " + reply])
    conn.execute("INSERT INTO calls(user_id,mode,transcript) VALUES (?,?,?)", (owner["user_id"], "website", transcript))
    conn.commit()
    conn.close()
    return {"reply": reply, "status": status}


@router.post("/api/widget/{widget_id}/speak")
def public_widget_speak(widget_id: str, payload: PublicChat, request: Request):
    enforce_public_rate_limit(request)
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise HTTPException(status_code=503, detail="Natural AI voice is not configured.")
    conn = db()
    conn.execute("CREATE TABLE IF NOT EXISTS widget_keys (user_id INTEGER PRIMARY KEY, widget_id TEXT UNIQUE NOT NULL)")
    owner = conn.execute("SELECT user_id FROM widget_keys WHERE widget_id=?", (widget_id,)).fetchone()
    if not owner:
        conn.close()
        raise HTTPException(status_code=404, detail="Widget not found.")
    row = conn.execute("SELECT voice,voice_style FROM agents WHERE user_id=?", (owner["user_id"],)).fetchone()
    conn.close()
    voice = (row["voice"] if row else "Kore") or "Kore"
    if voice == "default":
        voice = "Kore"
    style = (row["voice_style"] if row else "") or "Warm, natural, confident American receptionist; relaxed conversational pace and clear pronunciation."
    body = json.dumps({
        "model": os.getenv("GEMINI_TTS_MODEL", "gemini-3.8-flash-tts"),
        "input": [{"type": "user_input", "content": [{"type": "text", "text": payload.message,
            "annotations": [{"type": "speech_metadata", "style": style}]}]}],
        "response_format": {"type": "audio"},
        "generation_config": {"speech_config": [{"voice": voice}]}
    }).encode()
    req = urllib.request.Request("https://generativelanguage.googleapis.com/v1beta/interactions",
        data=body, headers={"Content-Type": "application/json", "x-goog-api-key": api_key}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=45) as response:
            result = json.loads(response.read().decode())
        for step in result.get("steps", []):
            if step.get("type") == "model_output":
                for item in step.get("content", []):
                    if item.get("type") == "audio" and item.get("data"):
                        return {"audio": item["data"], "mime_type": item.get("mime_type", "audio/wav")}
        raise HTTPException(status_code=502, detail="Voice service returned no audio.")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:400]
        raise HTTPException(status_code=502, detail="Voice service error: " + detail)
    except urllib.error.URLError:
        raise HTTPException(status_code=502, detail="Voice service could not be reached.")
