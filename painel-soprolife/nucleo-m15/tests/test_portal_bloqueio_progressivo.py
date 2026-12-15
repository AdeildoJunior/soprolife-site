"""Bloqueio progressivo por link no portal de resultados (dados fictícios).

Reaproveita o caso sintético da M26.4 ("TESTE APAGAR", telefones 0000, PDFs
gerados na hora). Prova que:
- quem erra uma ou duas vezes entra normalmente;
- cada janela esgotada sobe um degrau e o resfriamento cresce;
- o fim do resfriamento NÃO zera o degrau (sem ciclos infinitos);
- no degrau de trava, nem a data certa abre, mesmo após muito tempo;
- a resposta é a mesma em qualquer degrau (sem oráculo);
- a equipe recupera pela reemissão auditada do link;
- links antigos (nível 0) continuam funcionando;
- a reserva de tentativa é atômica (teto respeitado mesmo com corrida).
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from app.models import (
    RESULTADO_MAX_TENTATIVAS,
    RESULTADO_NIVEL_TRAVA,
    AuditLog,
)
from app.services import patient_results as prs
from tests.test_m26_4_portal_resultados import (  # noqa: F401 — fixtures
    _acesso,
    _entrar,
    _token,
    caso_a,
    caso_b,
    portal,
    portal_ligado,
)

ERRADA = "1990-01-01"


def _limpar_limitador_ip():
    from app.portal.security import limitador

    limitador.limpar()


def _esgotar_janela(portal, token):
    for _ in range(RESULTADO_MAX_TENTATIVAS):
        _limpar_limitador_ip()
        assert _entrar(portal, token, nascimento=ERRADA).status_code == 401


def _passar_resfriamento(db, document_id):
    acesso = _acesso(db, document_id)
    acesso.locked_until = prs.agora() - timedelta(seconds=1)
    db.commit()


def test_erro_uma_ou_duas_vezes_nao_atrapalha(portal, db, caso_a):
    token = _token(db, caso_a["document_id"])
    assert _entrar(portal, token, nascimento=ERRADA).status_code == 401
    assert _entrar(portal, token, nascimento=ERRADA).status_code == 401
    assert _entrar(portal, token).status_code == 200
    acesso = _acesso(db, caso_a["document_id"])
    assert acesso.failed_attempts == 0 and acesso.lockout_level == 0


def test_degraus_crescem_e_nao_zeram_com_o_tempo(portal, db, caso_a):
    doc = caso_a["document_id"]
    token = _token(db, doc)
    duracoes = []
    for nivel in range(1, RESULTADO_NIVEL_TRAVA):
        _esgotar_janela(portal, token)
        acesso = _acesso(db, doc)
        assert acesso.lockout_level == nivel
        assert _entrar(portal, token).status_code == 429  # nem a data certa
        duracoes.append(prs.cooldown_minutes(nivel))
        _passar_resfriamento(db, doc)
    assert duracoes == sorted(duracoes) and duracoes[0] < duracoes[-1]
    # Último ciclo: trava definitiva.
    _esgotar_janela(portal, token)
    acesso = _acesso(db, doc)
    assert prs.is_hard_locked(acesso) and acesso.locked_until is None
    # Nem com a data certa, nem "muito tempo depois".
    _limpar_limitador_ip()
    assert _entrar(portal, token).status_code == 429
    eventos = db.execute(select(AuditLog.acao).where(
        AuditLog.acao == "resultado_portal_bloqueio_progressivo")).scalars().all()
    assert len(eventos) == RESULTADO_NIVEL_TRAVA


def test_teto_absoluto_de_tentativas_por_link(portal, db, caso_a):
    doc = caso_a["document_id"]
    token = _token(db, doc)
    comparacoes = 0
    for _ in range(RESULTADO_MAX_TENTATIVAS * RESULTADO_NIVEL_TRAVA * 3):
        _limpar_limitador_ip()
        if _entrar(portal, token, nascimento=ERRADA).status_code == 401:
            comparacoes += 1
        else:
            _passar_resfriamento(db, doc)
    assert comparacoes == RESULTADO_MAX_TENTATIVAS * RESULTADO_NIVEL_TRAVA


def test_mesma_resposta_em_qualquer_degrau(portal, db, caso_a):
    doc = caso_a["document_id"]
    token = _token(db, doc)
    _esgotar_janela(portal, token)
    curto = _entrar(portal, token).json()["erro"]
    for _ in range(RESULTADO_NIVEL_TRAVA - 1):
        _passar_resfriamento(db, doc)
        _esgotar_janela(portal, token)
    _limpar_limitador_ip()
    travado = _entrar(portal, token).json()["erro"]
    curto.pop("request_id", None); travado.pop("request_id", None)
    assert curto == travado
    assert "TESTE APAGAR" not in str(travado)


def test_equipe_recupera_com_reemissao_auditada(portal, client, auth, db, caso_a):
    doc = caso_a["document_id"]
    token = _token(db, doc)
    for _ in range(RESULTADO_NIVEL_TRAVA):
        _esgotar_janela(portal, token)
        _passar_resfriamento(db, doc)
    painel = client.get(f"/api/v1/laudos/{doc}/acesso-resultado", headers=auth("operacional"))
    assert painel.json()["travado"] is True and painel.json()["bloqueado"] is True
    novo = client.post(f"/api/v1/laudos/{doc}/acesso-resultado",
                       json={"regenerar": True}, headers=auth("operacional"))
    assert novo.status_code == 200 and novo.json()["travado"] is False
    novo_token = _token(db, doc)
    _limpar_limitador_ip()
    assert _entrar(portal, token).status_code == 401  # o antigo morreu
    assert _entrar(portal, novo_token).status_code == 200
    assert db.execute(select(AuditLog).where(
        AuditLog.acao == "resultado_acesso_regenerado")).first() is not None


def test_link_antigo_nivel_zero_continua_valido(portal, db, caso_a):
    acesso = _acesso(db, caso_a["document_id"])
    assert acesso.lockout_level == 0  # default do servidor para links já emitidos
    assert _entrar(portal, _token(db, caso_a["document_id"])).status_code == 200


def test_reserva_e_atomica(db, caso_a):
    acesso = _acesso(db, caso_a["document_id"])
    concedidas = sum(prs.reserve_attempt(db, acesso) for _ in range(RESULTADO_MAX_TENTATIVAS + 5))
    assert concedidas == RESULTADO_MAX_TENTATIVAS
    assert acesso.failed_attempts == RESULTADO_MAX_TENTATIVAS


def test_procedimento_de_exclusao_revoga_todos_os_links_do_titular(portal, client, auth, db, caso_a):
    """Procedimento interno de exclusão (dados sintéticos): revogar TODOS os acessos válidos do titular,
    com motivo e auditoria; o link deixa de abrir e a trilha (exceção legal) é preservada."""
    from app.models import PatientResultAccess, User

    pessoa = _acesso(db, caso_a["document_id"]).person_id
    operador = db.execute(select(User)).scalars().first()
    validos = db.execute(select(PatientResultAccess).where(
        PatientResultAccess.person_id == pessoa,
        PatientResultAccess.status != "revogado")).scalars().all()
    assert validos
    token = _token(db, caso_a["document_id"])
    for acesso in validos:
        prs.revoke(db, acesso, user_id=operador.id, motivo="pedido_exclusao_titular")
    db.commit()
    assert _entrar(portal, token).status_code == 410
    trilha = db.execute(select(AuditLog).where(AuditLog.acao == "resultado_acesso_revogado")).scalars().all()
    assert len(trilha) == len(validos)
    assert all(a.detalhes.get("motivo") == "pedido_exclusao_titular" for a in trilha)
    # A linha do acesso continua existindo (prova do envio/guarda clínica), só que morta.
    assert db.get(PatientResultAccess, validos[0].id).revoked_at is not None


# ------------------------------------------------ recuperação e isolamento


def _travar(portal, db, document_id, token):
    for _ in range(RESULTADO_NIVEL_TRAVA):
        _esgotar_janela(portal, token)
        _passar_resfriamento(db, document_id)
    _limpar_limitador_ip()


def test_bloqueios_acontecem_em_5_10_15_e_20_erros(portal, db, caso_a):
    doc = caso_a["document_id"]
    token = _token(db, doc)
    for minutos in (15, 60, 240):
        antes = prs.agora()
        _esgotar_janela(portal, token)
        prazo = prs._como_utc(_acesso(db, doc).locked_until) - antes
        assert timedelta(minutes=minutos) <= prazo < timedelta(minutes=minutos + 1)
        _passar_resfriamento(db, doc)
    _esgotar_janela(portal, token)
    assert prs.is_hard_locked(_acesso(db, doc))


def test_reemissao_mata_link_e_sessao_aberta(portal, client, auth, db, caso_a):
    doc = caso_a["document_id"]
    antigo = _token(db, doc)
    assert _entrar(portal, antigo).status_code == 200
    assert portal.get("/p/v1/documentos").status_code == 200
    r = client.post(f"/api/v1/laudos/{doc}/acesso-resultado",
                    json={"regenerar": True}, headers=auth("operacional"))
    assert r.status_code == 200
    assert portal.get("/p/v1/documentos").status_code == 401
    assert portal.get("/p/v1/documentos/laudo-assinado").status_code == 401
    assert _entrar(portal, antigo).status_code == 401


def test_recuperacao_so_por_usuario_autorizado_e_auditada(portal, client, auth, db, caso_a, users):
    doc = caso_a["document_id"]
    token = _token(db, doc)
    _travar(portal, db, doc, token)
    rota = f"/api/v1/laudos/{doc}/acesso-resultado"
    assert client.post(rota, json={"regenerar": True}).status_code == 401
    assert client.post(rota, json={"regenerar": True}, headers=auth("leitura")).status_code == 403
    assert prs.is_hard_locked(_acesso(db, doc))
    # O pedido não tem campo de documento pessoal: basta o operador autenticado.
    assert client.post(rota, json={"regenerar": True}, headers=auth("operacional")).status_code == 200
    eventos = db.execute(select(AuditLog).where(
        AuditLog.acao == "resultado_acesso_regenerado")).scalars().all()
    assert [e.user_id for e in eventos] == [users["operacional"].id]


def test_link_travado_nao_afeta_outro_paciente_na_mesma_rede(portal, db, caso_a, caso_b):
    """Sem limpar o freio por rede entre os dois: mesmo IP, links diferentes."""

    _limpar_limitador_ip()
    token_a = _token(db, caso_a["document_id"])
    token_b = _token(db, caso_b["document_id"])
    codigos = [_entrar(portal, token_a, nascimento=ERRADA).status_code for _ in range(30)]
    assert codigos == [401] * RESULTADO_MAX_TENTATIVAS + [429] * (30 - RESULTADO_MAX_TENTATIVAS)
    b = _acesso(db, caso_b["document_id"])
    assert b.failed_attempts == 0 and b.lockout_level == 0
    assert _entrar(portal, token_b, nascimento="1965-11-23").status_code == 200


def test_freio_por_rede_usa_o_endereco_do_proxy_e_nao_o_do_cliente():
    """nginx acrescenta o IP real ao fim; o começo do cabeçalho é forjável."""

    from types import SimpleNamespace
    from app.portal.security import origem_da_requisicao

    def origem(valor):
        return origem_da_requisicao(SimpleNamespace(
            headers={"X-Forwarded-For": valor}, client=None))

    assert origem("198.51.100.7, 203.0.113.9") == origem("192.0.2.1, 203.0.113.9") == "203.0.113.9"
    assert origem("203.0.113.9") == "203.0.113.9"


def test_paciente_bloqueado_recebe_instrucao_simples(portal, db, caso_a):
    token = _token(db, caso_a["document_id"])
    _esgotar_janela(portal, token)
    texto = _entrar(portal, token).json()["erro"]["mensagem"]
    assert "fale com a SoproLife" in texto and "novo link" in texto
    assert "Não envie fotos de documentos" in texto


# ------------------------------------------------- restauração de backup


def _retrato(acesso):
    return {c.name: getattr(acesso, c.name) for c in acesso.__table__.columns}


def _restaurar(db, document_id, retrato):
    acesso = _acesso(db, document_id)
    for coluna, valor in retrato.items():
        setattr(acesso, coluna, valor)
    db.commit()


def test_restauracao_reativa_link_revogado_e_o_comando_fecha(portal, client, auth, db, caso_a, users):
    doc = caso_a["document_id"]
    rota = f"/api/v1/laudos/{doc}/acesso-resultado"
    regenerar = lambda: client.post(rota, json={"regenerar": True}, headers=auth("operacional"))
    geracao_1 = _token(db, doc)
    retrato = _retrato(_acesso(db, doc))            # o "backup"
    assert regenerar().status_code == 200
    geracao_2 = _token(db, doc)                     # circulou depois do backup
    assert client.post(rota + "/revogar", json={"motivo": "enviado a outra pessoa"},
                       headers=auth("operacional")).status_code == 200
    assert _entrar(portal, geracao_1).status_code == 401
    assert _entrar(portal, geracao_2).status_code == 410

    _restaurar(db, doc, retrato)
    # O RISCO, demonstrado: o link antigo volta a abrir...
    assert _entrar(portal, geracao_1).status_code == 200
    # ...e só reemitir recriaria o link revogado, por ser determinístico.
    assert prs.derive_token(retrato["id"], retrato["generation"] + 1) == geracao_2

    operador = users["operacional"].id
    previa = prs.invalidate_after_restore(db, user_id=operador)
    db.rollback()   # solta o SQLite, dividido com o portal
    assert previa["revogados"] >= 1 and previa["sessoes"] >= 1
    assert _entrar(portal, geracao_1).status_code == 200   # dry-run não muda nada
    prs.invalidate_after_restore(db, user_id=operador, executar=True)
    db.commit()
    assert portal.get("/p/v1/documentos").status_code == 401
    assert _entrar(portal, geracao_1).status_code == 410

    assert regenerar().status_code == 200
    novo = _token(db, doc)
    assert novo not in (geracao_1, geracao_2)
    assert _entrar(portal, geracao_1).status_code == 401
    assert _entrar(portal, geracao_2).status_code == 401
    assert _entrar(portal, novo).status_code == 200


def test_restauracao_afasta_geracao_tambem_dos_ja_revogados(client, auth, db, caso_a, users):
    doc = caso_a["document_id"]
    acesso = _acesso(db, doc)
    prs.revoke(db, acesso, user_id=users["operacional"].id, motivo="teste")
    geracao = acesso.generation
    prs.invalidate_after_restore(db, user_id=users["operacional"].id, executar=True)
    db.commit()
    assert _acesso(db, doc).generation == geracao + prs.SALTO_GERACAO_RESTAURACAO
    assert _acesso(db, doc).revoked_motivo == "teste"
