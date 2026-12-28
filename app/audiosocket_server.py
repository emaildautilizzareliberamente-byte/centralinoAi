"""Server TCP AudioSocket per collegare Asterisk a Gemini 4 Live in tempo reale."""

import asyncio
import logging
import math
import struct
import time
import uuid
from typing import Awaitable, Callable, Dict, Optional

import numpy as np

from .audio_utils import CallRecorder, OfficeAmbianceGenerator, StreamDownsampler24to8, resample_pcm16
from .config import (
    AUDIOSOCKET_HOST,
    AUDIOSOCKET_PORT,
    COST_PER_MIN_INPUT_AUDIO,
    COST_PER_MIN_OUTPUT_AUDIO,
    RECORDINGS_DIR,
)
from .db import (
    add_transcript_entry,
    create_call,
    finish_call,
    get_call_transcript,
    get_contact_by_phone,
    get_settings,
    save_contact,
)
from .gemini_live import GeminiLiveSession
from .summarizer import generate_call_summary

logger = logging.getLogger("centralino.audiosocket")

MSG_TERMINATE = 0x00
MSG_UUID = 0x01
MSG_AUDIO = 0x10
MSG_ERROR = 0xFF

INCOMING_CALLER_MAP: Dict[str, str] = {}
FRAME_INTERVAL_SEC = 0.02
FRAME_BYTES_8K = 320
JITTER_PREBUFFER_BYTES = FRAME_BYTES_8K * 4  # 80 ms jitter buffer per evitare scatti


class ActiveCall:
    """Rappresenta la chiamata telefonica attualmente in corso."""

    def __init__(self, call_id: str, writer: asyncio.StreamWriter):
        self.call_id = call_id
        self.caller_id = "sconosciuto"
        self.started_at = time.time()
        self.writer = writer
        self.out_buffer = bytearray()
        self.out_lock = asyncio.Lock()
        self.buffering = True
        self.downsampler = StreamDownsampler24to8()
        self.closed = False
        self.should_hangup = False
        self.turn_complete = False
        self.has_received_audio_since_hangup = False
        self.hangup_requested_at = 0.0
        self.gemini: Optional[GeminiLiveSession] = None
        self.ambiance: Optional[OfficeAmbianceGenerator] = None
        self.recorder = CallRecorder(RECORDINGS_DIR / f"{call_id}.wav", sample_rate=8000)

    def clear_output_buffer(self) -> None:
        """Svuota istantaneamente l'audio in uscita (barge-in)."""
        self.out_buffer.clear()
        self.buffering = True
        self.downsampler.reset()

    def request_hangup(self) -> None:
        self.closed = True


