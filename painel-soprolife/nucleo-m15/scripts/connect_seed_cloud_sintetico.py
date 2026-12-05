"""CONNECT-03-A — semeia conversas FICTÍCIAS no formato OFICIAL da Cloud API (demonstração).

Mesmo caminho do webhook: `engine.receive` na conta Cloud simulada, com
`X-Hub-Signature-256` do segredo DERIVADO da simulação. Nada sai da máquina:
o "Meta" é o `SimulatedGraph`. Só fora de prod; telefones 55 21 0000-xxxx e
BSUID `SIM.<dígitos>`.

    (mesmas variáveis do connect_seed_sintetico.py) python scripts/connect_seed_cloud_sintetico.py
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from app.config import get_settings  # noqa: E402
from app.connect import CLOUD_NUMBERS, build_simulation  # noqa: E402
from app.connect.cloud_api import inbound_payload  # noqa: E402
from app.connect.crypto import keyring_from_settings  # noqa: E402
from app.connect.directory import CoreDirectory  # noqa: E402
from app.connect.store import SqlStore  # noqa: E402
from app.db import get_sessionmaker  # noqa: E402


def main() -> int:
    s = get_settings()
    if s.env == "prod":
        print("Recusado: M15_ENV=prod.", file=sys.stderr)
        return 2
    sim = s.connect_sim_secret.get_secret_value().encode()
    key = s.connect_identity_key.get_secret_value().encode()
    session = get_sessionmaker()()
    engine = build_simulation(sim, key).with_store(SqlStore(session, keyring_from_settings(s, other_secrets=(sim, key))))
    if s.connect_soprana_kb_source == "published":       # CONNECT-05-B: rascunhos da base publicada
        from app.connect.learning import PublishedKnowledge
        from app.routers.connect import _composer      # CONNECT-05-D — redação assistida, se configurada
        engine = engine.with_knowledge(PublishedKnowledge(session, composer=_composer(session, s)))
    cloud = engine.adapters["whatsapp_cloud"]
    now = datetime.now(timezone.utc)
    num = CLOUD_NUMBERS[0]
    scripted = [
        ("552100009301", "SIM.000000009301", "Olá! Vi o anúncio e quero agendar uma espirometria.", timedelta(minutes=8)),
        ("552100009302", "SIM.000000009302", "Oi, ainda tem horário esta semana?", timedelta(hours=26)),   # janela vencida
    ]
    total = 0
    for n, (phone, bsuid, text, ago) in enumerate(scripted):
        payload = inbound_payload(num, f"wamid.SEEDCLOUD{n:06d}AAAAAAA=", int((now - ago).timestamp()),
                                  phone=phone, bsuid=bsuid, text=text)
        body = json.dumps(payload, ensure_ascii=False).encode()
        result = engine.receive("whatsapp", num.phone_number_id, body, {"X-Hub-Signature-256": cloud.sign(body)},
                                CoreDirectory(session))
        total += result["processed"]
    print(json.dumps({"conversas_cloud_processadas": total}))
    session.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
