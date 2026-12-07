"""PILOT-FINAL-01 — situação consolidada das integrações (WhatsApp, Instagram, chat, Anthropic, Pix, webhooks).

Só leitura e só metadados: etapa, disponibilidade, o que falta configurar, último evento observado,
orçamento e a ação de pausa (rota existente). Nunca devolve segredo, telefone, ID real de conta ou conteúdo.
Entra no relatório da Saúde operacional (`GET /connect/monitoring`): não é um painel novo.
"""
from __future__ import annotations


def _set(v) -> bool:
    if v is None:
        return False
    return bool(v.get_secret_value() if hasattr(v, "get_secret_value") else v)


def _last_events(db) -> dict:
    from sqlalchemy import func, inspect, select
    from ..models import ConnectConversation as C
    if db is None or not inspect(db.get_bind()).has_table("connect_conversations"):
        return {}
    rows = db.execute(select(C.channel, func.max(C.last_inbound_at)).group_by(C.channel)).all()
    return {ch: at.isoformat() if at else None for ch, at in rows}


def integrations(settings, db=None) -> list[dict]:
    from .activation import AUTHORIZED_UP_TO
    from .llm import LLM_AUTHORIZED, LLM_EXTERNAL_AUTHORIZED_UP_TO, paused
    from .meta_channels import CHANNEL_AUTHORIZED_UP_TO
    s = settings
    last = _last_events(db)
    pause_channel = ({"method": "POST", "path": "/connect/rc/channels/{canal}/{conta}", "body": {"mode": "paused"}}
                     if s.connect_rc_controls else None)
    out = []

    wa_pending = []
    if AUTHORIZED_UP_TO == "simulated":
        wa_pending.append("etapa_meta_test_number_nao_liberada_no_codigo")
    if s.connect_cloud_transport != "graph_http":
        wa_pending.append("transporte_simulado")
    for name in ("connect_cloud_app_secret", "connect_cloud_verify_token", "connect_cloud_access_token",
                 "connect_cloud_test_recipients"):
        if not _set(getattr(s, name, None)):
            wa_pending.append("falta_" + name.removeprefix("connect_cloud_"))
    out.append({"id": "whatsapp", "label": "WhatsApp Cloud API", "stage": s.connect_whatsapp_cloud_stage,
                "authorized_up_to": AUTHORIZED_UP_TO,
                "state": "simulado" if s.connect_cloud_transport != "graph_http" else s.connect_whatsapp_cloud_stage,
                "available": s.connect_enabled, "pending": wa_pending, "last_event_at": last.get("whatsapp"),
                "sequence": ["meta_test_number", "official_homologation_1775", "production_1775"], "pause": pause_channel})

    ig_up = CHANNEL_AUTHORIZED_UP_TO["instagram"]
    out.append({"id": "instagram", "label": "Instagram Direct", "stage": "simulated", "authorized_up_to": ig_up,
                "state": "simulado", "available": s.connect_enabled,
                "pending": (["etapa_homologation_nao_liberada_no_codigo"] if ig_up == "simulated" else [])
                + ["conta_profissional_de_teste_e_testadores", "permissao_instagram_manage_messages_app_review",
                   "assinatura_webhook_messages_no_app_meta"],
                "last_event_at": last.get("instagram"), "pause": pause_channel})

    web_up = CHANNEL_AUTHORIZED_UP_TO["webchat"]
    out.append({"id": "webchat", "label": "Chat do site", "stage": "simulated", "authorized_up_to": web_up,
                "state": ("widget_simulado" if s.connect_webchat_widget else "desligado"),
                "available": s.connect_enabled and s.connect_webchat_widget,
                "pending": (["etapa_homologation_nao_liberada_no_codigo"] if web_up == "simulated" else [])
                + ([] if s.connect_webchat_widget else ["M15_CONNECT_WEBCHAT_WIDGET=false"])
                + ["origem_https_do_site_e_convites_de_teste"],
                "last_event_at": last.get("webchat"), "pause": pause_channel})

    prov = s.connect_soprana_llm_provider
    ai_pending = []
    if LLM_EXTERNAL_AUTHORIZED_UP_TO == "blocked":
        ai_pending.append("etapa_homologation_synthetic_nao_liberada_no_codigo")
    if "external" not in LLM_AUTHORIZED:
        ai_pending.append("external_fora_de_LLM_AUTHORIZED")
    if not _set(s.connect_soprana_llm_external_api_key):
        ai_pending.append("falta_credencial")
    if not s.connect_soprana_llm_prices:
        ai_pending.append("falta_tabela_de_precos")
    if not s.connect_soprana_llm_monthly_usd:
        ai_pending.append("falta_teto_mensal_usd")
    if not s.connect_soprana_llm_pause_file:
        ai_pending.append("falta_arquivo_de_pausa")
    is_paused = paused(s)
    out.append({"id": "anthropic", "label": "Anthropic (Soprana)", "stage": LLM_EXTERNAL_AUTHORIZED_UP_TO,
                "authorized_up_to": LLM_EXTERNAL_AUTHORIZED_UP_TO, "state": "pausado" if is_paused else prov,
                "available": prov != "off" and not is_paused, "pending": ai_pending, "last_event_at": None,
                "models": {"atendimento": s.connect_soprana_llm_external_model,
                           "copiloto": s.connect_soprana_llm_external_model_copiloto or s.connect_soprana_llm_external_model},
                "budget": {"daily_tokens": s.connect_soprana_llm_daily_tokens,
                           "monthly_tokens": s.connect_soprana_llm_monthly_tokens,
                           "monthly_usd": s.connect_soprana_llm_monthly_usd or None},
                "pause": ({"method": "POST", "path": "/connect/soprana/llm/" + ("resume" if is_paused else "pause")}
                          if s.connect_soprana_llm_pause_file else None)})

    out.append({"id": "pix", "label": "Pix", "stage": "laboratorio" if s.connect_pix_lab else "desligado",
                "authorized_up_to": "laboratorio", "state": "laboratorio" if s.connect_pix_lab else "desligado",
                "available": bool(s.connect_pix_lab), "pending": ["contrato_psp_e_dpa", "credencial_psp_de_producao"],
                "last_event_at": None, "pause": None})

    hook_pending = [] if s.connect_rc_external_callbacks else ["M15_CONNECT_RC_EXTERNAL_CALLBACKS=false"]
    if not s.connect_rc_controls:
        hook_pending.append("M15_CONNECT_RC_CONTROLS=false")
    hook_pending.append("infra_https_nginx_codex (docs/CONNECT_CONTRATO_WEBHOOKS.md)")
    out.append({"id": "webhooks", "label": "Webhooks", "stage": "aberto" if s.connect_rc_external_callbacks else "fechado",
                "authorized_up_to": None, "state": "aberto" if s.connect_rc_external_callbacks else "fechado",
                "available": bool(s.connect_rc_external_callbacks),
                "routes": ["/api/v1/connect/callback/whatsapp/{phone_number_id}",
                           "/api/v1/connect/callback/instagram/{ig_id}",
                           "/api/v1/connect/callback/webchat/{conta}/{session|messages|inbox}"],
                "pending": hook_pending, "last_event_at": None, "pause": pause_channel})
    return out
