"""CONNECT-PRIVACY-02 — ligação do primeiro atendimento ao motor, ao outbox e aos portões de canal.

Ordem na entrada (`ConnectEngine._record_inbound`, sob a trava da conversa):
1. Triagem de SEGURANÇA primeiro: urgência, clínica, mídia, instrução suspeita e opt-out seguem o
   caminho normal (orientação de urgência + humano) SEM depender de aceite. Opt-out ainda registra
   a revogação de lembretes e marketing no livro.
2. Conversa com humano (`human_active`) ou bloqueada: o gancho não fala.
3. Senão, `Onboarding.handle`. Prompts entram no OUTBOX como entregas sem autor com concessão
   `privacy` — o despacho reconfere tudo sob trava (`authorize`): marca, versão da política,
   texto re-renderizado idêntico, estado da conversa, contato/consentimento/supressão/janela
   (pergunta NEUTRA: pode ir a telefone compartilhado, como a pergunta de identidade), controles do
   canal (pausa/cota) e transporte simulado. Nada sai por transporte real.

Saída de modelo com finalidade (`lembretes`/`marketing`): `template_block` consulta `allows` com a
projeção canônica da pessoa — revogação em qualquer canal cancela o envio no próximo portão.
"""
from __future__ import annotations

from dataclasses import dataclass

from .contracts import HandoffReason, IdentityStatus
from . import privacy as pv

PRIVACY_REF = "privacy:"
SAFETY = (HandoffReason.URGENCY, HandoffReason.CLINICAL, HandoffReason.UNTRUSTED_INSTRUCTION)


@dataclass(frozen=True)
class PrivacyPermit:
    prompt: pv.Prompt
    privacy: bool = True
    limit: int = 0
    urgent: bool = False

    def time_block(self, now):
        return None


