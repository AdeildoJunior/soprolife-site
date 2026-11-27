"""CONNECT-03-A — ponte da Cloud API para o funil/CRM EXISTENTES, sem duplicidade.

O receptor legado (`/integrations/whatsapp/*`, `services/whatsapp.py`) já
transforma metadados do WhatsApp em entrada de CRM (`whatsapp_intakes`), lead
e marco de funil (`NOVO_CONTATO` → `PRIMEIRA_RESPOSTA`). O Connect NÃO
reimplementa isso e NÃO altera aquele código: entrega os mesmos eventos ao
mesmo `services.whatsapp.process`, com a MESMA chave de evento
(`digest('whatsapp-event-v1', waba:phone_number_id:WAMID)` com a chave do
receptor). Assim:

- o mesmo WAMID visto pelos dois caminhos vira UMA linha `whatsapp_events`
  (chave primária) — nunca dois leads nem duas "primeiras respostas";
- reentrega da Meta (até 7 dias, duplicada) é absorvida do mesmo jeito;
- resposta enviada PELO CONNECT (que não gera eco) entra como saída quando
  a Meta confirma o envio (status `sent`/`delivered`/`read`).

Só metadados atravessam a ponte (chave, remetente pseudonimizado, telefone em
memória, instante, direção) — nunca conteúdo. A ponte só liga quando o número
da conta Cloud é exatamente o número configurado no receptor legado e
`M15_CONNECT_FUNNEL_BRIDGE=true`.
"""
from __future__ import annotations

from .contracts import EventKind, ParsedInbound


def bridge_ready(settings, waba_id: str, phone_number_id: str, tenant: str) -> str | None:
    """None se a ponte pode rodar; senão o motivo (código)."""
    if not getattr(settings, "connect_funnel_bridge", False):
        return "bridge_disabled"
    if tenant != "soprolife":
        return "bridge_tenant_not_supported"     # o funil legado é da SoproLife
    key = settings.whatsapp_identity_key
    if not key or len(key.get_secret_value()) < 32:
        return "bridge_receiver_key_missing"
    if settings.whatsapp_waba_id != waba_id or settings.whatsapp_phone_number_id != phone_number_id:
        return "bridge_number_mismatch"
    return None


def legacy_events(settings, parsed: list[ParsedInbound], skipped: dict | None = None):
    """Traduz para `services.whatsapp.Event` — mesmo formato e mesma chave do receptor."""
    from ..normalize import normalize_phone
    from ..services import whatsapp as w
    prefix = settings.whatsapp_waba_id + ":" + settings.whatsapp_phone_number_id + ":"
    events, seen = [], set()
    for item in parsed:
        ev = item.event
        if item.phone is None or not ev.provider_ref:
            # Sem telefone (só BSUID): o funil legado não identifica e NADA é
            # criado por aproximação (ver bsuid_crm.py) — só contado.
            if skipped is not None and ev.kind in (EventKind.MESSAGE, EventKind.ECHO):
                skipped["bsuid_only"] = skipped.get("bsuid_only", 0) + 1
            continue
        if ev.kind is EventKind.MESSAGE:
            direction = "in"
        elif ev.kind is EventKind.ECHO and ev.echo_action == "message":
            direction = "out"
        elif ev.kind is EventKind.STATUS and ev.status and ev.status.status in ("sent", "delivered", "read"):
            direction = "out"
        else:
            continue
        phone = normalize_phone("+" + item.phone.raw.lstrip("+"))
        key = w.digest(settings, "whatsapp-event-v1", prefix + ev.provider_ref)
        if key in seen:
            continue                        # vários status do mesmo WAMID no mesmo lote
        seen.add(key)
        events.append(w.Event(key, w.sender_key(settings, phone), phone, direction, ev.occurred_at))
    return sorted(events, key=lambda e: (e.sender, e.at, e.direction != "in", e.key))


def bridge(db, settings, parsed: list[ParsedInbound], *, waba_id: str, phone_number_id: str,
           tenant: str, request_id: str | None = None) -> dict:
    reason = bridge_ready(settings, waba_id, phone_number_id, tenant)
    if reason:
        return {"bridged": 0, "skipped": reason}
    skipped: dict = {}
    events = legacy_events(settings, parsed, skipped)
    if not events:
        return {"bridged": 0, "skipped": None, **skipped}
    from ..services import whatsapp as w
    w.process(db, events, request_id)       # idempotente pela chave; commit próprio
    return {"bridged": len(events), "skipped": None, **skipped}
