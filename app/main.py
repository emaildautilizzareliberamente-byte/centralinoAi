"""Applicazione FastAPI: Dashboard Web, API REST, WebSocket live e avvio AudioSocket."""

import asyncio
import logging
import sqlite3
import tempfile
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Set

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from pydantic import BaseModel

from .audiosocket_server import AudioSocketManager, INCOMING_CALLER_MAP
from .config import BASE_DIR, DB_PATH, RECORDINGS_DIR
from .db import (
    delete_call,
    delete_contact,
    get_call,
    get_contact_by_phone,
    get_settings,
    init_db,
    list_calls,
    list_contacts,
    save_contact,
    update_settings,
)
from .sip_manager import get_sip_status, write_pjsip_config

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("centralino.main")

_ws_clients: Set[WebSocket] = set()
_ws_lock = asyncio.Lock()


async def broadcast_event(event: dict) -> None:
    async with _ws_lock:
        dead = []
        for ws in _ws_clients:
            try:
                await ws.send_json(event)
            except Exception:
                dead.append(ws)
        for ws in dead:
            _ws_clients.discard(ws)


audio_manager = AudioSocketManager(broadcast_event=broadcast_event)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    await audio_manager.start()
    yield
    await audio_manager.stop()


app = FastAPI(title="Centralino AI - Gemini 4 Live", lifespan=lifespan)


class SettingsUpdate(BaseModel):
    gemini_api_key: Optional[str] = None
    gemini_live_model: Optional[str] = None
    gemini_summary_model: Optional[str] = None
    gemini_voice: Optional[str] = None
    system_prompt: Optional[str] = None
    welcome_message: Optional[str] = None
    vad_silence_ms: Optional[int] = None
    paused: Optional[bool] = None
    sip_server: Optional[str] = None
    sip_username: Optional[str] = None
    sip_password: Optional[str] = None
    sip_port: Optional[str] = None
    sip_transport: Optional[str] = None


class CallerRegister(BaseModel):
    uuid: str
    caller_id: str


class ContactCreate(BaseModel):
    phone_number: str
    name: str
    relation: Optional[str] = ""
    notes: Optional[str] = ""


@app.get("/", response_class=HTMLResponse)
async def index():
    html_path = BASE_DIR / "static" / "index.html"
    if not html_path.exists():
        return HTMLResponse("<h1>Dashboard non trovata</h1>", status_code=500)
    return HTMLResponse(html_path.read_text(encoding="utf-8"))


@app.get("/api/status")
async def api_status():
    settings = get_settings()
    sip = get_sip_status()
    active_call = audio_manager.get_active_call_info()
    return {
        "sip": sip,
        "paused": settings.get("paused", "false").lower() == "true",
        "api_key_configured": bool(settings.get("gemini_api_key", "").strip()),
        "active_call": active_call,
        "model": settings.get("gemini_live_model", "gemini-4-live"),
        "voice": settings.get("gemini_voice", "Aoede"),
    }


@app.get("/api/settings")
async def api_get_settings():
    s = get_settings()
    # Maschera la API key e la password SIP solo in visualizzazione parziale
    key = s.get("gemini_api_key", "")
    masked_key = f"{key[:6]}...{key[-4:]}" if len(key) > 12 else ("*" * len(key) if key else "")
    return {
        **s,
        "gemini_api_key": "",
        "gemini_api_key_masked": masked_key,
        "gemini_api_key_set": bool(key),
        "sip_password": "",
        "sip_password_set": bool(s.get("sip_password", "")),
        "paused": s.get("paused", "false").lower() == "true",
    }


@app.post("/api/settings")
async def api_update_settings(payload: SettingsUpdate):
    updates: Dict[str, str] = {}
    data = payload.model_dump(exclude_none=True)

    for k, v in data.items():
        if k in ("gemini_api_key", "sip_password") and str(v).strip() == "":
            # Non sovrascrivere se lasciato vuoto nel form
            continue
        if k == "paused":
            updates[k] = "true" if v else "false"
        else:
            updates[k] = str(v)

    new_settings = update_settings(updates)

    if "ambiance_environment" in updates:
        env_name = updates["ambiance_environment"]
        for call in audio_manager.active_calls.values():
            if call.ambiance:
                call.ambiance.set_environment(env_name)
                logger.info("Ambiente sonoro aggiornato live via API: %s", env_name)

    sip_result = None
    if any(k.startswith("sip_") for k in updates):
        ok, msg = write_pjsip_config(
            server=new_settings.get("sip_server", ""),
            username=new_settings.get("sip_username", ""),
            password=new_settings.get("sip_password", ""),
            port=new_settings.get("sip_port", "5060"),
            transport=new_settings.get("sip_transport", "udp"),
        )
        sip_result = {"ok": ok, "message": msg}

    await broadcast_event({
        "type": "status_changed",
        "paused": new_settings.get("paused", "false").lower() == "true",
    })
    return {"ok": True, "sip_reload": sip_result}