class PrivacyHook:
    def __init__(self, catalog: pv.PolicyCatalog, *, clock, memory_ledger: pv.MemoryLedger | None = None):
        self.catalog, self.clock = catalog, clock
        self._memory = memory_ledger or pv.MemoryLedger()

    def ledger(self, tx):
        s = getattr(tx, "s", None)
        return pv.SqlLedger(s) if s is not None else self._memory

    def onboarding(self, tx) -> pv.Onboarding:
        return pv.Onboarding(self.catalog, self.ledger(tx), clock=self.clock)

    @staticmethod
    def hints(c, directory) -> dict:
        ident = c.identity
        person = ident.person_id if ident and ident.status is IdentityStatus.CONFIRMED else None
        minor = bool(person and hasattr(directory, "is_minor") and directory.is_minor(c.tenant, person))
        shared = bool(c.observed_identity and c.observed_identity.status is IdentityStatus.AMBIGUOUS)
        return {"person_id": person, "minor_hint": minor, "shared_hint": shared}

    # ------------------------------------------------------------ entrada
    def on_inbound(self, engine, tx, c, ev, t, *, eligible: bool, expires_at, now, directory) -> bool:
        """True = a entrada foi tratada pela privacidade (não vai para a triagem da base)."""
        from .engine import S
        ob = self.onboarding(tx)
        hints = self.hints(c, directory)
        if t.opt_out:
            ob.handle(c.tenant, c.channel, c.sender_ref, pv.Inbound(text="sair"), **hints)
            engine._trail(tx, c, "privacy.optout_recorded")
            return False
        if t.handoff in SAFETY or t.priority == "urgent" or ev.content_type != "text":
            return False                     # segurança e mídia: caminho normal, sem depender de aceite
        if c.state in (S.HUMAN_ACTIVE, S.BLOCKED):
            return False
        text = ev.text.value if ev.text is not None else None
        out = ob.handle(c.tenant, c.channel, c.sender_ref, pv.Inbound(ev.reply_id, text), **hints)
        if t.handoff is HandoffReason.REQUESTED and not out.handoff:
            return False                     # "quero falar com alguém" por outras palavras: triagem normal
        if not out.consumed and out.step == "pronto" and not out.prompts:
            return False                     # já cumpriu o primeiro atendimento: triagem normal
        for r in out.recorded:
            engine._trail(tx, c, "privacy.recorded", detail=r)
        if out.held_message:
            engine._trail(tx, c, "privacy.held")
        if c.state is S.NEW:
            engine._move(c, S.TRIAGE, detail="privacy", tx=tx)
        engine._discard_pending(c, None, now)
        if out.step != "pronto":
            c.flags.add("privacidade_pendente")
        else:
            c.flags.discard("privacidade_pendente")
        if out.handoff:
            c.flags.add("privacidade_humano")
            if c.state is not S.AWAITING_HUMAN:
                engine._handoff(tx, c, HandoffReason.REQUESTED, actor=None)
        if eligible or c.state is S.AWAITING_HUMAN:
            for prompt in out.prompts:
                self._enqueue(engine, tx, c, prompt, expires_at, now)
        return True

    def _enqueue(self, engine, tx, c, prompt: pv.Prompt, expires_at, now) -> None:
        from .store import Delivery, Message, _id
        text = pv.plain_text(prompt)
        for d in c.deliveries:            # concorrência/reentrega: nunca dois prompts iguais pendentes
            if (d.autonomy or {}).get("privacy") and d.state in ("queued", "retry_wait") \
                    and d.autonomy.get("step") == prompt.step:
                d.state, d.last_error, d.next_attempt_at = "cancelled", "privacy_superseded", None
        msg = Message(_id(), "out", "text", now, text, min(expires_at, now + engine.retention))
        c.messages.append(msg)
        grant = {"privacy": True, "intent": "privacidade", "step": prompt.step,
                 "policy": self.catalog.current(c.tenant).version, "ref": PRIVACY_REF + prompt.step,
                 "facts": [], "revision": None}
        c.deliveries.append(Delivery(_id(), msg.id, None, now, now, autonomy=grant))
        engine._trail(tx, c, "privacy.queued", detail=prompt.step)
        engine._trail(tx, c, "outbox.queued")

    # ------------------------------------------------------------ saída
    def authorize(self, engine, tx, c, delivery, message, directory=None):
        from .autonomy import simulated
        from .engine import S
        grant = delivery.autonomy or {}
        if delivery.author is not None or message is None or message.author is not None:
            return "privacy_closed", None
        adapter = engine.adapters[engine.account(c.channel, c.account_id).adapter]
        if not simulated(adapter):
            return "privacy_simulation_only", None
        if c.state in (S.HUMAN_ACTIVE, S.BLOCKED) and grant.get("step") not in ("recusa", "humano", "optout"):
            return "privacy_human_active", None
        if c.state is S.BLOCKED:
            return "conversation_blocked", None
        if grant.get("policy") != self.catalog.current(c.tenant).version:
            return "privacy_policy_changed", None
        ob = self.onboarding(tx)
        snap = ob.state(c.tenant, c.sender_ref, **self.hints(c, directory) if directory else {})
        prompt = ob.prompt_for(c.tenant, grant.get("step", ""), snap)
        if prompt is None or pv.plain_text(prompt) != message.text:
            return "privacy_prompt_changed", None
        return None, PrivacyPermit(prompt)

    def interactive(self, c, permit) -> dict | None:
        if permit is None or not getattr(permit, "privacy", False) or not permit.prompt.options:
            return None
        return pv.render(permit.prompt, c.channel)

    def template_block(self, tx, c, purpose: str, directory) -> str | None:
        """Envio por modelo com finalidade: consentimento vigente (projeção da pessoa vence)."""
        if purpose == "atendimento":
            return None
        ob = self.onboarding(tx)
        snap = ob.state(c.tenant, c.sender_ref, **self.hints(c, directory))
        ok, why = pv.allows(snap, purpose)
        return None if ok else f"privacy_{purpose}_{why}"

    def link(self, tx, c, person_id: str, user_id: str | None, directory) -> None:
        """Identidade confirmada por humano: escolhas do canal passam a valer para a pessoa."""
        minor = bool(hasattr(directory, "is_minor") and directory.is_minor(c.tenant, person_id))
        center = pv.PrivacyCenter(self.catalog, self.ledger(tx), clock=self.clock)
        center.link_person(c.tenant, c.sender_ref, person_id, user_id=user_id, minor=minor, channel=c.channel)


def gate_for_person(db, catalog: pv.PolicyCatalog, tenant: str, person_id: str, purpose: str,
                    *, minor: bool = False) -> tuple[bool, str]:
    """Portão canônico por pessoa (fora de uma conversa): fluxos comerciais e lembretes."""
    canon = pv.SqlLedger(db).canonical(tenant, person_id)
    snap = pv.snapshot([], catalog.current(tenant), minor_hint=minor, person_id=person_id, canonical=canon)
    return pv.allows(snap, purpose)


_HOOK: PrivacyHook | None = None


def bind(engine, settings):
    """Liga o gancho ao motor quando `M15_CONNECT_PRIVACY_ONBOARDING=true` (só simulação)."""
    global _HOOK
    if not settings.connect_privacy_onboarding or settings.env == "prod":
        return engine
    if _HOOK is None or _HOOK.clock is not engine.clock:
        _HOOK = PrivacyHook(pv.PolicyCatalog.load(), clock=engine.clock)
    import copy
    bound = copy.copy(engine)
    bound.privacy = _HOOK
    return bound
