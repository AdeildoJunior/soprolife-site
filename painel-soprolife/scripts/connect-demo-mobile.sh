#!/usr/bin/env bash
# CONNECT-DEMO-MOBILE — demonstração do Connect pelo Tailscale PRIVADO deste Fedora (HTTPS, login,
# só dados sintéticos). Processos persistentes em units de USUÁRIO do systemd, independentes do
# terminal/sessão que os iniciou. Nada público: escuta só no IP do tailnet, NUNCA Funnel.
#
#   bash painel-soprolife/scripts/connect-demo-mobile.sh start    # sobe demo + borda HTTPS (sem sudo)
#   bash painel-soprolife/scripts/connect-demo-mobile.sh status
#   bash painel-soprolife/scripts/connect-demo-mobile.sh stop     # para tudo e destrói senha e chave TLS
#
# Desenho (sem root, sem tocar o tailscaled do sistema nem o Serve já existente em :8443):
# - demo (soprolife-connect-demo-mobile): API, comercial, painel e PostgreSQL efêmero, todos em 127.0.0.1;
# - borda (soprolife-connect-demo-edge): socat TLS em <IP do tailnet>:10443 -> 127.0.0.1:18766.
#   Aceita só pares do tailnet (100.64.0.0/10); a LAN não completa o handshake (a rota de volta é o tailnet).
#   Certificado autoassinado novo por execução (o celular mostra aviso; conferir a impressão digital);
#   o tráfego segue também cifrado pelo WireGuard do Tailscale.
# - Senha aleatória nova a cada start, em ~/.local/state/soprolife-connect-demo (0700); destruída ao parar.
#   Desligamento automático após CONNECT_DEMO_HOURS (padrão 12 h); a borda cai junto (BindsTo).
set -euo pipefail
SELF="$(readlink -f "$0")"
cd "$(dirname "$SELF")/../.."
ROOT=$PWD
UNIT=soprolife-connect-demo-mobile
EDGE=soprolife-connect-demo-edge
STATE=${CONNECT_DEMO_STATE:-$HOME/.local/state/soprolife-connect-demo}
PY=${M15_TEST_PYTHON:-/home/fedorasurf/soprolife-site/painel-soprolife/nucleo-m15/.venv/bin/python}
HOURS=${CONNECT_DEMO_HOURS:-12}
HTTPS_PORT=10443
LAB=soprolife-connect-demo-lab
LAB_EDGE=soprolife-connect-demo-lab-edge
LAB_PORT=${CONNECT_DEMO_LAB_PORT:-18935}   # 18925 é a porta padrão do laboratório avulso
LAB_HTTPS_PORT=10444
PANEL=http://127.0.0.1:18766
UNITS=$HOME/.config/systemd/user

ts_ip() { tailscale ip -4 2>/dev/null | head -1; }
host() { tailscale status --json 2>/dev/null | "$PY" -c "import json,sys; print(json.load(sys.stdin)['Self']['DNSName'].rstrip('.'))"; }
fingerprint() { openssl x509 -in "$STATE/tls/cert.pem" -noout -fingerprint -sha256 2>/dev/null | cut -d= -f2; }

case "${1:-}" in
start)
  command -v tailscale >/dev/null && command -v socat >/dev/null && command -v openssl >/dev/null \
    || { echo "precisa de tailscale, socat e openssl"; exit 2; }
  if tailscale funnel status 2>/dev/null | grep -q "Funnel on"; then echo "Funnel ativo neste nó: recuso subir a demo."; exit 2; fi
  IP=$(ts_ip); HOST=$(host)
  [ -n "$IP" ] && [ -n "$HOST" ] || { echo "Tailscale sem IP/nome: conectado?"; exit 2; }
  if systemctl --user is-active --quiet "$UNIT"; then echo "demo já está no ar"; exec "$0" status; fi
  for p in 18016 18017 18766 55450 $HTTPS_PORT $LAB_PORT $LAB_HTTPS_PORT; do
    ss -ltn "( sport = :$p )" | grep -q LISTEN && { echo "porta $p ocupada"; exit 2; }
  done
  umask 077; mkdir -p "$STATE/tls" "$UNITS"; chmod 700 "$STATE" "$STATE/tls"
  shred -u "$STATE/senha-demo.txt" "$STATE/tls/key.pem" 2>/dev/null || true
  rm -f "$STATE/connect-demo.env" "$STATE/tls/cert.pem"          # chaves novas a cada execução
  shred -u "$STATE/lab.env" "$STATE/lab-entrada.txt" 2>/dev/null || true
  LAB_KEY=$(openssl rand -hex 24)
  printf 'SOPRANA_LAB_ENTRY_KEY=%s\n' "$LAB_KEY" > "$STATE/lab.env"
  printf 'https://%s:%s/?k=%s\n' "$HOST" "$LAB_HTTPS_PORT" "$LAB_KEY" > "$STATE/lab-entrada.txt"
  unset LAB_KEY
  openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 2 \
    -subj "/CN=$HOST" -addext "subjectAltName=DNS:$HOST,IP:$IP" \
    -keyout "$STATE/tls/key.pem" -out "$STATE/tls/cert.pem" >/dev/null 2>&1
  cat > "$UNITS/$UNIT.service" <<EOF
# Gerado por connect-demo-mobile.sh (CONNECT-DEMO-MOBILE). Demo SINTÉTICA, só loopback.
[Unit]
Description=SoproLife Connect — demonstração (sintética, tailnet privado)

