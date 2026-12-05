"""CONNECT-INTEGRATION-02 — fluxo comercial SINTÉTICO de ponta a ponta (demo local).

Cria UMA pessoa sintética (`legacy_source='seed_demo'`) e, pelo caminho HTTP real
das duas aplicações (caixa do Connect e aplicação comercial 07-A), um operador:
assume uma conversa do Instagram Direct da SoproLife, confirma a pessoa, abre a
oportunidade (lead canônico) e agenda a espirometria (exame canônico + lembrete
de follow-up). Nenhuma mensagem real; banco descartável do laboratório.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.connect.commercial_lab.api import create_app as commercial_app  # noqa: E402
from app.connect.crypto import keyring_from_settings  # noqa: E402
from app.db import build_engine, get_sessionmaker  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models import (Consent, ConnectConversation, EegEnrollment, Person, PersonContact,  # noqa: E402
                        User)
from app.security import issue_token  # noqa: E402

PHONE = "552100009990"


def main() -> int:
    s = get_settings()
    url = os.environ.get("M15_COMMERCIAL_LAB_DATABASE_URL")
    if s.env == "prod" or not (s.connect_enabled and s.connect_omnichannel_lab and url):
        print("Laboratório comercial desligado: nada a semear.")
        return 2
    db = get_sessionmaker()()
    person = db.scalar(select(Person).where(Person.legacy_source == "seed_demo"))
    if person is None:
        person = Person(public_code="CDEMO" + uuid.uuid4().hex[:5].upper(), nome_completo="Pessoa Sintética Demo",
                        nome_normalizado="pessoa sintetica demo", legacy_source="seed_demo")
        db.add(person)
        db.flush()
        db.add_all([PersonContact(person_id=person.id, tipo="whatsapp", valor=PHONE, valor_normalizado=PHONE,
                                  principal=True, nao_discavel=True),
                    EegEnrollment(person_id=person.id, consentimento_whatsapp="concedido"),
                    Consent(person_id=person.id, canal="whatsapp", status="concedido")])
        db.commit()
    oper = db.scalar(select(User).where(User.email == "operacional@connect.local"))
    conv = db.scalar(select(ConnectConversation).where(ConnectConversation.tenant == "soprolife",
                                                       ConnectConversation.channel == "instagram",
                                                       ConnectConversation.account_id == "900000000000001")
                     .order_by(ConnectConversation.created_at))
    if oper is None or conv is None:
        print("Faltam operador ou conversa do Direct (rode os outros seeds antes).")
        return 2
    auth = {"Authorization": "Bearer " + issue_token(oper.id, oper.password_hash)}
    person_id, cid = person.id, conv.id
    db.close()
    with TestClient(create_app()) as inbox:
        r = inbox.post(f"/api/v1/connect/conversations/{cid}/assign", headers=auth, params={"tenant": "soprolife"})
        assert r.status_code == 200, r.text
    identity = s.connect_identity_key.get_secret_value().encode()
    signature = s.connect_sim_secret.get_secret_value().encode()
    database = build_engine(url)
    app = commercial_app(database, identity_key=identity, signature_key=signature,
                         cipher=keyring_from_settings(s, other_secrets=(identity, signature)))
    path = f"/api/v1/connect/commercial/soprolife/conversations/{cid}/commands"
    out = {}
    with TestClient(app) as api:
        for action, data in (("confirm", {"person_id": person_id}), ("open_lead", {"unit": "barra"}),
                             ("schedule", {"when": (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()})):
            r = api.post(path, headers=auth, json={"key": str(uuid.uuid4()), "action": action, **data})
            assert r.status_code == 200, (action, r.text)
            out[action] = "ok"
    database.dispose()
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
