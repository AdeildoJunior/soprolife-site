"""Trilha de auditoria append-only, com detalhes estritamente permitidos.

- Sanitização RECURSIVA por allowlist: só chaves aprovadas sobrevivem, em
  qualquer nível; valores são escalares curtos ou listas pequenas deles.
- Append-only imposto em duas camadas: trigger no PostgreSQL (migration) e
  guarda de sessão SQLAlchemy (vale também para SQLite de teste).
"""

from sqlalchemy import event
from sqlalchemy.orm import Session

from .models import AuditLog

# Chaves permitidas nos detalhes — tudo fora daqui é descartado.
ALLOWED_KEYS = {
    "public_code", "campos", "status", "tipo", "canal", "motivo", "followup",
    "candidatos_identidade", "nova_data", "resultado", "modo", "source_type",
    "total", "validas", "rejeitadas", "ambiguas", "sha256", "batch_id", "renderizador",
    "decisao", "contexto", "campo", "marcador", "codigo", "fila", "papel",
    "ativo", "report_version_id", "delivery_mode", "institutional_status",
    "reason_code",
    # M26.33 — a relação familiar DECLARADA num vínculo entre duas pessoas
    # (`daughter`, `spouse`, `mother`, `legal_guardian`...). Catálogo fechado
    # dos contratos `ResultDeliveryRelationshipType`/`RelationshipType`:
    # nunca nome, nunca CPF, nunca telefone. Sem ela a trilha registra que
    # alguém foi autorizado a receber um resultado, mas não em que condição
    # — que é justamente o que se audita. `is_legal_guardian` entra pelo
    # mesmo motivo: distingue autorização de entrega de representação legal.
    "relationship_type", "is_legal_guardian",
    # CONNECT-05-E — Soprana: atestado editorial (booleano), provedor de LLM (código
    # fechado: mock/local/external) e contagem de tokens. Nunca texto de pergunta,
    # prompt ou resposta.
    "atestado", "provedor", "tokens",
    # M24C — exclusivamente identificadores técnicos e valores fechados.
    "report_code", "exam_code", "origin_type", "physician_profile_id",
    "assignment_id", "previous_assignment_id", "target_user_id", "fields",
    "physician_role", "active", "verification_status", "template_id",
    "template_version", "page_number", "placement", "signature_status",
    "provider", "predecessor_document_id", "supersedes_template_id",
    "clinically_approved", "version",
    # M25.2 — laudo nativo. Somente identificadores técnicos, códigos de
    # catálogo fechado, hashes e valores booleanos. Nenhuma destas chaves
    # carrega texto clínico, identidade de paciente, nome de arquivo,
    # caminho absoluto ou byte de documento.
    "version_number", "conclusion_code", "bronchodilator_code",
    "location_source", "document_sha256", "signed_text_sha256",
    "validation_code", "handwritten_signature_applied",
    "qualified_signature", "addendum_sequence", "addendum_sha256",
    "supersedes_version_id", "size_bytes", "image_width", "image_height",
    "revoked_previous_asset_id",
    # M25.17 — de qual campo estruturado do exame o local do laudo foi
    # derivado, e qual unidade acabou gravada. São id e rótulo fechado de
    # cadastro institucional (a clínica), nunca do paciente. Sem eles, um
    # laudo impresso com o endereço errado não teria como ser rastreado até
    # a decisão que escolheu aquele endereço.
    "origin_source", "origin_partner_unit_id",
    # Arquivamento de cadastro interno de teste: por que saiu da operação e
    # o que saiu junto. `exames` e `laudos` são listas de código público.
    "exames", "laudos",
    # M25.24 — encerramento operacional do exame. `exam_code` e `reason_code`
    # já estavam na allowlist; o que entra aqui é a competência do
    # fechamento Pastore e o total documentado, ambos institucionais.
    "competencia", "valor_documentado", "itens",
    # M25.29D — quantos arquivos de um envio foram recusados por virem de uma
    # PRÉVIA. É uma contagem inteira, no mesmo espírito de "rejeitadas": o
    # que a auditoria precisa saber é que o incidente aconteceu e com que
    # frequência, nunca qual arquivo era.
    "recusadas_por_previa",
    # M25.29G — recusa de documento assinado inválido. Identificador técnico,
    # motivo de catálogo fechado e dois booleanos derivados de hash/conteúdo.
    "signed_document_id", "match_method", "identico_ao_final", "parece_previa",
    # M25.29H — a evidência que sustenta o aceite automático. São todos
    # booleanos derivados dos bytes do arquivo, mais a contagem de recusas e
    # o estado anterior numa reclassificação. Nenhum deles carrega conteúdo
    # do documento: dizem SE uma propriedade vale, nunca qual é o valor.
    "origem_e_a_versao_final", "tem_estrutura_assinatura", "contem_o_final",
    "metadado_coerente", "codigo_validacao_coerente", "recusadas_por_guarda",
    "status_anterior", "aceito",
    # M26 — ordem do fechamento dentro da competência. É um inteiro pequeno
    # de controle: sem ele a trilha não distingue o fechamento original do
    # complementar, que é exatamente a pergunta que se faz ao auditar por que
    # um mês fechou duas vezes.
    "sequencia",
    # M26.9 — a edição administrativa de cadastro exige antes/depois real.
    # São as duas únicas chaves de PII aceitas e só aparecem no evento
    # `pessoa.cadastro_campo_alterado`, cuja leitura já é admin-only.
    "valor_anterior", "valor_novo",
    # Fechamento de repasse: IDs técnicos, quantidade e valores monetários.
    "quantidade_laudos", "valor_unitario", "total_referencia",
    "valor_pago", "data_pagamento",
    # M26.32 — de qual das três origens veio a mensagem do convite de
    # Instagram: `meta`, `cache`, `cache_vencido`, `desligado`,
    # `indisponivel` ou `sem_publicacao`. É um rótulo de catálogo fechado,
    # nunca token, id de conta Meta ou corpo de resposta da API. Sem ele a
    # trilha não distingue "o paciente recebeu a publicação do dia" de "o
    # paciente recebeu o perfil porque a integração estava fora".
    "fonte_instagram",
    # M26.12 — "retornar para correção": identificador técnico do documento
    # corretivo aberto pela ação, e um booleano dizendo se foi o admin (e
    # não a própria médica) quem acionou a abertura.
    "corrective_document_id", "retornado_por_admin",
    # M26.14 — substituição do PDF técnico de uma corretiva ainda não
    # iniciada: só o id da versão anterior (superada, nunca apagada) e da
    # nova, ambos identificadores técnicos.
    "previous_version_id",
    # M40 — detalhe estruturado de rejeição SEFIN (NFSePostResponseErro),
    # já sanitizado ANTES de chegar aqui por
    # nfse_national.error_sanitizer.sanitize_sefin_errors (contagem limitada,
    # strings truncadas, CPF/CNPJ/chave de acesso/UUID mascarados). Esta
    # allowlist é a segunda camada: cada valor ainda passa por
    # `_sanitize_value` (corte em 120 chars, só escalares numa lista
    # pequena). Nunca corpo bruto da resposta, nunca XML, nunca Base64.
    "sefin_erro_codigos", "sefin_erro_descricoes", "sefin_erro_complementos",
    # M41 — os dois campos documentados adicionais (forma "ResponseErro")
    # e o resumo de FORMATO da resposta (nunca conteúdo):
    # nfse_national.response_diagnostics.summarize_response_shape já entrega
    # só contagens/hash/nomes de chave, nunca corpo/XML/Base64/certificado.
    "sefin_erro_mensagens", "sefin_erro_erros",
    "sefin_resposta_tipo_corpo", "sefin_resposta_content_type",
    "sefin_resposta_tamanho", "sefin_resposta_sha256", "sefin_resposta_chaves_json",
    # M44 — MensagemProcessamento.parametros (flattened across every erros[]
    # item, already sanitized) and the explicit erros[] empty/decoded/
    # unrecognized classification — never the raw body, never item values
    # beyond the already-sanitized parametros scalars.
    "sefin_erro_parametros", "sefin_erros_status", "sefin_erros_contagem",
    "sefin_erros_nomes_campos",
    # M55 — carimbo de processamento do proprio SEFIN
    # (``dataHoraProcessamento``) e os digests das evidencias de SUCESSO
    # (XML submetido e NFS-e devolvida). Apenas timestamp e hashes: nunca
    # corpo, nunca XML, nunca Base64, nunca PII.
    "sefin_data_hora_processamento", "evidencia_dps_enviado_sha256",
    "evidencia_nfse_recebida_sha256", "evidencia_persistencia_falhou",
    # M61 — importação de NFS-e emitida fora deste sistema. Apenas a chave de
    # acesso (identificador fiscal público, nunca PII), a data informada, o
    # vocabulário fechado da operação/ambiente e dois booleanos que registam,
    # explicitamente, o que NÃO se está a afirmar.
    #
    # `note` (texto livre do operador) foi deliberadamente DEIXADO DE FORA:
    # esta allowlist existe precisamente para impedir que texto livre —
    # onde um nome de paciente acabaria mais cedo ou mais tarde — chegue à
    # trilha. A primeira versão da M61 tentou incluí-lo e a allowlist
    # apanhou-a.
    "external_id", "issued_on", "operation", "environment",
    "nfse_xml_present", "fiscal_validity_claimed",
    # M71 — a importação reaproveitou um documento pending provadamente nunca
    # enviado, e quantos pedidos recusados ele já tinha. Booleano e inteiro.
    "reused_pending_document", "prior_refused_requests",
    # M66 — emissão de produção pelo Centro de Comando: o pedido confirmado
    # por um humano, o id da operação no provedor e a contagem de chamadas
    # (a prova de "exatamente um POST"). Identificadores técnicos e inteiros;
    # nunca CPF, nunca senha, nunca corpo de resposta.
    "issuance_request_id", "operation_id", "provider_post_count",
    "provider_get_count", "second_post_attempted",
    # M68 — identificação assistida (Consulta CPF v3 / SERPRO). Só códigos
    # de um vocabulário fechado: se houve consulta externa, o resultado
    # técnico e o que o operador fez com o nome confirmado. Nunca CPF,
    # nascimento, nome devolvido ou token.
    "consulta_serpro_realizada", "identificacao_oficial",
    # M26.36 — ao cancelar uma devolução dada por engano, SE o acesso do
    # paciente ao resultado voltou a ficar disponível. Booleano puro: o id
    # do acesso e a nova geração do link já ficam na própria linha
    # `resultado_acesso_regenerado`, cuja entidade é o acesso.
    "acesso_resultado_restaurado",
    # Lucro analítico: apenas chave de catálogo, vigência, quantidades,
    # códigos técnicos de exame e valores administrativos. Nada clínico.
    "regra_custo", "vigencia_custo", "valor_custo", "local_operacional",
    "data_operacional", "horas_faturaveis", "exames_antes", "exames_depois",
    "estacionamento_override", "combustivel_override", "sala_override",
    "outros_compartilhados",
    "base_receita", "entry_code",
    # Structural historical repair: technical IDs only; no financial rewrite.
    "partner_id", "partner_unit_id", "previous_partner_id", "previous_partner_unit_id",
    # CONNECT-02-A — trilha do SoproLife Connect. `marca` e `estado` são
    # vocabulários fechados (soprolife|eeglife; estados da conversa); o
    # Connect valida ação e `contexto` contra catálogo/regex ANTES de chamar
    # audit() (app/connect/store.py::check_trail). Nunca corpo, telefone,
    # nome ou identificador bruto do provedor.
    "marca", "estado",
}