class AudioSocketManager:
    """Gestisce il server AudioSocket e lo stato live condiviso con FastAPI."""

    def __init__(self, broadcast_event: Callable[[dict], Awaitable[None]]):
        self.broadcast_event = broadcast_event
        self.server: Optional[asyncio.AbstractServer] = None
        self.active_calls: Dict[str, ActiveCall] = {}

    async def start(self) -> None:
        self.server = await asyncio.start_server(
            self._handle_client, AUDIOSOCKET_HOST, AUDIOSOCKET_PORT
        )
        logger.info("AudioSocket server in ascolto su %s:%s", AUDIOSOCKET_HOST, AUDIOSOCKET_PORT)

    async def stop(self) -> None:
        for call in list(self.active_calls.values()):
            call.request_hangup()
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    def get_active_call_info(self) -> Optional[dict]:
        if not self.active_calls:
            return None
        call = next(iter(self.active_calls.values()))
        return {
            "call_id": call.call_id,
            "caller_id": call.caller_id,
            "duration_sec": round(time.time() - call.started_at, 1),
        }

    async def hangup_active_call(self) -> bool:
        if not self.active_calls:
            return False
        for call in list(self.active_calls.values()):
            call.request_hangup()
            try:
                call.writer.write(struct.pack("!BH", MSG_TERMINATE, 0))
                await call.writer.drain()
                call.writer.close()
            except Exception:
                pass
        return True

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        settings = get_settings()
        if settings.get("paused", "false").lower() == "true":
            logger.info("Centralino in pausa: rifiuto nuova chiamata AudioSocket.")
            try:
                writer.write(struct.pack("!BH", MSG_TERMINATE, 0))
                await writer.drain()
                writer.close()
            except Exception:
                pass
            return

        api_key = settings.get("gemini_api_key", "").strip()
        if not api_key:
            logger.error("GEMINI_API_KEY non configurata: impossibile rispondere alla chiamata.")
            try:
                writer.write(struct.pack("!BH", MSG_TERMINATE, 0))
                await writer.drain()
                writer.close()
            except Exception:
                pass
            return

        call_id = str(uuid.uuid4())
        caller_phone = "sconosciuto"
        caller_info = None

        try:
            header = await asyncio.wait_for(reader.readexactly(3), timeout=5.0)
            msg_type, length = struct.unpack("!BH", header)
            payload = await reader.readexactly(length) if length > 0 else b""
            if msg_type == MSG_UUID and len(payload) == 16:
                uuid_str = str(uuid.UUID(bytes=payload))
                call_id = uuid_str
                caller_phone = INCOMING_CALLER_MAP.pop(uuid_str, "sconosciuto")
                logger.info("AudioSocket UUID: %s, Caller ID: %s", uuid_str, caller_phone)

                contact = get_contact_by_phone(caller_phone)
                if contact:
                    caller_info = contact
                    caller_phone = f"{contact['name']} ({contact['relation']})" if contact.get('relation') else contact['name']
        except Exception as exc:
            logger.warning("Errore lettura UUID AudioSocket iniziale: %s", exc)

        call = ActiveCall(call_id, writer)
        call.caller_id = caller_phone
        self.active_calls[call_id] = call
        create_call(call_id, caller_id=call.caller_id, recording_path=str(call.recorder.path))

        await self.broadcast_event({
            "type": "call_started",
            "call_id": call_id,
            "caller_id": call.caller_id,
        })

        async def on_gemini_audio(pcm24k: bytes) -> None:
            pcm8k = call.downsampler.process(pcm24k)
            if not pcm8k:
                return
            if call.should_hangup:
                call.has_received_audio_since_hangup = True
                call.turn_complete = False
            async with call.out_lock:
                call.out_buffer.extend(pcm8k)

        async def on_interrupted() -> None:
            async with call.out_lock:
                call.clear_output_buffer()
            await self.broadcast_event({"type": "barge_in", "call_id": call_id})

        async def on_transcript(speaker: str, text: str) -> None:
            add_transcript_entry(call_id, speaker, text)
            await self.broadcast_event({
                "type": "transcript",
                "call_id": call_id,
                "speaker": speaker,
                "text": text,
            })

        def generate_beep_pcm8k(freq=880, duration_ms=400) -> bytes:
            num_samples = int(8000 * (duration_ms / 1000.0))
            data = bytearray()
            for i in range(num_samples):
                t = i / 8000.0
                sample = int(16383 * math.sin(2 * math.pi * freq * t))
                data.extend(struct.pack("<h", sample))
            return bytes(data)

        async def on_hangup(farewell_message: Optional[str] = None) -> None:
            if call.should_hangup:
                return
            call.should_hangup = True
            call.turn_complete = False
            call.has_received_audio_since_hangup = False
            call.hangup_requested_at = time.time()
            logger.info(">>> RICHIESTA HANGUP IMPOSTATA (Saluto: %s) <<<", farewell_message)
            if farewell_message:
                add_transcript_entry(call_id, "Gemini", farewell_message)
                await self.broadcast_event({
                    "type": "transcript",
                    "call_id": call_id,
                    "speaker": "Gemini",
                    "text": farewell_message,
                })

        async def on_turn_complete() -> None:
            call.turn_complete = True

        async def on_save_contact(name: str, relation: str = "") -> None:
            if call.caller_id and call.caller_id != "sconosciuto":
                save_contact(call.caller_id, name, relation=relation)
                logger.info("Contatto salvato/aggiornato da Gemini: numero=%s, nome=%s, relazione=%s", call.caller_id, name, relation)
                await self.broadcast_event({
                    "type": "transcript",
                    "call_id": call_id,
                    "speaker": "Sistema",
                    "text": f"Contatto salvato in rubrica: {name} ({relation or 'Contatto'}) - {call.caller_id}",
                })
                add_transcript_entry(call_id, "Sistema", f"Contatto salvato in rubrica: {name} ({relation or 'Contatto'}) - {call.caller_id}")

        async def on_set_environment(env_name: str) -> None:
            if call.ambiance:
                call.ambiance.set_environment(env_name)
                logger.info("Ambiente sonoro aggiornato via tool da Gemini: %s", env_name)
                await self.broadcast_event({
                    "type": "transcript",
                    "call_id": call_id,
                    "speaker": "Sistema",
                    "text": f"Ambiente sonoro cambiato in: {env_name}",
                })
                add_transcript_entry(call_id, "Sistema", f"Ambiente sonoro cambiato in: {env_name}")

        gemini = GeminiLiveSession(
            api_key=api_key,
            model=settings.get("gemini_live_model", "gemini-4-live"),
            voice=settings.get("gemini_voice", "Aoede"),
            system_prompt=settings.get("system_prompt", ""),
            welcome_message=settings.get("welcome_message", ""),
            vad_silence_ms=int(settings.get("vad_silence_duration_ms", "1500")),
            on_audio=on_gemini_audio,
            on_interrupted=on_interrupted,
            on_transcript=on_transcript,
            caller_info=caller_info,
            on_hangup=on_hangup,
            on_turn_complete=on_turn_complete,
            on_save_contact=on_save_contact,
            on_set_environment=on_set_environment,
        )
        call.gemini = gemini

        gemini_task = asyncio.create_task(gemini.run())
        playback_task = asyncio.create_task(self._playback_loop(call))

        try:
            while not call.closed:
                header = await reader.readexactly(3)
                msg_type, length = struct.unpack("!BH", header)
                payload = await reader.readexactly(length) if length > 0 else b""

                if msg_type == MSG_TERMINATE:
                    logger.info("Chiamata %s terminata da Asterisk.", call_id)
                    break
                elif msg_type == MSG_UUID:
                    if len(payload) == 16:
                        logger.info("AudioSocket UUID ricevuto: %s", uuid.UUID(bytes=payload))
                elif msg_type == MSG_AUDIO:
                    call.recorder.write_pcm8k(payload)
                    pcm16k = resample_pcm16(payload, 8000, 16000)
                    await gemini.send_audio_pcm16k(pcm16k)
                elif msg_type == MSG_ERROR:
                    logger.warning("Errore AudioSocket ricevuto su %s: %r", call_id, payload)
                    break
        except asyncio.IncompleteReadError:
            logger.info("Connessione AudioSocket chiusa (%s).", call_id)
        except Exception as exc:
            logger.exception("Errore loop AudioSocket (%s): %s", call_id, exc)
        finally:
            call.closed = True
            await gemini.close()
            gemini_task.cancel()
            playback_task.cancel()
            call.recorder.close()
            self.active_calls.pop(call_id, None)
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

            duration_sec = max(0.0, time.time() - call.started_at)
            # 16 kHz mono 16-bit = 32000 byte/s ; 24 kHz mono 16-bit = 48000 byte/s
            input_audio_sec = gemini.input_audio_bytes / 32000.0
            output_audio_sec = gemini.output_audio_bytes / 48000.0
            cost_usd = (
                (input_audio_sec / 60.0) * COST_PER_MIN_INPUT_AUDIO
                + (output_audio_sec / 60.0) * COST_PER_MIN_OUTPUT_AUDIO
            )

            transcript = get_call_transcript(call_id)
            summary = await generate_call_summary(
                api_key=api_key,
                model=settings.get("gemini_summary_model", "gemini-3.5-flash-lite"),
                transcript=transcript,
            )
            finish_call(
                call_id=call_id,
                duration_sec=duration_sec,
                input_audio_sec=input_audio_sec,
                output_audio_sec=output_audio_sec,
                estimated_cost_usd=cost_usd,
                summary=summary,
                recording_path=str(call.recorder.path),
            )
            await self.broadcast_event({
                "type": "call_ended",
                "call_id": call_id,
                "duration_sec": round(duration_sec, 1),
                "estimated_cost_usd": round(cost_usd, 5),
                "summary": summary,
            })

    async def _playback_loop(self, call: ActiveCall) -> None:
        """Invia frame audio 8 kHz regolari da 20 ms verso Asterisk con jitter buffer e clock fisso."""
        silence_frame = b"\x00" * FRAME_BYTES_8K
        settings = get_settings()
        default_env = settings.get("ambiance_environment", "office")
        ambiance = OfficeAmbianceGenerator(sample_rate=8000, duration_sec=10)
        ambiance.set_environment(default_env)
        call.ambiance = ambiance
        num_samples_per_frame = FRAME_BYTES_8K // 2
        next_tick = time.monotonic()
        try:
            while not call.closed:
                chunk = None
                is_ai_speaking = False
                async with call.out_lock:
                    buf_len = len(call.out_buffer)
                    if call.buffering:
                        if buf_len >= JITTER_PREBUFFER_BYTES:
                            call.buffering = False
                    if not call.buffering:
                        if buf_len >= FRAME_BYTES_8K:
                            chunk = bytes(call.out_buffer[:FRAME_BYTES_8K])
                            del call.out_buffer[:FRAME_BYTES_8K]
                            is_ai_speaking = True
                        elif buf_len > 0:
                            chunk = bytes(call.out_buffer).ljust(FRAME_BYTES_8K, b"\x00")
                            call.out_buffer.clear()
                            call.buffering = True
                            is_ai_speaking = True
                        else:
                            call.buffering = True
                    current_buf_len = len(call.out_buffer)

                if chunk is not None:
                    # Miscela un sottofondo ambientale molto forte per test immediato
                    samples = np.frombuffer(chunk, dtype=np.int16).astype(np.float32)
                    amb_noise = ambiance.get_chunk(num_samples_per_frame)
                    mixed = samples + (amb_noise * 0.85)
                    frame = np.clip(mixed, -32768, 32767).astype(np.int16).tobytes()
                else:
                    # Invia rumore di fondo molto forte durante le pause
                    amb_noise = ambiance.get_chunk(num_samples_per_frame)
                    frame = np.clip(amb_noise * 0.7, -32768, 32767).astype(np.int16).tobytes()

                call.writer.write(struct.pack("!BH", MSG_AUDIO, len(frame)) + frame)
                await call.writer.drain()

                # Verifica se siamo pronti per la chiusura pulita (should_hangup == True, turn_complete == True, buffer vuoto, e audio di saluto ricevuto o timeout)
                time_since_hangup = time.time() - call.hangup_requested_at if call.hangup_requested_at > 0 else 0
                audio_ready_or_timeout = call.has_received_audio_since_hangup or time_since_hangup > 5.5
                if call.should_hangup and call.turn_complete and current_buf_len == 0 and chunk is None and audio_ready_or_timeout:
                    logger.info("Condizioni di graceful hangup soddisfatte (audio_received=%s, elapsed=%.1fs). Attesa margine sicurezza e chiusura.", call.has_received_audio_since_hangup, time_since_hangup)
                    await asyncio.sleep(0.8)
                    call.request_hangup()
                    try:
                        call.writer.write(struct.pack("!BH", MSG_TERMINATE, 0))
                        await call.writer.drain()
                        call.writer.close()
                        await call.writer.wait_closed()
                    except Exception:
                        pass
                    break

                next_tick += FRAME_INTERVAL_SEC
                delay = next_tick - time.monotonic()
                if delay > 0:
                    await asyncio.sleep(delay)
                elif delay < -0.1:
                    next_tick = time.monotonic()
        except Exception:
            pass
