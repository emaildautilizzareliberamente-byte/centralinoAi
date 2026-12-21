#!/usr/bin/env bash
set -e

echo "=== Configurazione rapida Ehiweb / VivaVox (numero 081) ==="
read -rp "Server / Registrar SIP (es. voip.vivavox.it): " SIP_SERVER
read -rp "Username / Numero (es. 081XXXXXXX): " SIP_USER
read -rsp "Password SIP: " SIP_PASS
echo ""
read -rp "Porta SIP [5060]: " SIP_PORT
SIP_PORT="${SIP_PORT:-5060}"

cat <<EOF | sudo tee /etc/asterisk/pjsip_ehiweb.conf > /dev/null
; Configurato tramite scripts/configure_ehiweb.sh
[ehiweb-auth]
type=auth
auth_type=userpass
username=${SIP_USER}
password=${SIP_PASS}

[ehiweb-aor]
type=aor
contact=sip:${SIP_SERVER}:${SIP_PORT}
qualify_frequency=60

[ehiweb-reg]
type=registration
transport=transport-udp
outbound_auth=ehiweb-auth
server_uri=sip:${SIP_SERVER}:${SIP_PORT}
client_uri=sip:${SIP_USER}@${SIP_SERVER}
contact_user=${SIP_USER}
retry_interval=30
expiration=3600
line=yes
endpoint=ehiweb-trunk

[ehiweb-trunk]
type=endpoint
transport=transport-udp
context=from-ehiweb
disallow=all
allow=alaw,ulaw
outbound_auth=ehiweb-auth
aors=ehiweb-aor
direct_media=no
rtp_symmetric=yes
force_rport=yes
rewrite_contact=yes
from_user=${SIP_USER}
from_domain=${SIP_SERVER}
language=it

[ehiweb-identify]
type=identify
endpoint=ehiweb-trunk
match=${SIP_SERVER}
EOF

sudo asterisk -rx "pjsip reload"
sleep 2
echo "Stato registrazioni PJSIP:"
sudo asterisk -rx "pjsip show registrations"
