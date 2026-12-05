"""CONNECT-03-A — arquitetura para a sincronização oficial de histórico (coexistência).

NADA é importado nesta etapa. O que existe aqui é o contrato que a etapa de
importação vai cumprir, para que ela não precise mudar o motor:

Fonte oficial (documentação Meta consultada em 27/11/2026):

- webhook `history`: até 180 dias antes do onboarding, em 3 fases
  (0: dia 0–1, 1: dia 1–90, 2: dia 90–180), cada fase em blocos
  (`chunk_order`, que podem chegar fora de ordem) e `progress` 0–100;
  mensagens de grupo não vêm; mídia só tem ID se tiver até 14 dias;
- webhook `smb_app_state_sync`: contatos do app (add/remove);
- a sincronização é pedida UMA vez por número e só nas 24 h seguintes ao
  onboarding (erros 2593107 / 2593108) — perder a janela exige offboard e
  novo onboarding;
- não existe API para buscar webhook antigo: o que não for capturado na
  chegada se perde.

Decisões já tomadas para a importação futura:

1. Capturar primeiro, processar depois (um webhook pode ter milhares de
   mensagens): o bloco vai cifrado para uma fila própria, nunca direto para a
   caixa de entrada.
2. Chave de idempotência por mensagem = WAMID (o mesmo `event_key` da entrada
   ao vivo), então histórico e tempo real nunca duplicam; bloco identificado
   por (número, fase, chunk_order).
3. Mensagens históricas entram como LIDAS, sem Soprana, sem rascunho, sem
   handoff, sem reabrir conversa e sem alimentar o funil retroativamente.
4. Contato do app (`smb_app_state_sync`) nunca cria pessoa: no máximo
   sugestão de identidade, como qualquer mensagem.
5. Retenção e eliminação valem igual: lápide de eliminação vence histórico.

Até a política escrita de armazenamento existir, `history` e
`smb_app_state_sync` são reconhecidos e DESCARTADOS sem percorrer conteúdo.
"""
from __future__ import annotations

DEFERRED_FIELDS = frozenset({"history", "smb_app_state_sync"})
HISTORY_IMPORT_ENABLED = False


class HistoryImportRefused(Exception):
    code = "coexistence_history_import_not_authorized"


def assert_import_allowed() -> None:
    """Sempre recusa nesta etapa: importar histórico exige política aprovada."""
    if not HISTORY_IMPORT_ENABLED:
        raise HistoryImportRefused(HistoryImportRefused.code)


def chunk_key(phone_number_id: str, phase: int, chunk_order: int) -> str:
    """Identidade de um bloco do histórico (para a fila de captura futura)."""
    if phase not in (0, 1, 2) or not isinstance(chunk_order, int) or chunk_order < 0:
        raise ValueError("coexistence_chunk_invalid")
    return f"{phone_number_id}:{phase}:{chunk_order}"
