"""Integração local via HTTP em memória e PostgreSQL descartável exclusivo."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hmac
import json
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.connect.engine import ConnectEngine
from app.connect.worker import make_engine, run_once
from app.db import get_db
from app.main import create_app
from app.security import issue_token
from tests.conftest import SYNTH_PHONE, _make_user
from tests.test_connect import enabled  # noqa: F401
from tests.test_connect_persistence import pg_engine  # noqa: F401

ORIGIN = "https://soprolife.example"
LAB = "/api/v1/connect/lab/"
SECRET = "sintetico-connect08-assinatura-de-teste"


def test_two_apps_share_sessions_inbox_quota_and_outbox(enabled, pg_engine, monkeypatch):
    monkeypatch.setenv("M15_CONNECT_OMNICHANNEL_LAB", "true")
    monkeypatch.setenv("M15_CONNECT_SIM_SECRET", SECRET)
    get_settings.cache_clear()
    schema = Path(__file__).resolve().parents[1] / "app/connect/omnichannel_lab/schema.sql"
    with pg_engine.begin() as conn:
        conn.exec_driver_sql(schema.read_text())
    with Session(pg_engine) as db:
        user = _make_user(db, "oper08@teste.local", "operacional")
        auth = {"Authorization": "Bearer " + issue_token(user.id, user.password_hash)}

    def application():
        app = create_app()
        def session():
            with Session(pg_engine) as db:
                yield db
        app.dependency_overrides[get_db] = session
        return TestClient(app, base_url=ORIGIN)

    site = {"Origin": ORIGIN}
    with application() as first:
        assert first.get(LAB+"widget").status_code == 200
        assert first.post(LAB+"open", headers=site, json={"consent": False}).status_code == 403
        opened = first.post(LAB+"open", headers=site, json={"consent": True})
        assert opened.status_code == 200, opened.text
        cookie = opened.headers["set-cookie"]
        assert all(flag in cookie.lower() for flag in ("secure", "httponly", "samesite=strict"))
        visitor = {**site, "Cookie": cookie.split(";")[0], "X-Chat-CSRF": opened.json()["csrf"]}

    with application() as a, application() as b:
        def post(client, action, data, headers=visitor):
            return client.post(LAB+action, headers=headers, json=data)

        assert post(a, "poll", {}, {**visitor, "X-Chat-CSRF": "errado"}).status_code == 403
        assert post(a, "poll", {}, {**visitor, "Origin": "https://eeglife.example"}).status_code == 403
        def inbound(i):
            return post((a,b)[i%2], "message", {"id":"original","text":"Quero falar com um atendente humano"})
        with ThreadPoolExecutor(6) as pool:
            answers = list(pool.map(inbound, range(8)))
        assert all(r.status_code == 200 for r in answers), [r.text for r in answers]
        assert sum(r.json()["processed"] for r in answers) == 1
        with pg_engine.connect() as conn:
            cid, state = conn.execute(text("SELECT id,state FROM connect_conversations")).one()
            assert state == "awaiting_human"
        path = f"/api/v1/connect/conversations/{cid}"
        assert a.post(path+"/assign", headers=auth).status_code == 200
        person = a.post("/api/v1/pessoas", headers=auth, json={
            "nome_completo": "Pessoa Teste Omnicanal",
            "contatos": [{"tipo": "whatsapp", "valor": SYNTH_PHONE, "principal": True}],
            "consentimento_whatsapp": "concedido"})
        assert person.status_code == 201, person.text
        confirmed = a.post(path+"/identity", headers=auth, json={"person_id":person.json()["id"]})
        assert confirmed.json()["identity"] == "confirmed", confirmed.text
        assert a.get(path+"?tenant=eeglife", headers=auth).status_code == 403
        reply_key = {**auth, "Idempotency-Key":str(uuid4())}
        def interrupted(*args, **kwargs):
            raise RuntimeError("simulated_process_exit")
        with monkeypatch.context() as patch:
            patch.setattr(ConnectEngine, "_settle", interrupted)
            with pytest.raises(RuntimeError, match="simulated_process_exit"):
                a.post(path+"/reply", headers=reply_key, json={"text":"Resposta de teste"})
        # Avança apenas o prazo da reivindicação interrompida.
        with pg_engine.begin() as conn:
            conn.execute(text("""UPDATE connect_outbox SET lease_until=now()-interval '1 minute'
                    WHERE conversation_id=:cid AND state='sending'"""), {"cid":cid})
        _, bind = make_engine(get_settings())
        run_once(bind, sessionmaker(pg_engine))
        with pg_engine.connect() as conn:
            assert conn.execute(text("SELECT state FROM connect_outbox")).scalar_one() == "sent"
            assert conn.execute(text("SELECT count(*) FROM omni_accept")).scalar_one() == 1
        reply = b.post(path+"/reply", headers=reply_key, json={"text":"Resposta de teste"})
        assert reply.json().get("delivery") == "sent", reply.text
        assert post(b,"poll",{}).json()["messages"] == ["Resposta de teste"]
        with ThreadPoolExecutor(4) as pool:
            codes = list(pool.map(lambda i: post((a,b)[i%2],"message",{"id":str(i),"text":"Olá"}).status_code,
                                  range(10)))
        assert codes.count(200) == 7 and codes.count(429) == 3
        with pg_engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM connect_messages WHERE direction='in'")).scalar_one() == 8
        page = post(b,"poll",{}).json()
        assert page["messages"] == ["Resposta de teste"]
        assert post(b,"poll",{"after":page["after"]}).json()["messages"] == []
        # No host correto da outra marca o cookie copiado ainda é recusado.
        other = "https://eeglife.example"
        denied = b.post(other+LAB+"poll", json={}, headers={**visitor, "Origin":other})
        assert denied.status_code == 403
        assert post(a,"close",{}).status_code == 200
        assert post(b,"poll",{}).status_code == 403

        expired = a.post(LAB+"open", headers=site, json={"consent":True})
        with pg_engine.begin() as conn:
            conn.execute(text("UPDATE omni_session SET expires=now() WHERE closed_at IS NULL"))
        assert a.post(LAB+"poll", headers={**site, "X-Chat-CSRF":expired.json()["csrf"]}, json={}).status_code == 403

        account = "900000000000002"
        payload = {"object":"instagram","entry":[{"id":account,"messaging":[{
            "sender":{"id":"sintetico"},"recipient":{"id":account},
            "timestamp":int(datetime.now(timezone.utc).timestamp()*1000),
            "message":{"mid":"msg","text":"parar"}}]}]}
        body = json.dumps(payload).encode()
        assert a.post(LAB+"instagram",content=body).status_code == 403
        sig = {"X-Hub-Signature-256":"sha256="+hmac.digest(SECRET.encode(),body,"sha256").hex()}
        for expected in [1,0]:
            assert a.post(LAB+"instagram",content=body,headers=sig).json() == {"processed":expected}
        with pg_engine.connect() as conn:
            assert conn.execute(text("SELECT state FROM connect_conversations WHERE tenant='eeglife'")).scalar() == "blocked"

        # Mesmo remetente e mid em outro perfil pertencem a uma conversa independente.
        account = "900000000000001"
        entry = payload["entry"][0]
        entry["id"] = entry["messaging"][0]["recipient"]["id"] = account
        entry["messaging"][0]["message"]["text"] = "Quero agendar um exame"
        body = json.dumps(payload).encode()
        sig = {"X-Hub-Signature-256": "sha256=" + hmac.digest(SECRET.encode(), body, "sha256").hex()}
        assert b.post(LAB+"instagram", content=body, headers=sig).json() == {"processed": 1}
        inbox = a.get("/api/v1/connect/inbox?channel=instagram", headers=auth).json()["itens"]
        assert len(inbox) == 1 and inbox[0]["identity"] == "unknown"
        ig_path = "/api/v1/connect/conversations/" + inbox[0]["id"]
        assert a.post(ig_path+"/assign", headers=auth).status_code == 200
        reply = a.post(ig_path+"/reply", headers={**auth, "Idempotency-Key":str(uuid4())},
                       json={"text":"Vamos conferir os horários."})
        assert reply.json().get("delivery") == "sent", reply.text