@app.post("/api/pause")
async def api_toggle_pause(paused: Optional[bool] = None):
    current = get_settings().get("paused", "false").lower() == "true"
    target = (not current) if paused is None else paused
    update_settings({"paused": "true" if target else "false"})
    await broadcast_event({"type": "status_changed", "paused": target})
    return {"ok": True, "paused": target}


@app.post("/api/register-caller")
async def api_register_caller(payload: CallerRegister):
    INCOMING_CALLER_MAP[payload.uuid] = payload.caller_id
    return {"ok": True}


@app.get("/api/contacts")
async def api_get_contacts():
    return list_contacts()


@app.post("/api/contacts")
async def api_save_contact(payload: ContactCreate):
    save_contact(payload.phone_number, payload.name, payload.relation or "", payload.notes or "")
    return {"ok": True}


@app.delete("/api/contacts/{contact_id}")
async def api_delete_contact(contact_id: int):
    success = delete_contact(contact_id)
    if not success:
        raise HTTPException(status_code=404, detail="Contatto non trovato")
    return {"ok": True}


@app.get("/api/calls")
async def api_list_calls(limit: int = 100):
    calls: List[dict] = list_calls(limit=limit)
    for c in calls:
        rec = c.get("recording_path", "")
        c["has_recording"] = bool(rec and Path(rec).exists())
    return calls


@app.get("/api/calls/{call_id}/audio")
async def api_call_audio(call_id: str, request: Request):
    call = get_call(call_id)
    if not call:
        raise HTTPException(status_code=404, detail="Chiamata non trovata")
    rec_path = Path(call.get("recording_path", ""))
    if not rec_path.exists():
        # Fallback percorso standard
        rec_path = RECORDINGS_DIR / f"{call_id}.wav"
    if not rec_path.exists():
        raise HTTPException(status_code=404, detail="Registrazione audio non trovata")

    file_size = rec_path.stat().st_size
    range_header = request.headers.get("range")

    if range_header:
        try:
            bytes_range = range_header.replace("bytes=", "").split("-")
            start = int(bytes_range[0]) if bytes_range[0] else 0
            end = int(bytes_range[1]) if len(bytes_range) > 1 and bytes_range[1] else file_size - 1
            if start >= file_size:
                return Response(status_code=416, headers={"Content-Range": f"bytes */{file_size}"})
            end = min(end, file_size - 1)
            chunk_size = (end - start) + 1

            def iter_file():
                with open(rec_path, "rb") as f:
                    f.seek(start)
                    remaining = chunk_size
                    while remaining > 0:
                        chunk_to_read = min(remaining, 65536)
                        data = f.read(chunk_to_read)
                        if not data:
                            break
                        remaining -= len(data)
                        yield data

            return StreamingResponse(
                iter_file(),
                status_code=206,
                headers={
                    "Content-Range": f"bytes {start}-{end}/{file_size}",
                    "Accept-Ranges": "bytes",
                    "Content-Length": str(chunk_size),
                    "Content-Type": "audio/wav",
                },
            )
        except Exception:
            pass

    def iter_full_file():
        with open(rec_path, "rb") as f:
            while True:
                data = f.read(65536)
                if not data:
                    break
                yield data

    return StreamingResponse(
        iter_full_file(),
        headers={
            "Accept-Ranges": "bytes",
            "Content-Length": str(file_size),
            "Content-Type": "audio/wav",
        },
    )


