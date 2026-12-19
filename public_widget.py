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
        raise HTTPException(status_code=404, detail="This Voice HQ receptionist link is not available.")
    return HTMLResponse("""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#101827"><meta name="robots" content="noindex,nofollow">
<title>AI Receptionist</title>
<style>
:root{color-scheme:dark;--bg:#0b1220;--panel:#121d30;--line:#26364f;--muted:#9aabc4;--ink:#f5f7fb;--accent:#a9b4ff;--accent-ink:#12182b;--green:#78d6ad}
*{box-sizing:border-box}body{margin:0;min-height:100vh;background:radial-gradient(ellipse at 50% -15%,#29385b 0,transparent 52%),var(--bg);color:var(--ink);font:15px/1.5 Inter,ui-sans-serif,system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;display:flex;justify-content:center;padding:22px 14px env(safe-area-inset-bottom)}
.shell{width:min(100%,620px);display:flex;flex-direction:column;min-height:min(850px,calc(100dvh - 44px));background:linear-gradient(160deg,#17243a,#101a2b 45%);border:1px solid #2b3a53;border-radius:24px;overflow:hidden;box-shadow:0 24px 80px #0008}
header{padding:24px 24px 18px;border-bottom:1px solid var(--line);display:flex;align-items:center;gap:14px}.mark{width:46px;height:46px;border-radius:15px;background:linear-gradient(145deg,#c4cbff,#8290f4);display:grid;place-items:center;color:#151b32;font-size:23px;flex:none}.eyebrow{font-size:11px;text-transform:uppercase;letter-spacing:.13em;color:var(--muted);font-weight:750}h1{font-size:20px;line-height:1.2;margin:3px 0 0;font-weight:750}.online{margin-left:auto;white-space:nowrap;font-size:11px;color:var(--green);display:flex;align-items:center;gap:7px}.dot{width:7px;height:7px;border-radius:50%;background:var(--green);box-shadow:0 0 12px #78d6ad88}
.intro{padding:21px 24px 8px}.intro p{margin:0;color:#c0cbe0;font-size:14px}.privacy{margin-top:10px!important;color:var(--muted)!important;font-size:12px!important}
#log{flex:1;min-height:240px;max-height:55vh;overflow-y:auto;padding:16px 20px 22px;display:flex;flex-direction:column;gap:10px;scroll-behavior:smooth}.bubble{max-width:88%;padding:12px 15px;border-radius:17px;white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.5}.bot{align-self:flex-start;background:#202e46;border:1px solid #30415c;border-bottom-left-radius:5px}.user{align-self:flex-end;background:#a9b4ff;color:#151b32;border-bottom-right-radius:5px}.typing{color:var(--muted);font-style:italic}
.composer{padding:15px 18px 18px;background:#0e1829;border-top:1px solid var(--line)}.tools{display:flex;gap:9px;align-items:center}.inputwrap{display:flex;align-items:center;gap:8px;flex:1;min-width:0;background:#17243a;border:1px solid #34445f;border-radius:15px;padding:5px 8px 5px 13px}.inputwrap:focus-within{border-color:var(--accent);box-shadow:0 0 0 3px #a9b4ff20}textarea{width:100%;min-width:0;resize:none;border:0;outline:0;background:transparent;color:var(--ink);font:inherit;line-height:1.4;max-height:110px;padding:8px 0}textarea::placeholder{color:#8292ad}button{font:inherit;font-weight:700;cursor:pointer;border:0;transition:transform .15s,opacity .15s}button:active{transform:scale(.97)}button:disabled{opacity:.45;cursor:not-allowed}.send{width:46px;height:46px;border-radius:13px;background:var(--accent);color:var(--accent-ink);font-size:19px;flex:none}.mic{width:46px;height:46px;border-radius:13px;background:#263550;color:#e4eaff;border:1px solid #3c4d6b;flex:none;font-size:18px}.mic.listening{background:#8b3b52;border-color:#db8297;color:white;animation:pulse 1.2s infinite}.secondary{margin-top:10px;width:100%;display:flex;justify-content:center;align-items:center;gap:8px;background:transparent;color:#c3cce0;padding:9px;font-size:12px}.secondary:hover{color:white}.status{min-height:18px;padding:8px 3px 0;color:var(--muted);font-size:12px;text-align:center}.foot{padding:11px 18px;text-align:center;border-top:1px solid #202e44;color:#8090aa;font-size:11px}.foot strong{color:#bdc8df;font-weight:650}
@keyframes pulse{50%{box-shadow:0 0 0 6px #db829722}}@media(max-width:520px){body{padding:0;background:var(--bg)}.shell{min-height:100dvh;border:0;border-radius:0;box-shadow:none}.intro{padding:18px 19px 5px}header{padding:19px}.bubble{max-width:92%}#log{max-height:none;padding:15px}.composer{padding:12px 13px calc(14px + env(safe-area-inset-bottom))}}
@media(prefers-reduced-motion:reduce){*,*::before,*::after{scroll-behavior:auto!important;animation:none!important;transition:none!important}}
</style>
</head>
<body>
<main class="shell">
<header><div class="mark" aria-hidden="true">✦</div><div><div class="eyebrow">Virtual front desk</div><h1 id="brand">AI Receptionist</h1></div><div class="online"><span class="dot"></span>Ready to help</div></header>
<section class="intro"><p id="introText">Welcome! Ask a question, request a service, or tell us how we can help. You can type or speak naturally.</p><p class="privacy">You’re chatting with an AI assistant. Please don’t share passwords or payment-card details.</p></section>
<section id="log" role="log" aria-live="polite" aria-relevant="additions text"><div class="bubble bot" id="welcome">Hi! How can I help you today?</div></section>
<section class="composer" aria-label="Message the receptionist">
<div class="tools"><div class="inputwrap"><textarea id="msg" rows="1" maxlength="1200" aria-label="Your message" placeholder="Type your message…"></textarea></div><button class="mic" id="mic" type="button" aria-label="Speak your message" title="Speak your message">🎙</button><button class="send" id="send" type="button" aria-label="Send message">↑</button></div>
<button class="secondary" id="listen" type="button">▶ Listen to the last reply</button>
<div class="status" id="status" role="status" aria-live="polite">Microphone access is optional. You can always type.</div>
</section>
<footer class="foot">Powered by <strong>Voice HQ</strong> · Browser-based AI receptionist · Not a phone call</footer>
</main>
<script>
const wid=location.pathname.split('/').pop(),log=document.getElementById('log'),box=document.getElementById('msg'),sendButton=document.getElementById('send'),micButton=document.getElementById('mic'),statusEl=document.getElementById('status'),listenButton=document.getElementById('listen');
let history=[],lastReply='',busy=false,recognition=null,lastAudio=null;
function add(text,kind){const node=document.createElement('div');node.className='bubble '+kind;node.textContent=text;log.appendChild(node);log.scrollTop=log.scrollHeight;return node}
function setStatus(text){statusEl.textContent=text}
function setBusy(value){busy=value;sendButton.disabled=value;box.disabled=value;sendButton.textContent=value?'…':'↑'}
function fallbackSpeak(text){if(!('speechSynthesis'in window)){setStatus('Audio playback is not supported in this browser.');return}speechSynthesis.cancel();const utterance=new SpeechSynthesisUtterance(text);utterance.rate=.96;speechSynthesis.speak(utterance);setStatus('Speaking with your device voice.')}
async function speakReply(text){lastReply=text;listenButton.disabled=false;try{const response=await fetch('/api/widget/'+encodeURIComponent(wid)+'/speak',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({message:text})});if(!response.ok)throw new Error('Natural voice is unavailable');const data=await response.json();if(!data.audio)throw new Error('No audio returned');if(lastAudio){lastAudio.pause();lastAudio=null}const audio=new Audio('data:'+(data.mime_type||'audio/wav')+';base64,'+data.audio);lastAudio=audio;await audio.play();setStatus('Voice reply playing.');}catch(error){fallbackSpeak(text)}}
async function send(){if(busy)return;const message=box.value.trim();if(!message)return;box.value='';box.style.height='auto';add(message,'user');const pending=add('Thinking…','bot typing');setBusy(true);setStatus('Connecting to the receptionist…');try{const response=await fetch('/api/widget/'+encodeURIComponent(wid)+'/chat',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({message,history:history.slice(-8)})});const data=await response.json();if(!response.ok)throw new Error(data.detail||'The receptionist could not reply.');pending.classList.remove('typing');pending.textContent=data.reply;history.push({role:'user',content:message},{role:'assistant',content:data.reply});history=history.slice(-8);lastReply=data.reply;listenButton.disabled=false;setStatus('Reply ready. Tap Listen to hear it aloud.');}catch(error){pending.textContent='Sorry, I couldn’t connect just now. Please try again in a moment.';setStatus(error.message||'Connection problem.')}finally{setBusy(false);box.focus()}}
sendButton.addEventListener('click',send);box.addEventListener('input',()=>{box.style.height='auto';box.style.height=Math.min(box.scrollHeight,110)+'px'});box.addEventListener('keydown',event=>{if(event.key==='Enter'&&!event.shiftKey){event.preventDefault();send()}});
listenButton.addEventListener('click',()=>{if(lastReply)speakReply(lastReply)});
const SpeechRecognition=window.SpeechRecognition||window.webkitSpeechRecognition;
if(SpeechRecognition){recognition=new SpeechRecognition();recognition.lang=navigator.language||'en-US';recognition.interimResults=false;recognition.maxAlternatives=1;recognition.onstart=()=>{micButton.classList.add('listening');micButton.setAttribute('aria-label','Stop listening');micButton.textContent='■';setStatus('Listening… speak now.')};recognition.onresult=event=>{box.value=event.results[0][0].transcript;box.dispatchEvent(new Event('input'));setStatus('Got it. Sending your message…');send()};recognition.onerror=event=>{setStatus(event.error==='not-allowed'?'Microphone permission was blocked. You can type instead.':'Could not hear that. Tap the microphone and try again.');};recognition.onend=()=>{micButton.classList.remove('listening');micButton.setAttribute('aria-label','Speak your message');micButton.textContent='🎙'};micButton.addEventListener('click',()=>{if(busy)return;try{if(micButton.classList.contains('listening'))recognition.stop();else recognition.start()}catch(error){setStatus('Microphone is busy. Try again in a moment.')}})}else{micButton.disabled=true;micButton.title='Voice input is not supported in this browser';setStatus('Voice input is not supported here. You can still type your message.')}
fetch('/api/widget/'+encodeURIComponent(wid)+'/config').then(response=>{if(!response.ok)throw new Error('Config unavailable');return response.json()}).then(data=>{const name=data.business_name||'our business';document.title='Talk to '+name;document.getElementById('brand').textContent=name+' Receptionist';document.getElementById('introText').textContent='Welcome to '+name+'. Ask a question, request a service, or tell us how we can help.';document.getElementById('welcome').textContent=data.greeting||'Hi! How can I help you today?'}).catch(()=>{});
</script>
</body></html>""")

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
