"""CONNECT-05-A — semeia a Soprana Intelligence com textos INSTITUCIONAIS SINTÉTICOS.

Só fora de prod, banco local/descartável. Passa pelo MESMO fluxo da central
(rascunho → aprovação por outra pessoa → publicação), com auditoria. Nenhum
preço, horário, endereço ou número: os textos descrevem a política e mandam
o valor para uma pessoa da equipe. Fonte declarada como sintética.

    python scripts/soprana_seed_sintetico.py --autor gestor@connect.local --aprovador admin@connect.local
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.connect.intelligence import Brain  # noqa: E402
from app.db import get_sessionmaker  # noqa: E402
from app.models import User  # noqa: E402

FONTE = "Texto institucional SINTÉTICO para demonstração (não aprovado para uso real)"
ARTICLES = [
    ("soprolife", "servicos", "espirometria-o-que-e", "O que é a espirometria",
     "A espirometria é um exame que mede quanto ar você consegue soprar e com que velocidade. É rápido, não dói "
     "e ajuda o médico a avaliar a função dos pulmões.", ["espirometria", "exame do sopro", "função pulmonar"], None),
    ("soprolife", "servicos", "atendimento-domiciliar", "Atendimento em domicílio",
     "Em alguns casos a espirometria pode ser feita em domicílio. A disponibilidade depende da região e da agenda: "
     "uma pessoa da equipe confirma com você.", ["domicílio", "em casa", "domiciliar"], None),
    ("soprolife", "exames", "espirometria-broncodilatador", "Espirometria com broncodilatador",
     "Algumas espirometrias são feitas em duas etapas, antes e depois de um broncodilatador, conforme o pedido "
     "médico. Quem define é o médico solicitante.", ["broncodilatador", "prova broncodilatadora"], None),
    ("soprolife", "preparo", "preparo-espirometria", "Como se preparar para a espirometria",
     "Antes do exame, evite exercício intenso e refeição pesada. Se você usa remédio para respirar, não suspenda "
     "por conta própria: siga a orientação do seu médico. Leve o pedido médico e um documento com foto.",
     ["preparo", "jejum", "antes do exame"], None),
    ("soprolife", "unidades", "onde-atendemos", "Onde atendemos",
     "Atendemos em unidades parceiras e, em alguns casos, em domicílio. O endereço é confirmado por uma pessoa da "
     "equipe conforme o exame e a agenda.", ["endereço", "unidade", "onde fica"], None),
    ("soprolife", "horarios", "horario-de-atendimento", "Horário de atendimento",
     "Os horários variam conforme a unidade e o dia. Uma pessoa da equipe confirma o horário disponível para você.",
     ["horário", "funcionamento", "abre", "fecha"], None),
    ("soprolife", "precos", "valores", "Valores dos exames",
     "Os valores dependem do exame, do local e da forma de atendimento. Uma pessoa da equipe informa o valor "
     "atualizado antes do agendamento.", ["valor", "preço", "quanto custa"], None),
    ("soprolife", "pagamentos", "formas-de-pagamento", "Formas de pagamento e convênio",
     "As formas de pagamento e a aceitação de convênio são confirmadas por uma pessoa da equipe no momento do "
     "agendamento.", ["pagamento", "pix", "cartão", "convênio"], None),
    ("soprolife", "telemedicina", "teleconsulta", "Teleconsulta",
     "Oferecemos orientação por teleconsulta com profissional habilitado quando indicado. Uma pessoa da equipe "
     "verifica a disponibilidade e explica como funciona a chamada por vídeo.", ["teleconsulta", "vídeo"], None),
    ("soprolife", "faq", "quando-sai-o-resultado", "Quando o resultado fica pronto",
     "O resultado é liberado pelo médico responsável. Quando estiver disponível, avisamos pelo canal que você "
     "escolheu.", ["resultado", "laudo", "prazo"], None),
    ("eeglife", "exames", "modalidades-eeg", "Modalidades de EEG",
     "Registramos exames de eletroencefalograma em diferentes modalidades. A lista vem do catálogo oficial do "
     "painel e não indica disponibilidade: uma pessoa da equipe confirma.", ["eeg", "eletroencefalograma"],
     "eeg_modalidades"),
    ("eeglife", "preparo", "preparo-eeg", "Como se preparar para o EEG",
     "Para o EEG, os cabelos devem estar limpos e secos, sem creme ou óleo. Siga as orientações do pedido médico; "
     "em caso de dúvida, nossa equipe confirma.", ["preparo", "cabelo", "eeg"], None),
]
PENDING = ("soprolife", "faq", "acompanhante", "Posso levar acompanhante?",
           "Sim, você pode vir com um acompanhante. Crianças e pessoas que precisam de ajuda devem vir acompanhadas.",
           ["acompanhante"], None)


def _user(session, email: str) -> User:
    u = session.execute(select(User).where(User.email == email)).scalar_one_or_none()
    if u is None:
        raise SystemExit(f"Usuário não encontrado: {email}")
    return u


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--autor", required=True)
    p.add_argument("--aprovador", required=True)
    args = p.parse_args()
    if get_settings().env == "prod":
        print("Recusado: M15_ENV=prod.", file=sys.stderr)
        return 2
    session = get_sessionmaker()()
    autor, aprovador = _user(session, args.autor), _user(session, args.aprovador)
    brain = Brain(session)
    from app.security import user_effective_roles
    roles = user_effective_roles(aprovador)
    published = 0
    for tenant, cat, slug, title, body, kws, ref in ARTICLES:
        art = brain.create(tenant, cat, slug, {"title": title, "body": body, "keywords": kws, "source": FONTE,
                                               "canonical_ref": ref}, autor.id)
        vid = art["versions"][0]["id"]
        brain.approve(tenant, vid, aprovador.id, roles)
        brain.publish(tenant, vid, aprovador.id)
        published += 1
    tenant, cat, slug, title, body, kws, ref = PENDING
    brain.create(tenant, cat, slug, {"title": title, "body": body, "keywords": kws, "source": FONTE}, autor.id)
    for tenant, greeting in (("soprolife", "Olá! Sou a Soprana, da equipe SoproLife."),
                             ("eeglife", "Olá! Sou a Soprana, da equipe EEGLife.")):
        persona = brain.persona_draft(tenant, {"display_name": "Soprana", "tone": "Acolhedora, objetiva e respeitosa.",
                                               "greeting": greeting,
                                               "closing": "Se precisar, uma pessoa da equipe continua com você.",
                                               "extra_limits": ["Não promete prazo de resultado."],
                                               "max_answer_chars": 700}, aprovador.id)
        pid = persona["versions"][0]["id"]
        brain.persona_transition(tenant, pid, "approve", autor.id)
        brain.persona_transition(tenant, pid, "publish", autor.id)
    session.commit()
    print(json.dumps({"artigos_publicados": published, "rascunhos": 1, "personas": 2}))
    session.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