@app.delete("/api/calls/{call_id}")
async def api_delete_call(call_id: str):
    call = get_call(call_id)
    if call and call.get("recording_path"):
        p = Path(call["recording_path"])
        if p.exists():
            try:
                p.unlink()
            except Exception:
                pass
    deleted = delete_call(call_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Chiamata non trovata")
    return {"ok": True}


@app.get("/api/backup")
async def api_backup():
    """Crea e scarica un archivio ZIP con database SQLite, registrazioni audio e .env."""
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    tmp_dir = Path(tempfile.mkdtemp(prefix="centralino_backup_"))
    zip_path = tmp_dir / f"centralino-ai-backup-{ts}.zip"
    db_copy_path = tmp_dir / "centralino.db"

    if DB_PATH.exists():
        src_conn = sqlite3.connect(str(DB_PATH))
        dst_conn = sqlite3.connect(str(db_copy_path))
        with dst_conn:
            src_conn.backup(dst_conn)
        dst_conn.close()
        src_conn.close()

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if db_copy_path.exists():
            zf.write(db_copy_path, arcname="data/centralino.db")
        if RECORDINGS_DIR.exists():
            for wav_file in sorted(RECORDINGS_DIR.glob("*.wav")):
                zf.write(wav_file, arcname=f"data/recordings/{wav_file.name}")
        env_file = BASE_DIR / ".env"
        if env_file.exists():
            zf.write(env_file, arcname=".env")

    return FileResponse(
        str(zip_path),
        media_type="application/zip",
        filename=f"centralino-ai-backup-{ts}.zip",
    )


@app.get("/api/voice-preview/{voice_name}")
async def api_voice_preview(voice_name: str):
    """Genera (e mette in cache) una breve anteprima audio WAV per la voce selezionata."""
    import base64
    import json
    import wave
    import websockets
    from .config import DATA_DIR
    from .db import get_setting

    allowed = {
        "Despina", "Zephyr", "Kore", "Leda",
        "Charon", "Puck", "Fenrir", "Orus",
        "Algenib", "Algieba", "Alnilam", "Enceladus", "Iapetus", "Umbriel",
    }
    if voice_name not in allowed:
        raise HTTPException(status_code=400, detail="Voce non valida")

    preview_dir = DATA_DIR / "voice_previews"
    preview_dir.mkdir(parents=True, exist_ok=True)
    wav_path = preview_dir / f"{voice_name}.wav"

    if wav_path.exists() and wav_path.stat().st_size > 1000:
        return FileResponse(str(wav_path), media_type="audio/wav", filename=f"{voice_name}.wav")

    api_key = get_setting("gemini_api_key", "").strip()
    if not api_key:
        raise HTTPException(status_code=400, detail="API Key Gemini non configurata")

    model = get_setting("gemini_live_model", "gemini-4-live")
    if not model.startswith("models/"):
        model = f"models/{model}"

    ws_url = (
        "wss://generativelanguage.googleapis.com/ws/"
        "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
        f"?key={api_key}"
    )

    pcm_chunks = bytearray()
    setup_msg = {
        "setup": {
            "model": model,
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "thinkingConfig": {"thinkingLevel": "MINIMAL"},
                "speechConfig": {
                    "voiceConfig": {
                        "prebuiltVoiceConfig": {"voiceName": voice_name}
                    }
                },
            },
        }
    }
    prompt_msg = {
        "clientContent": {
            "turns": [{
                "role": "user",
                "parts": [{
                    "text": "Pronuncia con tono naturale e caldo questa frase esatta in italiano: \"Ciao, sono Martina. Come posso aiutarti oggi?\""
                }],
            }],
            "turnComplete": True,
        }
    }

    try:
        async with websockets.connect(ws_url, open_timeout=10, max_size=10 * 1024 * 1024) as ws:
            await ws.send(json.dumps(setup_msg))
            while True:
                raw = await asyncio.wait_for(ws.recv(), timeout=15)
                if isinstance(raw, bytes):
                    raw = raw.decode("utf-8", errors="ignore")
                data = json.loads(raw)
                if "setupComplete" in data:
                    await ws.send(json.dumps(prompt_msg))
                    continue
                sc = data.get("serverContent")
                if sc:
                    mt = sc.get("modelTurn")
                    if mt:
                        for part in mt.get("parts", []):
                            inline = part.get("inlineData")
                            if inline and inline.get("data") and inline.get("mimeType", "").startswith("audio/"):
                                pcm_chunks.extend(base64.b64decode(inline["data"]))
                    if sc.get("turnComplete"):
                        break
    except Exception as exc:
        logger.exception("Errore generazione anteprima voce %s: %s", voice_name, exc)
        raise HTTPException(status_code=500, detail=f"Errore anteprima: {exc}")

    if not pcm_chunks:
        raise HTTPException(status_code=500, detail="Nessun audio ricevuto da Gemini")

    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(24000)
        wf.writeframes(bytes(pcm_chunks))

    return FileResponse(str(wav_path), media_type="audio/wav", filename=f"{voice_name}.wav")


@app.websocket("/ws/live")
async def ws_live(websocket: WebSocket):
    await websocket.accept()
    async with _ws_lock:
        _ws_clients.add(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        async with _ws_lock:
            _ws_clients.discard(websocket)
