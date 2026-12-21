#!/usr/bin/env bash
set -e

PUBLIC_IP="${1:-129.152.24.47}"

echo "Configurazione Asterisk per Centralino AI (IP pubblico: $PUBLIC_IP)..."

cat <<EOF > /etc/asterisk/pjsip.conf
[transport-udp]
type=transport
protocol=udp
bind=0.0.0.0:5060
external_media_address=${PUBLIC_IP}
external_signaling_address=${PUBLIC_IP}
local_net=10.0.0.0/24

#include pjsip_ehiweb.conf
#include pjsip_internal.conf
EOF

if [ ! -f /etc/asterisk/pjsip_ehiweb.conf ]; then
    echo "; In attesa di credenziali Ehiweb/VivaVox" > /etc/asterisk/pjsip_ehiweb.conf
fi

cat <<'EOF' > /etc/asterisk/extensions.conf
[general]
static=yes
writeprotect=no

[from-ehiweb]
exten => _X.,1,NoOp(Chiamata in ingresso da ${CALLERID(all)})
 same => n,Answer()
 same => n,Wait(0.3)
 same => n,Set(AS_UUID=${SHELL(cat /proc/sys/kernel/random/uuid | tr -d '\n\r')})
 same => n,AudioSocket(${AS_UUID},127.0.0.1:9092)
 same => n,Hangup()

exten => s,1,NoOp(Chiamata in ingresso (s) da ${CALLERID(all)})
 same => n,Answer()
 same => n,Wait(0.3)
 same => n,Set(AS_UUID=${SHELL(cat /proc/sys/kernel/random/uuid | tr -d '\n\r')})
 same => n,AudioSocket(${AS_UUID},127.0.0.1:9092)
 same => n,Hangup()

[from-internal]
exten => _X.,1,NoOp(Chiamata interna a ${EXTEN} da ${CALLERID(all)} verso Gemini 4 Live)
 same => n,Answer()
 same => n,Wait(0.3)
 same => n,Set(AS_UUID=${SHELL(cat /proc/sys/kernel/random/uuid | tr -d '\n\r')})
 same => n,AudioSocket(${AS_UUID},127.0.0.1:9092)
 same => n,Hangup()

exten => s,1,NoOp(Chiamata interna (s) verso Gemini 4 Live)
 same => n,Answer()
 same => n,Wait(0.3)
 same => n,Set(AS_UUID=${SHELL(cat /proc/sys/kernel/random/uuid | tr -d '\n\r')})
 same => n,AudioSocket(${AS_UUID},127.0.0.1:9092)
 same => n,Hangup()
EOF

cat <<'EOF' > /etc/asterisk/rtp.conf
[general]
rtpstart=10000
rtpend=20000
EOF

systemctl enable asterisk
systemctl restart asterisk
echo "Asterisk configurato e avviato."
