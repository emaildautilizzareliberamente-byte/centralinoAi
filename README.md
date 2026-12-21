# Centralino AI — Gemini 4 Live (Italia / Ehiweb VivaVox 081)

Centralino telefonico AI in lingua italiana eseguito su Oracle Cloud (`129.152.24.47`) con **Asterisk (PJSIP + AudioSocket)**, **Gemini 4 Live API** (`BidiGenerateContent`) e **Dashboard Web FastAPI** protetta via **Tailscale**.

## Struttura del progetto

```text
centralino-ai/
├── app/
│   ├── config.py              # Configurazione .env e default per utenti anziani
│   ├── db.py                  # SQLite (chiamate, trascrizioni, impostazioni hot-reload)
│   ├── audio_utils.py         # Resampling PCM 16-bit (8kHz <-> 16kHz / 24kHz) + WAV recorder
│   ├── gemini_live.py         # WebSocket Gemini 4 Live (MINIMAL thinking, GoAway/resumption, VAD)
│   ├── audiosocket_server.py  # Bridge TCP AudioSocket <-> Gemini con barge-in
│   ├── sip_manager.py         # Configurazione dinamica PJSIP per Ehiweb/VivaVox
│   ├── summarizer.py          # Riassunto automatico a fine chiamata
│   └── main.py                # FastAPI REST + WebSocket live
├── static/
│   └── index.html             # Dashboard scura con player audio e impostazioni
├── scripts/
│   ├── setup_asterisk.sh      # Configurazione base Asterisk
│   └── configure_ehiweb.sh    # Inserimento rapido credenziali SIP Ehiweb
├── centralino-ai.service      # Servizio systemd
├── requirements.txt
└── .env.example
```

## 1. Collegare Tailscale (per accedere alla dashboard)

Sul server Oracle Cloud esegui:
```bash
sudo tailscale up
```
Apri il link stampato nel terminale e autentica l'istanza. Poi accedi alla dashboard all'indirizzo:
`http://<IP-TAILSCALE-DEL-SERVER>:8000`

## 2. Porte da aprire nella Security List VCN di Oracle Cloud

Nella console Oracle Cloud → Networking → Virtual Cloud Networks → Security List della subnet:
- **UDP `5060`**: SIP (traffico VoIP Ehiweb/VivaVox)
- **UDP `10000-20000`**: RTP (audio delle telefonate)
- **TCP `22`**: SSH (già aperta)
- **Non** aprire la porta `8000` su `0.0.0.0/0`: la dashboard è protetta tramite Tailscale.

## 3. Inserire le credenziali SIP Ehiweb/VivaVox (numero 081)

Appena Ehiweb attiva il numero 081, hai due modi:
1. **Dalla Dashboard Web** → scheda **Impostazioni** → compila Server/Registrar, Username e Password → **Salva impostazioni**.
2. **Da terminale SSH**:
   ```bash
   sudo /opt/centralino-ai/scripts/configure_ehiweb.sh
   ```

## 4. Comandi utili systemd

```bash
sudo systemctl status centralino-ai
sudo journalctl -u centralino-ai -f
sudo asterisk -rx "pjsip show registrations"
```