[Service]
Type=simple
WorkingDirectory=$ROOT
Environment=M15_TEST_PYTHON=$PY
Environment=CONNECT_DEMO_HTTPS=1
Environment=CONNECT_DEMO_WEBCHAT_ORIGIN=https://$HOST:$HTTPS_PORT
ExecStart=/usr/bin/bash $ROOT/painel-soprolife/scripts/connect-unified-demo.sh $STATE
RuntimeMaxSec=${HOURS}h
KillSignal=SIGTERM
TimeoutStopSec=60
ExecStopPost=-/usr/bin/shred -u $STATE/senha-demo.txt $STATE/connect-demo.env $STATE/tls/key.pem
EOF
  cat > "$UNITS/$EDGE.service" <<EOF
# Gerado por connect-demo-mobile.sh (CONNECT-DEMO-MOBILE). Borda HTTPS só no IP do tailnet.
[Unit]
Description=SoproLife Connect — borda HTTPS da demonstração (tailnet only)
BindsTo=$UNIT.service
After=$UNIT.service

[Service]
Type=simple
ExecStart=/usr/bin/socat OPENSSL-LISTEN:$HTTPS_PORT,bind=$IP,reuseaddr,fork,range=100.64.0.0/10,cert=$STATE/tls/cert.pem,key=$STATE/tls/key.pem,verify=0,openssl-min-proto-version=TLS1.2 TCP:127.0.0.1:18766
Restart=on-failure
RestartSec=5
EOF
  cat > "$UNITS/$LAB.service" <<EOF
# Gerado por connect-demo-mobile.sh (CONNECT-SOPRANA-KNOWLEDGE). Laboratório conversacional SINTÉTICO.
[Unit]
Description=SoproLife Connect — laboratório conversacional da Soprana (banco descartável)
BindsTo=$UNIT.service
After=$UNIT.service

[Service]
Type=simple
WorkingDirectory=$ROOT/painel-soprolife/nucleo-m15
EnvironmentFile=$STATE/lab.env
ExecStart=$PY -m app.connect.soprana_homologation --port $LAB_PORT --public-origin https://$HOST:$LAB_HTTPS_PORT
RuntimeMaxSec=${HOURS}h
TimeoutStopSec=40
ExecStopPost=-/usr/bin/shred -u $STATE/lab.env $STATE/lab-entrada.txt
EOF
  cat > "$UNITS/$LAB_EDGE.service" <<EOF
# Gerado por connect-demo-mobile.sh. Borda HTTPS do laboratório, só no IP do tailnet.
[Unit]
Description=SoproLife Connect — borda HTTPS do laboratório (tailnet only)
BindsTo=$LAB.service
After=$LAB.service

[Service]
Type=simple
ExecStart=/usr/bin/socat OPENSSL-LISTEN:$LAB_HTTPS_PORT,bind=$IP,reuseaddr,fork,range=100.64.0.0/10,cert=$STATE/tls/cert.pem,key=$STATE/tls/key.pem,verify=0,openssl-min-proto-version=TLS1.2 TCP:127.0.0.1:$LAB_PORT
Restart=on-failure
RestartSec=5
EOF
  systemctl --user daemon-reload
  systemctl --user start "$UNIT"
  echo "subindo (sementes sintéticas; ~1-2 min)…"
  for _ in $(seq 1 240); do
    curl -fsS "$PANEL/painel-soprolife/api/m15/health" >/dev/null 2>&1 && break
    systemctl --user is-active --quiet "$UNIT" || { journalctl --user -u "$UNIT" -n 30 --no-pager; exit 1; }
    sleep 1
  done
  curl -fsS "$PANEL/painel-soprolife/api/m15/health" >/dev/null || { echo "demo não respondeu"; exit 1; }
  systemctl --user start "$EDGE" "$LAB"
  for _ in $(seq 1 90); do
    curl -fsS -o /dev/null "http://127.0.0.1:$LAB_PORT/lab.css" 2>/dev/null && break; sleep 1
  done
  systemctl --user start "$LAB_EDGE"
  echo "demo no ar; desligamento automático em ${HOURS} h."
  "$SELF" status
  ;;
status)
  echo "demo: $(systemctl --user is-active "$UNIT" 2>/dev/null || true) · borda: $(systemctl --user is-active "$EDGE" 2>/dev/null || true)"
  curl -fsS -o /dev/null -w "painel loopback: HTTP %{http_code}\n" "$PANEL/painel-soprolife/" 2>/dev/null || echo "painel loopback: fora"
  tailscale funnel status 2>/dev/null | grep -q "Funnel on" && echo "ALERTA: Funnel ligado neste nó" || echo "Funnel: desligado"
  if systemctl --user is-active --quiet "$EDGE"; then
    echo "URL (só tailnet): https://$(host):$HTTPS_PORT/painel-soprolife/"
    echo "certificado SHA-256: $(fingerprint)"
  fi
  echo "laboratório: $(systemctl --user is-active "$LAB" 2>/dev/null || true) · borda: $(systemctl --user is-active "$LAB_EDGE" 2>/dev/null || true)"
  if systemctl --user is-active --quiet "$LAB_EDGE"; then
    echo "laboratório (só tailnet): cat $STATE/lab-entrada.txt"
  fi
  [ -f "$STATE/senha-demo.txt" ] && echo "senha: cat $STATE/senha-demo.txt" || true
  ;;
stop)
  systemctl --user stop "$LAB_EDGE" "$LAB" "$EDGE" "$UNIT" 2>/dev/null || true
  shred -u "$STATE/senha-demo.txt" "$STATE/connect-demo.env" "$STATE/tls/key.pem" "$STATE/lab.env" \
    "$STATE/lab-entrada.txt" 2>/dev/null || true
  rm -f "$STATE/tls/cert.pem"
  echo "demo parada; borda HTTPS fechada; banco efêmero removido; senha e chave TLS destruídas."
  ;;
*) echo "uso: $0 start|status|stop"; exit 2 ;;
esac
