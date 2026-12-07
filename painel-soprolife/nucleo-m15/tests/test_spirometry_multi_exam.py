"""LIFE-SPIROMETRY-MULTI-EXAM-01 — múltiplas espirometrias do mesmo paciente.

Somente dados sintéticos: pessoas "TESTE APAGAR", CPFs gerados pela própria
regra de dígito verificador, nenhum dado real.
"""

from __future__ import annotations

import hashlib

import pytest
from sqlalchemy import func, select

from app.models import FinancialEntry, FiscalDocument, ReportDocumentVersion, SpirometryExam
from app.services import spirometry_external_id as sx
from app.services.cpf import _digito_verificador
from tests.test_m25_2_native_report import (  # noqa: F401 — fixture autouse reaproveitada
    _configure_profile,
    _pdf_text,
    _physician,
    _preview,
    _release,
    _stored_bytes,
    _upload,
    reports_enabled,
)

API = "/api/v1"


def _cpf(base9: str) -> str:
    d1 = _digito_verificador(base9, 10)
    d2 = _digito_verificador(base9 + str(d1), 11)
    return f"{base9}{d1}{d2}"


CPF_A = _cpf("390533447")
CPF_B = _cpf("111444777")


def _fmt(c):
    return f"{c[:3]}.{c[3:6]}.{c[6:9]}-{c[9:]}"


def _pessoa(client, auth, nome="TESTE APAGAR Paciente 001", cpf=CPF_A):
    body = {"nome_completo": nome, "contatos": []}
    if cpf:
        body["cpf"] = cpf
    r = client.post(f"{API}/pessoas", json=body, headers=auth("operacional"))
    assert r.status_code == 201, r.text
    return r.json()


def _atendimento(client, auth, pessoa, *, posicao=None, ident=None, confirmar=False,
                 valor="150.00", chave=None, reteste=False, bd=False, status="Realizado",
                 data="2026-12-07", modalidade="residencial"):
    esp = {"data_exame": data, "status": status, "modalidade": modalidade,
           "broncodilatador": bd}
    if posicao:
        esp["posicao_realizacao"] = posicao
    if ident:
        esp["identificador_externo_original"] = ident
    if confirmar:
        esp["confirmar_vinculo_identificador"] = True
    if reteste:
        esp["reteste_sem_cobranca"] = True
    corpo = {"person_id": pessoa["id"], "tipo": "espirometria_soprolife", "espirometria": esp}
    if valor:
        corpo["financeiro"] = {"espirometria": {"valor": valor, "status": "Pendente",
                                                "data_competencia": data}}
    if chave:
        corpo["idempotency_key"] = chave
    return client.post(f"{API}/atendimentos", json=corpo, headers=auth("operacional"))


def _codigo(resp):
    body = resp.json()
    detail = body.get("detail") or body.get("erro", {}).get("mensagem")
    return detail.get("codigo") if isinstance(detail, dict) else None


# ------------------------------------------------------------ identificador


def test_analisa_cpf_normal_e_cpf_com_traco():
    normal = sx.analisar(_fmt(CPF_A))
    assert (normal.tipo, normal.cpf) == ("cpf", CPF_A)
    for variante in (_fmt(CPF_A) + "-", CPF_A + "-", _fmt(CPF_A) + "--"):
        a = sx.analisar(variante)
        assert (a.tipo, a.cpf, a.original) == ("cpf_com_traco", CPF_A, variante)


def test_nao_relaxa_validacao_do_cpf():
    invalido = CPF_A[:-1] + str((int(CPF_A[-1]) + 1) % 10)
    assert sx.analisar(invalido + "-").tipo == "outro"
    assert sx.analisar(invalido + "-").cpf is None
    assert sx.analisar(CPF_A + "-x").tipo == "outro"
    assert sx.analisar("  ") is None
    original = "  " + CPF_A + "-  "
    assert sx.analisar(original).cpf == CPF_A
    assert sx.analisar(original).original == original
    assert sx.analisar("MIR  007").original == "MIR  007"


def test_cpf_com_traco_nao_e_aceito_como_cpf_cadastral(client, auth):
    # O cadastro continua exigindo um CPF de 11 dígitos válidos: o traço
    # extra é só do equipamento. (A normalização canônica já descarta
    # pontuação; o que não pode é gravar outra coisa que não o CPF.)
    p = _pessoa(client, auth)
    dup = client.post(f"{API}/pessoas", json={"nome_completo": "TESTE APAGAR Outro",
                                              "cpf": CPF_A + "-", "contatos": []},
                      headers=auth("operacional"))
    assert dup.status_code == 409, dup.text  # mesmo CPF → mesma pessoa, nunca outra
    assert p["id"]


# -------------------------------------------- uma pessoa, dois exames no dia


