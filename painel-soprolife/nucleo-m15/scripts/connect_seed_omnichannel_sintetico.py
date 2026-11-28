"""CONNECT-INTEGRATION-02 — conversas SINTÉTICAS de Instagram Direct e chat próprio, pelo caminho HTTP real.

Usa a própria aplicação (TestClient com a origem HTTPS fictícia da marca) sobre o
banco do laboratório: assinatura X-Hub-Signature-256 do Direct, aceite, cookie e
CSRF do chat, deduplicação, triagem da Soprana e — com a flag ligada — rascunho
assistido. Nada sai da máquina; nenhum DNS, proxy ou conta real.

    M15_* do laboratório configurados → python scripts/connect_seed_omnichannel_sintetico.py
"""
from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.main import create_app  # noqa: E402

LAB = "/api/v1/connect/lab/"
DIRECT = [("900000000000001", "Quanto custa a espirometria em casa?"),
          ("900000000000001", "Vocês aceitam pix?"),
          ("900000000000002", "Como preparar o cabelo para o EEG?")]
CHAT = [("https://soprolife.example", "Qual o horário de atendimento?"),
        ("https://eeglife.example", "Quero falar com um atendente")]


def main() -> int:
    s = get_settings()
    if s.env == "prod" or not (s.connect_enabled and s.connect_omnichannel_lab):
        print("Laboratório omnicanal desligado: nada a semear.")
        return 2
    secret = s.connect_sim_secret.get_secret_value().encode()
    app = create_app()
    out = {"direct": 0, "chat": 0}
    with TestClient(app, base_url="https://soprolife.example") as client:
        for account, text in DIRECT:
            payload = {"object": "instagram", "entry": [{"id": account, "messaging": [{
                "recipient": {"id": account}, "sender": {"id": "SIMIG" + uuid.uuid4().hex[:12]},
                "timestamp": int((time.time() - 120) * 1000),
                "message": {"mid": "simmid." + uuid.uuid4().hex, "text": text}}]}]}
            body = json.dumps(payload).encode()
            sig = "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()
            r = client.post(LAB + "instagram", content=body, headers={"X-Hub-Signature-256": sig})
            out["direct"] += r.json().get("processed", 0) if r.status_code == 200 else 0
    for origin, text in CHAT:
        with TestClient(app, base_url=origin) as client:
            opened = client.post(LAB + "open", headers={"Origin": origin}, json={"consent": True})
            if opened.status_code != 200:
                continue
            visitor = {"Origin": origin, "Cookie": opened.headers["set-cookie"].split(";")[0],
                       "X-Chat-CSRF": opened.json()["csrf"]}
            r = client.post(LAB + "message", headers=visitor, json={"id": uuid.uuid4().hex, "text": text})
            out["chat"] += r.json().get("processed", 0) if r.status_code == 200 else 0
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
