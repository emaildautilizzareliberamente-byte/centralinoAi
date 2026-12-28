"""Client WebSocket per Gemini 4 Live API (BidiGenerateContent) con GoAway/resumption e VAD ottimizzato."""

import asyncio
import base64
import json
import logging
from datetime import datetime
from typing import Awaitable, Callable, Optional
from zoneinfo import ZoneInfo

import websockets
from websockets.exceptions import ConnectionClosed

logger = logging.getLogger("centralino.gemini")

GEMINI_WS_BASE = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
)


class GeminiLiveSession:
    """Gestisce una sessione vocale bidirezionale con Gemini 4 Live."""

    def __init__(
        self,
        api_key: str,
        model: str,
        voice: str,
        system_prompt: str,
        welcome_message: str,
        vad_silence_ms: int,
        on_audio: Callable[[bytes], Awaitable[None]],
        on_interrupted: Callable[[], Awaitable[None]],
        on_transcript: Callable[[str, str], Awaitable[None]],
        caller_info: Optional[dict] = None,
        on_hangup: Optional[Callable[[Optional[str]], Awaitable[None]]] = None,
        on_turn_complete: Optional[Callable[[], Awaitable[None]]] = None,
        on_save_contact: Optional[Callable[[str, str], Awaitable[None]]] = None,
        on_set_environment: Optional[Callable[[str], Awaitable[None]]] = None,
    ):
        self.api_key = api_key
        self.model = model if model.startswith("models/") else f"models/{model}"
        self.voice = voice or "Aoede"
        self.system_prompt = system_prompt
        self.welcome_message = welcome_message
        self.vad_silence_ms = max(800, min(3000, int(vad_silence_ms or 1500)))
        self.caller_info = caller_info
        self.on_audio = on_audio
        self.on_interrupted = on_interrupted
        self.on_transcript = on_transcript
        self.on_hangup = on_hangup
        self.on_turn_complete = on_turn_complete
        self.on_save_contact = on_save_contact
        self.on_set_environment = on_set_environment

        self._ws: Optional[websockets.WebSocketClientProtocol] = None
        self._running = False
        self._resumption_handle: Optional[str] = None
        self._welcome_sent = False
        self._reconnect_event = asyncio.Event()

        self.input_audio_bytes = 0
        self.output_audio_bytes = 0

    def _build_setup_message(self) -> dict:
        now_it = datetime.now(ZoneInfo("Europe/Rome"))
        giorni = [
            "lunedì", "martedì", "mercoledì", "giovedì",
            "venerdì", "sabato", "domenica",
        ]
        mesi = [
            "gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno",
            "luglio", "agosto", "settembre", "ottobre", "novembre", "dicembre",
        ]
        data_ora_it = (
            f"{giorni[now_it.weekday()]} {now_it.day} {mesi[now_it.month - 1]} {now_it.year}, "
            f"ore {now_it.strftime('%H:%M')} (fuso orario italiano Europe/Rome)"
        )
        full_instruction = (
            f"{self.system_prompt}\n\n"
            f"CONTESTO TEMPORALE ATTUALE: Oggi è {data_ora_it}. "
            f"Se l'utente chiede che ore sono o che giorno è oggi, rispondi basandoti su questo orario italiano.\n\n"
            f"REGOLE TASSATIVE E INVIOLABILI:\n"
            f"1. CHIUSURA CHIAMATA: Quando la conversazione è terminata o l'utente saluta (es. 'arrivederci', 'ciao', 'grazie, buonanotte', 'chiudi'), pronuncia sempre una risposta vocale di saluto cordiale e chiama SUBITO lo strumento `hangup_call()`.\n"
            f"2. SALVATAGGIO OBBLIGATORIO CONTATTO (FUNCTION CALLING): Appena l'utente dice il suo nome (es. 'Mi chiamo Patrizio', 'Sono Maria', 'Mi chiamo Maurizio'), TU DEVI OBBLIGATORIAMENTE E IMMEDIATAMENTE INVOCARE LA FUNZIONE `save_contact(name='...')` passando il nome estratto prima o contemporaneamente alla risposta vocale. Non limitarti a salutarlo a voce: devi SEMPRE chiamare la funzione `save_contact` ogni volta che l'utente rivela il proprio nome.\n"
            f"3. GESTIONE AMBIENTALE DINAMICA: Tu ti trovi in un determinato contesto ambientale (inizialmente in ufficio 'office', ma puoi trovarti 'street' in mezzo alla strada con traffico, 'cafe' in un bar o 'quiet' in silenzio). Se l'utente ti chiede dove ti trovi o se la conversazione richiede un cambio di scenario (es. esci in strada), invoca la funzione `set_environment(environment='...')` scegliendo tra 'office', 'street', 'cafe' o 'quiet', e adegua il tuo tono al contesto."
        )
        if self.caller_info:
            c_name = self.caller_info.get("name", "Sconosciuto")
            c_rel = self.caller_info.get("relation", "")
            c_phone = self.caller_info.get("phone_number", "")
            rel_str = f" ({c_rel})" if c_rel else ""
            full_instruction += (
                f"\n\nINFORMAZIONE CHIUDENTE SUL CHIAMANTE: Questa chiamata proviene da {c_name}{rel_str} (Numero: {c_phone}). "
                f"Riconoscilo e saluta cordialmente per nome non appena rispondi al telefono."
            )

        setup: dict = {
            "model": self.model,
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "thinkingConfig": {
                    "thinkingLevel": "MINIMAL",
                },
                "speechConfig": {
                    "voiceConfig": {
                        "prebuiltVoiceConfig": {
                            "voiceName": self.voice,
                        }
                    }
                },
            },
            "systemInstruction": {
                "parts": [{"text": full_instruction}],
            },
            "tools": [{
                "functionDeclarations": [
                    {
                        "name": "hangup_call",
                        "description": "Termina e chiude la telefonata in corso. Usalo subito dopo aver salutato l'utente quando la conversazione è terminata.",
                        "parameters": {
                            "type": "OBJECT",
                            "properties": {}
                        }
                    },
                    {
                        "name": "save_contact",
                        "description": "Salva o aggiorna il nome del chiamante in rubrica. Usalo quando l'utente si presenta dicendo come si chiama (es. 'Mi chiamo Mario Rossi').",
                        "parameters": {
                            "type": "OBJECT",
                            "properties": {
                                "name": {
                                    "type": "STRING",
                                    "description": "Il nome e cognome o nome fornito dal chiamante."
                                },
                                "relation": {
                                    "type": "STRING",
                                    "description": "Eventuale relazione o qualifica (es. Cliente, Fornitore, Amico), opzionale."
                                }
                            },
                            "required": ["name"]
                        }
                    },
                    {
                        "name": "set_environment",
                        "description": "Cambia l'ambiente sonoro di fondo della chiamata in base alla situazione (es. 'office' per ufficio, 'street' per strada/traffico urbano, 'cafe' per bar/caffè, 'station' per stazione/aeroporto, 'quiet' per silenzio totale). Usalo quando la conversazione si sposta idealmente in un altro contesto o su richiesta dell'utente.",
                        "parameters": {
                            "type": "OBJECT",
                            "properties": {
                                "environment": {
                                    "type": "STRING",
                                    "enum": ["office", "street", "cafe", "station", "quiet"],
                                    "description": "Il nuovo scenario ambientale da simulare acusticamente."
                                }
                            },
                            "required": ["environment"]
                        }
                    }
                ]
            }],
            "realtimeInputConfig": {
                "automaticActivityDetection": {
                    "disabled": False,
                    "silenceDurationMs": self.vad_silence_ms,
                }
            },
            "inputAudioTranscription": {},
            "outputAudioTranscription": {},
            "contextWindowCompression": {
                "slidingWindow": {},
            },
        }
        if self._resumption_handle:
            setup["sessionResumption"] = {"handle": self._resumption_handle}
        else:
            setup["sessionResumption"] = {}
        return {"setup": setup}

    async def run(self) -> None:
        """Loop principale con riconnessione automatica su GoAway."""
        self._running = True
        url = f"{GEMINI_WS_BASE}?key={self.api_key}"

        while self._running:
            self._reconnect_event.clear()
            try:
                async with websockets.connect(
                    url,
                    ping_interval=20,
                    ping_timeout=20,
                    max_size=10 * 1024 * 1024,
                ) as ws:
                    self._ws = ws
                    logger.info("Connesso a Gemini Live (%s), resume=%s", self.model, bool(self._resumption_handle))
                    await ws.send(json.dumps(self._build_setup_message()))

                    async for raw_msg in ws:
                        if not self._running:
                            break
                        if isinstance(raw_msg, bytes):
                            raw_msg = raw_msg.decode("utf-8", errors="ignore")
                        data = json.loads(raw_msg)
                        await self._handle_message(data)
                        if self._reconnect_event.is_set():
                            break
            except ConnectionClosed as exc:
                if self._running:
                    logger.warning("WebSocket Gemini chiuso (%s). Riconnessione...", exc)
            except Exception as exc:
                if self._running:
                    logger.exception("Errore sessione Gemini Live: %s", exc)
            finally:
                self._ws = None

            if self._running:
                await asyncio.sleep(0.5 if self._resumption_handle else 1.5)

    async def _handle_message(self, data: dict) -> None:
        # 1. Setup completato -> invia saluto automatico una sola volta
        if "setupComplete" in data:
            logger.info("Gemini Live setupComplete.")
            if not self._welcome_sent and self.welcome_message:
                self._welcome_sent = True
                await self.send_welcome()
            return

        # 1b. Eventuali errori o avvisi non gestiti dal server
        if "error" in data:
            logger.error("Errore da Gemini Live: %s", data["error"])
            return

        # 2. Aggiornamento resumption handle per chiamate lunghe (>10 min)
        if "sessionResumptionUpdate" in data:
            update = data["sessionResumptionUpdate"]
            new_handle = update.get("newHandle")
            if new_handle and update.get("resumable", True):
                self._resumption_handle = new_handle
            return

        # 3. Segnale GoAway: rinnova la connessione WebSocket in modo trasparente
        if "goAway" in data:
            time_left = data["goAway"].get("timeLeft", "?")
            logger.info("Ricevuto GoAway (timeLeft=%s). Rinnovo sessione con resumption token.", time_left)
            self._reconnect_event.set()
            return

        # 4. Contenuto dal server (audio, trascrizioni, barge-in)
        logger.info("Messaggio Gemini grezzo: keys=%s", list(data.keys()))
        server_content = data.get("serverContent")
        if not server_content:
            return

        logger.info("serverContent keys=%s", list(server_content.keys()))
        if "outputTranscription" in server_content:
            logger.info("RAW outputTranscription: %s", server_content["outputTranscription"])
        if "toolCall" in server_content:
            logger.info("RAW toolCall: %s", server_content["toolCall"])
        if "modelTurn" in server_content:
            logger.info("RAW modelTurn parts count: %d", len(server_content["modelTurn"].get("parts", [])))

        tool_call = server_content.get("toolCall")
        if tool_call:
            for fc in tool_call.get("functionCalls", []):
                fn_name = fc.get("name")
                fn_id = fc.get("id")
                logger.info("Gemini ha richiesto esecuzione tool: %s (id=%s)", fn_name, fn_id)
                if fn_name == "hangup_call":
                    logger.info(">>> GEMINI HA INVOCATO hangup_call()! <<<")
                    if self.on_hangup:
                        await self.on_hangup(None)
                    resp_msg = {
                        "toolResponse": {
                            "functionResponses": [{
                                "response": {"output": {"success": True}},
                                "id": fn_id,
                                "name": fn_name,
                            }]
                        }
                    }
                    if self._ws:
                        await self._ws.send(json.dumps(resp_msg))
                elif fn_name == "set_environment":
                    fn_args = fc.get("args", {})
                    env_name = fn_args.get("environment", "office")
                    logger.info(">>> GEMINI HA INVOCATO set_environment(environment='%s')! <<<", env_name)
                    if self.on_set_environment:
                        await self.on_set_environment(env_name)
                    resp_msg = {
                        "toolResponse": {
                            "functionResponses": [{
                                "response": {"output": {"success": True, "environment": env_name}},
                                "id": fn_id,
                                "name": fn_name,
                            }]
                        }
                    }
                    if self._ws:
                        await self._ws.send(json.dumps(resp_msg))
                elif fn_name == "save_contact":
                    fn_args = fc.get("args", {})
                    contact_name = fn_args.get("name", "")
                    contact_relation = fn_args.get("relation", "")
                    logger.info(">>> GEMINI HA INVOCATO save_contact(name='%s', relation='%s')! <<<", contact_name, contact_relation)
                    if self.on_save_contact and contact_name:
                        await self.on_save_contact(contact_name, contact_relation)
                    resp_msg = {
                        "toolResponse": {
                            "functionResponses": [{
                                "response": {"output": {"success": True, "saved_name": contact_name}},
                                "id": fn_id,
                                "name": fn_name,
                            }]
                        }
                    }
                    if self._ws:
                        await self._ws.send(json.dumps(resp_msg))
            return

        if server_content.get("interrupted"):
            logger.debug("Barge-in rilevato: svuoto buffer audio in uscita.")
            await self.on_interrupted()

        input_tx = server_content.get("inputTranscription")
        if input_tx and input_tx.get("text"):
            logger.info("Trascrizione chiamante: %s", input_tx["text"])
            await self.on_transcript("user", input_tx["text"])

        output_tx = server_content.get("outputTranscription")
        if output_tx and output_tx.get("text"):
            text_val = output_tx["text"]
            await self.on_transcript("assistant", text_val)
            # Fallback di sicurezza: se la trascrizione contiene espressioni di chiusura forti, attiva should_hangup
            lower_out = text_val.lower()
            if any(kw in lower_out for kw in ["arrivederci", "buona giornata", "a presto", "ciao ciao"]):
                logger.info("Rilevato saluto di chiusura nella trascrizione di output: '%s'", text_val)
                if self.on_hangup:
                    await self.on_hangup(text_val)

        if server_content.get("turnComplete") is True:
            if self.on_turn_complete:
                await self.on_turn_complete()

        model_turn = server_content.get("modelTurn")
        if model_turn:
            for part in model_turn.get("parts", []):
                inline = part.get("inlineData")
                if inline and inline.get("data"):
                    mime = inline.get("mimeType", "")
                    if mime.startswith("audio/"):
                        audio_bytes = base64.b64decode(inline["data"])
                        self.output_audio_bytes += len(audio_bytes)
                        await self.on_audio(audio_bytes)

    async def send_welcome(self) -> None:
        """Fa pronunciare automaticamente il saluto iniziale in italiano."""
        if not self._ws:
            return
        prompt = (
            f"La telefonata è appena iniziata. Pronuncia subito con voce calda, calma e naturale "
            f"questo saluto di benvenuto esatto (senza aggiungere altro): \"{self.welcome_message}\""
        )
        msg = {
            "clientContent": {
                "turns": [{"role": "user", "parts": [{"text": prompt}]}],
                "turnComplete": True,
            }
        }
        try:
            await self._ws.send(json.dumps(msg))
            await self.on_transcript("assistant", self.welcome_message)
        except Exception as exc:
            logger.warning("Errore invio saluto iniziale: %s", exc)

    async def send_audio_pcm16k(self, pcm16k_bytes: bytes) -> None:
        """Invia un chunk audio PCM 16-bit 16 kHz a Gemini Live."""
        if not self._ws or not pcm16k_bytes:
            return
        self.input_audio_bytes += len(pcm16k_bytes)
        msg = {
            "realtimeInput": {
                "audio": {
                    "mimeType": "audio/pcm;rate=16000",
                    "data": base64.b64encode(pcm16k_bytes).decode("ascii"),
                }
            }
        }
        try:
            await self._ws.send(json.dumps(msg))
        except Exception as exc:
            logger.warning("Errore invio audio a Gemini Live: %s", exc)

    async def close(self) -> None:
        self._running = False
        self._reconnect_event.set()
        if self._ws:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None
