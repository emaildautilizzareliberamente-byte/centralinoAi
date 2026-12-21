"""Generazione automatica del riassunto di fine chiamata tramite Gemini API."""

import logging
import httpx

logger = logging.getLogger("centralino.summarizer")


async def generate_call_summary(api_key: str, model: str, transcript: str) -> str:
    """Chiama Gemini in modalità testuale per riassumere la conversazione in italiano."""
    if not api_key or not transcript.strip():
        return ""

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    prompt = (
        "Riassumi in modo chiaro, breve e ordinato in italiano (massimo 4-5 righe) "
        "questa telefonata tra un utente (spesso una persona anziana) e l'assistente vocale. "
        "Indica lo stato d'animo o il bisogno principale dell'utente e eventuali richieste o promemoria emersi.\n\n"
        f"Trascrizione:\n{transcript}"
    )

    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.3, "maxOutputTokens": 300},
    }

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(url, params={"key": api_key}, json=payload)
            if resp.status_code != 200:
                logger.warning("Errore riassunto Gemini (%s): %s", resp.status_code, resp.text[:300])
                return ""
            data = resp.json()
            candidates = data.get("candidates", [])
            if candidates:
                parts = candidates[0].get("content", {}).get("parts", [])
                return "".join(p.get("text", "") for p in parts).strip()
    except Exception as exc:
        logger.exception("Eccezione nella generazione del riassunto: %s", exc)
    return ""
