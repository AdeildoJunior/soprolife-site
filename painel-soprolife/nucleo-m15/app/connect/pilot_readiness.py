"""Read-only preflight da homologação assistida do número oficial 1775 (11-A).

Sem rede e sem autoridade de liberação: `pilot_released` é sempre False.
"""

from sqlalchemy.exc import SQLAlchemyError

from .activation import ActivationRefused, assert_stage
from .channel_controls import ChannelControls
from .cloud_config import OFFICIAL_STAGE, CloudConfigError, live_templates, official_config
from .contracts import Channel, ChannelAccount
from .funnel_bridge import bridge_ready

MANUAL_CHECKS = (
    "meta_test_number_signed_off", "meta_coexistence_1775_eligibility_confirmed",
    "official_1775_registration_specifically_authorized", "meta_templates_approved",
    "authorized_testers_list_signed_off", "human_only_attendance_and_immediate_pause_rehearsed",
    "callback_tls_and_redacted_logs_verified", "opt_out_business_app_echo_and_single_funnel_verified",
    "backup_restore_and_channel_shutdown_rehearsed", "pilot_window_volume_slo_alerts_and_owners_signed_off",
    "privacy_and_operations_approval",
)


def pilot_readiness(settings, db):
    reasons = []
    try:
        assert_stage(OFFICIAL_STAGE, env=settings.env)
        stage_authorized = True
    except ActivationRefused as exc:
        reasons.append(exc.code)
        stage_authorized = False

    configured = (settings.connect_enabled and settings.connect_rc_controls and settings.connect_rc_external_callbacks
                  and settings.connect_persistence == "database" and settings.connect_cloud_transport == "graph_http"
                  and settings.connect_whatsapp_cloud_stage == OFFICIAL_STAGE)
    if not configured:
        reasons.append("pilot_runtime_not_configured")

    mode = "paused"
    try:
        cfg = official_config(settings)
    except CloudConfigError as exc:
        reasons.append(exc.code)
    else:
        reason = bridge_ready(settings, cfg.waba_id, cfg.phone_number_id, cfg.tenant)
        if reason:
            reasons.append(reason)
        try:
            if not live_templates(settings).usable(cfg.tenant):
                reasons.append("pilot_approved_templates_missing")
        except CloudConfigError as exc:
            reasons.append(exc.code)
        if configured:
            account = ChannelAccount(cfg.tenant, Channel.WHATSAPP, cfg.phone_number_id, "whatsapp_cloud")
            try:
                control = ChannelControls(db.get_bind(), settings.connect_identity_key.get_secret_value().encode())
                mode = control.mode(db, account)
            except (SQLAlchemyError, AttributeError, PermissionError):
                reasons.append("pilot_controls_unavailable")
            if mode != "active":
                reasons.append("pilot_outbound_closed")

    return {
        "stage": OFFICIAL_STAGE, "build_authorized": stage_authorized, "technical_ready": not reasons,
        "pilot_released": False, "blocks": reasons, "manual_signoff_required": list(MANUAL_CHECKS),
        "channels": {"whatsapp": mode, "instagram": "simulated_only", "webchat": "simulated_only"},
    }
