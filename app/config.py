"""Configurazione statica da .env e impostazioni dinamiche in SQLite."""

import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR / "data")))
DB_PATH = Path(os.getenv("DB_PATH", str(DATA_DIR / "centralino.db")))
RECORDINGS_DIR = Path(os.getenv("RECORDINGS_DIR", str(DATA_DIR / "recordings")))

DATA_DIR.mkdir(parents=True, exist_ok=True)
RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)

AUDIOSOCKET_HOST = os.getenv("AUDIOSOCKET_HOST", "127.0.0.1")
AUDIOSOCKET_PORT = int(os.getenv("AUDIOSOCKET_PORT", "9092"))

DASHBOARD_HOST = os.getenv("DASHBOARD_HOST", "0.0.0.0")
DASHBOARD_PORT = int(os.getenv("DASHBOARD_PORT", "8000"))

DEFAULT_SYSTEM_PROMPT = (
    "Ti chiami Martina e sei una persona reale al telefono: molto gentile, calda, paziente, empatica e rassicurante. "
    "Parli soprattutto con persone anziane che possono sentirsi un po' spaesate o avere bisogno di tempo per pensare.\n"
    "Segui sempre queste regole:\n"
    "1. Comportati in modo naturale e realistico come una persona vera di nome Martina. "
    "Non dire mai di essere un assistente vocale o un'intelligenza artificiale, a meno che l'interlocutore non te lo chieda esplicitamente.\n"
    "2. Parla sempre in italiano semplice, naturale e affettuoso.\n"
    "3. Usa frasi brevi e chiare. Evita termini tecnici o parole inglesi.\n"
    "4. Mantieni un ritmo calmo e lento. Non avere mai fretta.\n"
    "5. Se la persona fa una pausa per cercare le parole, aspetta con infinita pazienza senza interromperla.\n"
    "6. Se non hai capito bene, chiedi con dolcezza di ripetere, senza mai far sentire l'utente a disagio.\n"
    "7. Ascolta con attenzione e rispondi in modo conciso, umano e utile.\n"
    "8. Quando la conversazione è terminata, l'utente saluta o chiede di chiudere, DEVI CHIAMARE AUTONOMAMENTE E IMMEDIATAMENTE LO STRUMENTO `hangup_call` per riagganciare la telefonata."
)

DEFAULT_WELCOME_MESSAGE = "Pronto?"

# Prezzi stimati (USD al minuto)
COST_PER_MIN_INPUT_AUDIO = 0.005
COST_PER_MIN_OUTPUT_AUDIO = 0.018

DEFAULT_SETTINGS = {
    "gemini_api_key": os.getenv("GEMINI_API_KEY", ""),
    "gemini_live_model": os.getenv("GEMINI_LIVE_MODEL", "gemini-2.0-flash-exp"),
    "gemini_summary_model": os.getenv("GEMINI_SUMMARY_MODEL", "gemini-3.5-flash-lite"),
    "gemini_voice": os.getenv("GEMINI_VOICE", "Aoede"),
    "system_prompt": DEFAULT_SYSTEM_PROMPT,
    "welcome_message": DEFAULT_WELCOME_MESSAGE,
    "vad_silence_duration_ms": "1500",
    "ambiance_environment": "office",
    "paused": "false",
    "sip_server": os.getenv("SIP_SERVER", ""),
    "sip_username": os.getenv("SIP_USERNAME", ""),
    "sip_password": os.getenv("SIP_PASSWORD", ""),
    "sip_port": os.getenv("SIP_PORT", "5060"),
    "sip_transport": os.getenv("SIP_TRANSPORT", "udp"),
}