def test_dois_exames_mesmo_dia_posicoes_distintas_faturaveis(client, auth, db):
    p = _pessoa(client, auth)
    sentada = _atendimento(client, auth, p, posicao="sentada", ident=_fmt(CPF_A),
                           chave="multi-sentada")
    assert sentada.status_code == 201, sentada.text
    # CPF + traço: sem confirmação humana, recusado — nada criado.
    sem_conf = _atendimento(client, auth, p, posicao="decubito_dorsal",
                            ident=_fmt(CPF_A) + "-", chave="multi-deitada")
    assert sem_conf.status_code == 409 and _codigo(sem_conf) == "confirmacao_vinculo_necessaria"
    deitada = _atendimento(client, auth, p, posicao="decubito_dorsal",
                           ident=_fmt(CPF_A) + "-", confirmar=True, chave="multi-deitada")
    assert deitada.status_code == 201, deitada.text

    e1, e2 = sentada.json()["espirometria"], deitada.json()["espirometria"]
    assert e1["person_id"] == e2["person_id"] == p["id"]
    assert e1["id"] != e2["id"] and e1["public_code"] != e2["public_code"]
    assert e1["data_exame"] == e2["data_exame"] == "2026-12-07"
    assert (e1["posicao_realizacao"], e2["posicao_realizacao"]) == ("sentada", "decubito_dorsal")
    assert e2["posicao_realizacao_rotulo"] == "Deitada — decúbito dorsal"
    assert e2["identificador_externo_original"] == _fmt(CPF_A) + "-"
    assert e1["broncodilatador"] is e2["broncodilatador"] is False

    receitas = db.scalars(select(FinancialEntry).where(FinancialEntry.tipo == "receita")).all()
    assert sorted(r.spirometry_exam_id for r in receitas) == sorted([e1["id"], e2["id"]])
    # Nenhuma pessoa nova; nenhuma NFS-e emitida automaticamente.
    assert client.get(f"{API}/pessoas", headers=auth("leitura")).json()["total"] == 1
    assert db.scalar(select(func.count()).select_from(FiscalDocument)) == 0


def test_reimportacao_nao_duplica_exame_nem_cobranca(client, auth, db):
    p = _pessoa(client, auth)
    assert _atendimento(client, auth, p, posicao="sentada", ident="  MIR  007  ", confirmar=True, chave="reimp-1").status_code == 201
    repetido = _atendimento(client, auth, p, posicao="sentada", ident="  MIR  007  ", confirmar=True, chave="reimp-1")
    assert repetido.status_code == 409 and _codigo(repetido) == "atendimento_repetido"
    assert db.scalars(select(SpirometryExam.identificador_externo_original)).all() == ["  MIR  007  "]
    assert db.scalar(select(func.count()).select_from(FinancialEntry)) == 1


def test_cpf_e_data_nao_sao_chave_de_deduplicacao(client, auth, db):
    p = _pessoa(client, auth)
    a = _atendimento(client, auth, p, chave="sem-posicao-1")
    b = _atendimento(client, auth, p, chave="sem-posicao-2")
    assert a.status_code == b.status_code == 201
    assert db.scalar(select(func.count()).select_from(SpirometryExam)) == 2


# ---------------------------------------------------------- identidade


@pytest.mark.parametrize("confirmado, sufixo", [(False, ""), (True, ""), (True, "-")])
def test_identidade_divergente_bloqueia_mesmo_com_confirmacao(client, auth, db, confirmado, sufixo):
    p = _pessoa(client, auth)
    r = _atendimento(client, auth, p, ident=_fmt(CPF_B) + sufixo, confirmar=confirmado)
    assert r.status_code == 409 and _codigo(r) == "identidade_divergente"
    assert db.scalar(select(func.count()).select_from(SpirometryExam)) == 0


def test_cpf_de_outra_pessoa_bloqueia_mesmo_confirmado(client, auth, db):
    p = _pessoa(client, auth)
    _pessoa(client, auth, nome="TESTE APAGAR Paciente 002", cpf=CPF_B)
    r = _atendimento(client, auth, p, ident=CPF_B + "-", confirmar=True)
    assert r.status_code == 409 and _codigo(r) == "identificador_de_outra_pessoa"
    assert db.scalar(select(func.count()).select_from(SpirometryExam)) == 0


def test_cadastro_sem_cpf_exige_confirmacao_e_nao_preenche_cpf(client, auth, db):
    p = _pessoa(client, auth, cpf=None)
    assert _codigo(_atendimento(client, auth, p, ident=CPF_A)) == "confirmacao_vinculo_necessaria"
    ok = _atendimento(client, auth, p, ident=CPF_A, confirmar=True)
    assert ok.status_code == 201, ok.text
    pessoa = client.get(f"{API}/pessoas/{p['id']}", headers=auth("leitura")).json()
    assert not pessoa.get("cpf")


