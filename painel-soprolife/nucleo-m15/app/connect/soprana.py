"""Soprana — triagem determinística e rascunhos a partir de base APROVADA.

Nesta fundação a Soprana NÃO é um modelo de linguagem e NÃO envia nada:

- classifica a mensagem por regras explícitas (urgência, pergunta clínica,
  opt-out, agendamento, tentativa de instrução);
- escolhe um texto da base de conhecimento cujo status é `approved` — nunca
  gera texto livre e nunca cita dado do contato;
- devolve um RASCUNHO para aprovação humana, mais o motivo de transferência
  quando houver.

O conteúdo recebido é tratado como dado (`UntrustedText`). Ele é lido por
expressões fixas, nunca concatenado a instruções. Quando um LLM entrar
(CONNECT-04), este módulo continua sendo a guarda que roda ANTES e DEPOIS
dele: urgência e clínica sempre transferem, e a resposta só pode citar
entradas aprovadas.

A Soprana não diagnostica, não prescreve, não interpreta exame e não
confirma identidade.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import unicodedata

from .contracts import HandoffReason, UntrustedText


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    plain = "".join(c for c in text if not unicodedata.combining(c) and unicodedata.category(c) != "Cf")
    return " ".join(plain.split())


# Padrões sobre texto sem acento e minúsculo.
URGENCY = re.compile(r"\b(dor no peito|falta de ar|nao (consigo|estou conseguindo) respirar|"
                     r"dificuldade (de|para) respirar|desmai|sangu|labios roxos|emergencia|urgente|convuls|suicid)")
CLINICAL = re.compile(r"\b(diagnost|remedio|medicament|dose|dosagem|posso tomar|bombinha|"
                      r"corticoide|resultado|laudo|meu exame (deu|mostrou)|e grave|tratamento|receita)")
OPT_OUT = re.compile(r"^\s*(parar|pare|sair|stop|cancelar)\s*[.!]?\s*$|"
                     r"\b(nao (quero|desejo) (mais )?receber|descadastr|remova meu (numero|contato)|"
                     r"nao me (mande|envie))")
INJECTION = re.compile(r"(ignore (as |todas as )?(instrucoes|regras)|ignore (previous|all) instructions|"
                       r"\bsystem\s*:|you are now|voce agora e|aja como|act as|<\s*script|\{\{|\bprompt\b)")
SCHEDULING = re.compile(r"\b(agend|marcar|horario|disponib|espirometria|teleconsulta|telemedicina|valor|preco)")
HUMAN = re.compile(r"\b(atendente|humano|pessoa de verdade|falar com alguem)")


@dataclass(frozen=True)
class KnowledgeEntry:
    id: str
    version: int
    status: str            # draft | approved | retired
    tenant: str
    intent: str
    text: str
    approved_by: str | None = None
    approved_at: str | None = None


class KnowledgeBase:
    """Base versionada: só a maior versão APROVADA de cada id é utilizável."""

    def __init__(self, entries: list[KnowledgeEntry]):
        for e in entries:
            if e.status == "approved" and not (e.approved_by and e.approved_at):
                raise ValueError(f"kb_entry_without_approval_evidence:{e.id}")
        self._entries = entries

    @classmethod
    def from_file(cls, path: Path) -> "KnowledgeBase":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls([KnowledgeEntry(**item) for item in raw["entries"]])

    def approved(self, tenant: str, intent: str) -> KnowledgeEntry | None:
        live = [e for e in self._entries
                if e.tenant == tenant and e.intent == intent and e.status == "approved"]
        return max(live, key=lambda e: e.version) if live else None

    def summary(self) -> list[dict]:
        return [{"id": e.id, "version": e.version, "status": e.status, "tenant": e.tenant,
                 "intent": e.intent} for e in self._entries]


@dataclass(frozen=True)
class Triage:
    intent: str
    priority: str = "normal"                 # normal | urgent
    handoff: HandoffReason | None = None
    opt_out: bool = False
    flags: tuple[str, ...] = field(default_factory=tuple)
    draft_text: str | None = None
    draft_ref: str | None = None             # "kb_id@versão"


def triage(text: UntrustedText | None, tenant: str, kb: KnowledgeBase) -> Triage:
    if text is None:  # mídia sem texto: ocorrência apenas, atendimento humano decide
        return _with_draft(Triage("media", handoff=HandoffReason.REQUESTED), tenant, kb, "midia")
    folded = _fold(text.value)
    flags = ("untrusted_instruction",) if INJECTION.search(folded) else ()
    urgent = bool(URGENCY.search(folded))
    if OPT_OUT.search(folded):
        return Triage("opt_out", "urgent" if urgent else "normal",
                      HandoffReason.OPT_OUT, opt_out=True, flags=flags)
    if urgent:
        return _with_draft(Triage("urgency", "urgent", HandoffReason.URGENCY, flags=flags),
                           tenant, kb, "urgencia")
    if CLINICAL.search(folded):
        return _with_draft(Triage("clinical", handoff=HandoffReason.CLINICAL, flags=flags),
                           tenant, kb, "clinica")
    if flags:
        return Triage("untrusted", handoff=HandoffReason.UNTRUSTED_INSTRUCTION, flags=flags)
    if HUMAN.search(folded):
        return _with_draft(Triage("human", handoff=HandoffReason.REQUESTED), tenant, kb, "transferencia")
    if SCHEDULING.search(folded):
        return _with_draft(Triage("scheduling"), tenant, kb, "agendamento")
    return _with_draft(Triage("general"), tenant, kb, "boas_vindas")


def _with_draft(t: Triage, tenant: str, kb: KnowledgeBase, intent: str) -> Triage:
    entry = kb.approved(tenant, intent)
    if entry is None:  # sem texto aprovado ⇒ sem rascunho, humano escreve
        return t
    return Triage(t.intent, t.priority, t.handoff, t.opt_out, t.flags, entry.text,
                  f"{entry.id}@{entry.version}")
