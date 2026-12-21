"""Gestione configurazione Asterisk PJSIP per trunk Ehiweb/VivaVox."""

import logging
import subprocess
from pathlib import Path
from typing import Dict

logger = logging.getLogger("centralino.sip")

PJSIP_CONF_PATH = Path("/etc/asterisk/pjsip_ehiweb.conf")


def _run_asterisk_cmd(args: list[str]) -> tuple[bool, str]:
    try:
        res = subprocess.run(
            ["asterisk", "-rx", " ".join(args)],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return res.returncode == 0, (res.stdout + res.stderr).strip()
    except FileNotFoundError:
        return False, "Asterisk non installato"
    except Exception as exc:
        return False, str(exc)


def write_pjsip_config(
    server: str,
    username: str,
    password: str,
    port: str = "5060",
    transport: str = "udp",
) -> tuple[bool, str]:
    """Scrive /etc/asterisk/pjsip_ehiweb.conf e ricarica PJSIP senza riavviare il centralino."""
    server = (server or "").strip()
    username = (username or "").strip()
    password = (password or "").strip()
    port = str(port or "5060").strip()
    transport_name = f"transport-{transport.lower()}"

    if not server or not username or not password:
        content = "; Configurazione Ehiweb/VivaVox in attesa di credenziali\n"
    else:
        content = f"""; Generato automaticamente da Centralino AI (Ehiweb / VivaVox)
[ehiweb-auth]
type=auth
auth_type=userpass
username={username}
password={password}

[ehiweb-aor]
type=aor
contact=sip:{server}:{port}
qualify_frequency=60

[ehiweb-reg]
type=registration
transport={transport_name}
outbound_auth=ehiweb-auth
server_uri=sip:{server}:{port}
client_uri=sip:{username}@{server}
contact_user={username}
retry_interval=30
expiration=3600
line=yes
endpoint=ehiweb-trunk

[ehiweb-trunk]
type=endpoint
transport={transport_name}
context=from-ehiweb
disallow=all
allow=alaw,ulaw
outbound_auth=ehiweb-auth
aors=ehiweb-aor
direct_media=no
rtp_symmetric=yes
force_rport=yes
rewrite_contact=yes
from_user={username}
from_domain={server}
language=it

[ehiweb-identify]
type=identify
endpoint=ehiweb-trunk
match={server}
"""

    try:
        PJSIP_CONF_PATH.write_text(content, encoding="utf-8")
    except PermissionError:
        # Prova via sudo tee se il processo non gira come root
        try:
            res = subprocess.run(
                ["sudo", "tee", str(PJSIP_CONF_PATH)],
                input=content,
                text=True,
                capture_output=True,
                timeout=5,
            )
            if res.returncode != 0:
                return False, f"Permessi insufficienti per scrivere {PJSIP_CONF_PATH}: {res.stderr}"
        except Exception as exc:
            return False, str(exc)
    except Exception as exc:
        return False, str(exc)

    ok, out = _run_asterisk_cmd(["pjsip reload"])
    if not ok:
        return False, f"Config scritta ma reload fallito: {out}"
    return True, "Configurazione PJSIP aggiornata e ricaricata"


def get_sip_status() -> Dict[str, str]:
    """Ritorna lo stato della registrazione SIP di Asterisk."""
    ok, out = _run_asterisk_cmd(["pjsip show registrations"])
    if not ok:
        return {"connected": False, "state": "Asterisk non raggiungibile", "raw": out}

    if "Registered" in out:
        return {"connected": True, "state": "Registrato (Ehiweb)", "raw": out}
    if "Unregistered" in out or "Rejected" in out:
        return {"connected": False, "state": "Non registrato", "raw": out}
    if "No objects found" in out:
        return {"connected": False, "state": "In attesa credenziali SIP", "raw": out}
    return {"connected": False, "state": "Sconosciuto", "raw": out}