# ----------------------------------------------- reteste e pré/pós-BD


def test_reteste_sem_cobranca_distinto_de_exame_faturavel(client, auth, db):
    p = _pessoa(client, auth)
    assert _atendimento(client, auth, p, posicao="sentada").status_code == 201
    com_valor = _atendimento(client, auth, p, posicao="sentada", reteste=True)
    assert com_valor.status_code == 422 and _codigo(com_valor) == "reteste_com_cobranca"
    reteste = _atendimento(client, auth, p, posicao="sentada", reteste=True, valor=None)
    assert reteste.status_code == 201, reteste.text
    assert reteste.json()["espirometria"]["reteste_sem_cobranca"] is True
    assert db.scalar(select(func.count()).select_from(FinancialEntry)) == 1


def test_pre_e_pos_bd_continuam_um_unico_exame(client, auth, db):
    p = _pessoa(client, auth)
    r = _atendimento(client, auth, p, bd=True)
    assert r.status_code == 201
    assert r.json()["espirometria"]["broncodilatador"] is True
    assert db.scalar(select(func.count()).select_from(SpirometryExam)) == 1
    assert db.scalar(select(func.count()).select_from(FinancialEntry)) == 1


# ----------------------------------------------------------- agenda


def test_reservas_do_mesmo_dia_so_coexistem_com_posicoes_distintas(client, auth):
    p = _pessoa(client, auth)

    def reservar(posicao=None):
        body = {"person_id": p["id"], "data_exame": "2026-12-20", "status": "Aguardando",
                "continuar_sem_rastreamento": True}
        if posicao:
            body["posicao_realizacao"] = posicao
        return client.post(f"{API}/espirometrias", json=body, headers=auth("operacional"))

    primeiro = reservar("sentada")
    assert primeiro.status_code == 201, primeiro.text
    assert reservar("sentada").status_code == 409
    assert reservar().status_code == 409
    assert reservar("decubito_dorsal").status_code == 201


# ------------------------------------------------------------ laudos


def test_historico_sem_posicao_nao_e_presumido(client, auth, db):
    p = _pessoa(client, auth)
    e = _atendimento(client, auth, p).json()["espirometria"]
    assert e["posicao_realizacao"] is None and e["posicao_realizacao_rotulo"] is None


def test_laudos_independentes_com_posicao_e_assinado_imutavel(client, auth, db):
    p = _pessoa(client, auth)
    doctor, doctor_auth = _physician(db, suffix="901")
    profile = _configure_profile(client, auth, doctor, crm="00901")
    casos = []
    for pos, ident, conf in (("sentada", CPF_A, False), ("decubito_dorsal", CPF_A + "-", True)):
        exam = _atendimento(client, auth, p, posicao=pos, ident=ident, confirmar=conf,
                            bd=False, modalidade="cowork").json()["espirometria"]
        up = _upload(client, auth, exam, profile)
        assert up.status_code == 201, up.text
        casos.append({"exam": exam, "document": up.json(), "doctor_auth": doctor_auth})
    assert casos[0]["document"]["id"] != casos[1]["document"]["id"]

    textos = []
    for caso in casos:
        previa = _preview(client, caso, bronchodilator_code="BD_NAO_REALIZADO")
        assert previa.status_code == 200, previa.text
        body = previa.json()
        caso["preview"] = body
        textos.append(_pdf_text(_stored_bytes(db, db.get(ReportDocumentVersion,
                                                          body["preview_version_id"]))))
        db.rollback()
    assert "Sentada" in textos[0] and "decúbito dorsal" not in textos[0]
    assert "decúbito dorsal" in textos[1]

    db.rollback()  # SQLite: soltar a leitura antes de o cliente escrever
    liberado = _release(client, casos[0], casos[0]["preview"])
    assert liberado.status_code == 200, liberado.text
    versao = db.get(ReportDocumentVersion, casos[0]["preview"]["preview_version_id"])
    antes = hashlib.sha256(_stored_bytes(db, versao)).hexdigest()
    db.rollback()
    # Corrigir a posição depois NÃO reescreve o laudo já assinado.
    r = client.patch(f"{API}/espirometrias/{casos[0]['exam']['id']}",
                     json={"posicao_realizacao": "em_pe"}, headers=auth("operacional"))
    assert r.status_code == 200, r.text
    db.expire_all()
    assert hashlib.sha256(_stored_bytes(db, db.get(ReportDocumentVersion, versao.id))).hexdigest() == antes
    # O outro laudo segue independente, ainda não liberado.
    outro = client.get(f"{API}/laudos/{casos[1]['document']['id']}", headers=doctor_auth)
    assert outro.status_code == 200
    assert outro.json().get("released_at") in (None, "")