_MAX_STR = 120
_MAX_LIST = 20


def _sanitize_value(value):
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        return value[:_MAX_STR]
    if isinstance(value, (list, tuple)):
        clean = [_sanitize_value(v) for v in value[:_MAX_LIST]
                 if isinstance(v, (str, int, float, bool)) or v is None]
        return clean
    if isinstance(value, dict):
        return sanitize_details(value)
    return None


def sanitize_details(details: dict | None) -> dict | None:
    if details is None:
        return None
    clean: dict = {}
    for key, value in details.items():
        if key not in ALLOWED_KEYS:
            continue
        if key in {"valor_anterior", "valor_novo"} and isinstance(value, str):
            clean[key] = value[:300]
        else:
            clean[key] = _sanitize_value(value)
    return clean


def audit(
    db: Session,
    acao: str,
    entidade: str | None = None,
    entidade_id: str | None = None,
    user_id: str | None = None,
    request_id: str | None = None,
    detalhes: dict | None = None,
) -> None:
    clean_details = sanitize_details(detalhes)
    if clean_details and acao != "pessoa.cadastro_campo_alterado":
        clean_details.pop("valor_anterior", None)
        clean_details.pop("valor_novo", None)
    db.add(
        AuditLog(
            acao=acao,
            entidade=entidade,
            entidade_id=entidade_id,
            user_id=user_id,
            request_id=request_id,
            detalhes=clean_details,
        )
    )


class AuditAppendOnlyError(RuntimeError):
    pass


@event.listens_for(Session, "before_flush")
def _audit_append_only_guard(session, _flush_context, _instances):
    """Nenhuma sessão da aplicação pode alterar ou apagar audit_logs."""
    for obj in session.dirty:
        if isinstance(obj, AuditLog) and session.is_modified(obj):
            raise AuditAppendOnlyError("audit_logs é append-only (update bloqueado).")
    for obj in session.deleted:
        if isinstance(obj, AuditLog):
            raise AuditAppendOnlyError("audit_logs é append-only (delete bloqueado).")


@event.listens_for(Session, "before_flush")
def _eeg_append_only_guard(session, _flush_context, _instances):
    from .models import EegCaseRevision, EegPreparation, EegTechnicalFile, EegDocument
    immutable = (EegCaseRevision, EegPreparation, EegTechnicalFile, EegDocument)
    for obj in session.dirty:
        if isinstance(obj, immutable) and session.is_modified(obj):
            raise AuditAppendOnlyError("Evidência EEG é append-only.")
    for obj in session.deleted:
        if isinstance(obj, immutable):
            raise AuditAppendOnlyError("Evidência EEG é append-only.")
