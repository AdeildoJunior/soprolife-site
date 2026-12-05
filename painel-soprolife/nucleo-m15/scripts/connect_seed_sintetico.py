"""CONNECT-02-B — semeia conversas FICTÍCIAS no Connect de um banco descartável.

Uso (só fora de prod, banco local/descartável):

    M15_DATABASE_URL=sqlite:////tmp/x.db M15_CONNECT_SIM_SECRET=... \\
    M15_CONNECT_IDENTITY_KEY=... M15_CONNECT_CONTENT_KEYS=v1:... \\
    M15_CONNECT_CONTENT_KEY_ACTIVE=v1 python scripts/connect_seed_sintetico.py

Entra pelo MESMO caminho da API (`engine.receive` com HMAC sobre os bytes,
`SqlStore`, `CoreDirectory`): nenhuma tabela é escrita por fora do motor,
exceto os cadastros sintéticos de pessoa/consentimento que a fila precisa
para demonstrar sugestão, ambiguidade e bloqueios. Telefones só na faixa não
discável +55 21 0000-xxxx; nomes "Paciente Sintético NNN".
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from app.config import get_settings  # noqa: E402
from app.connect import build_simulation  # noqa: E402
from app.connect.crypto import keyring_from_settings  # noqa: E402
from app.connect.directory import CoreDirectory  # noqa: E402
from app.connect.store import SqlStore  # noqa: E402
from app.db import get_sessionmaker  # noqa: E402
from sqlalchemy import select  # noqa: E402
from app.ids import allocate_public_code  # noqa: E402
from app.models import Consent, EegEnrollment, Person, PersonContact  # noqa: E402

# CONNECT-02-C — cobre os tópicos da Soprana (unidades, horários, preços,
# agendamento, telemedicina) e saudações genéricas; a urgência está no roteiro.
FILLER = ["Bom dia, tudo bem?", "Olá! Vocês abrem sábado?", "Boa tarde", "Oi, gostaria de informações",
          "Qual o valor da espirometria?", "Preciso remarcar", "Obrigado pelo retorno", "Vocês fazem domiciliar?",
          "Vocês fazem teleconsulta?", "Aceitam convênio?", "Onde fica a unidade mais perto?",
          "Até que horas vocês atendem?", "Tem vaga para espirometria amanhã?", "Dá para fazer consulta por vídeo?"]


def person(session, n: int, phone: str, **extra) -> str:
    p = Person(public_code=allocate_public_code(session, "people"), nome_completo=f"Paciente Sintético {n:03d}",
               nome_normalizado=f"paciente sintetico {n:03d}", **extra)
    session.add(p)
    session.flush()
    session.add(PersonContact(person_id=p.id, tipo="whatsapp", valor=phone, valor_normalizado=phone.lstrip("+"),
                              principal=True, nao_discavel=True))
    return p.id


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
    adapter = engine.adapters["simulated"]

    # Cadastros sintéticos que exercitam identidade e política de contato.
    p1 = person(session, 1, "+552100009101")
    session.add(Consent(person_id=p1, canal="whatsapp", status="concedido", origem="sintetico"))
    person(session, 2, "+552100009102")
    person(session, 3, "+552100009102")                     # telefone compartilhado
    p4 = person(session, 4, "+552100009105")
    session.add(Consent(person_id=p4, canal="whatsapp", status="revogado", origem="sintetico"))
    person(session, 5, "+552100009106", nao_contatar=True)
    # CONNECT-UX-FINAL — cadastros cuja conversa a equipe JÁ confirmou (nome visível na fila).
    p7 = person(session, 7, "+552100009108")
    session.add(Consent(person_id=p7, canal="whatsapp", status="concedido", origem="sintetico"))
    p8 = person(session, 8, "+552100009109")
    session.add(Consent(person_id=p8, canal="whatsapp", status="concedido", origem="sintetico"))
    p6 = person(session, 6, "+552100009201")
    session.add(EegEnrollment(person_id=p6, consentimento_whatsapp="concedido"))
    session.commit()

    now = datetime.now(timezone.utc)
    scripted = [
        ("sim-soprolife-wa", "whatsapp", "+552100009101", "Queria agendar uma espirometria para a próxima semana", 3),
        ("sim-soprolife-wa", "whatsapp", "+552100009102", "Bom dia, é sobre o exame da minha mãe", 6),
        ("sim-soprolife-wa", "whatsapp", "+552100009103", "Estou com falta de ar forte agora, é urgente", 1),
        ("sim-soprolife-wa", "whatsapp", "+552100009104", "Não quero mais receber mensagens", 9),
        ("sim-soprolife-wa", "whatsapp", "+552100009105", "Oi, tudo bem? Queria agendar", 12),
        ("sim-soprolife-wa", "whatsapp", "+552100009106", "Olá, gostaria de remarcar", 15),
        ("sim-soprolife-ig", "instagram", "sim-ig-0001", "Vocês atendem em Ipanema?", 20),
        ("sim-soprolife-web", "webchat", "sim-web-0001", "Qual o horário de funcionamento?", 25),
        ("sim-soprolife-wa", "whatsapp", "+552100009107", "Quanto custa a consulta? Meu pai está com dor no peito", 2),
        ("sim-soprolife-wa", "whatsapp", "+552100009108", "Oi! Recebi o preparo do exame, obrigado", 7),
        ("sim-soprolife-wa", "whatsapp", "+552100009109", "Posso levar meu acompanhante no dia?", 11),
        ("sim-soprolife-web", "webchat", "sim-web-0002", "Vocês fazem teleconsulta com pneumologista?", 18),
        ("sim-eeglife-wa", "whatsapp", "+552100009201", "Queria agendar um eletroencefalograma", 4),
        ("sim-eeglife-wa", "whatsapp", "+552100009202", "Bom dia, vocês atendem criança?", 30),
    ]
    for i in range(30):                                       # volume para paginar a fila
        scripted.append(("sim-soprolife-wa", "whatsapp", f"+5521000094{i:02d}", FILLER[i % len(FILLER)], 40 + i * 7))
    total = 0
    for n, (account, channel, frm, text, minutes) in enumerate(scripted):
        item = {"id": f"seed-{n:03d}", "from": frm, "type": "text", "text": text,
                "timestamp": int((now - timedelta(minutes=minutes)).timestamp())}
        body = json.dumps({"object": "connect.sim.v1", "account_id": account, "events": [item]},
                          ensure_ascii=False).encode()
        result = engine.receive(channel, account, body, {"X-Connect-Signature": adapter.sign(body)},
                                CoreDirectory(session))
        total += result["processed"]
    # Confirmação HUMANA simulada (o gestor sintético), como faria a equipe na caixa.
    from app.models import User
    gestor = session.scalar(select(User.id).where(User.email == "gestor@connect.local"))
    confirmed = 0
    if gestor:
        directory = CoreDirectory(session)
        for pid in (p7, p8):
            row = next((c for c in engine.inbox_page("soprolife", limit=50, directory=directory)["rows"]
                        if c.observed_identity.person_id == pid), None)
            if row is not None:
                engine.confirm_identity("soprolife", row.id, pid, gestor, directory)
                confirmed += 1
    print(json.dumps({"conversas_processadas": total, "eventos": len(scripted), "identidades_confirmadas": confirmed}))
    session.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
