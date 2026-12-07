"""LIFE-SOPRANA-CLOSURE-01 — Instagram e chat do site na etapa `homologation`.

Mesmo modelo de `cloud_config.build_cloud_real`: tudo vem de `m15.env` (fora do Git).

    M15_CONNECT_INSTAGRAM_STAGE=homologation
    M15_CONNECT_INSTAGRAM_TENANT=soprolife
    M15_CONNECT_INSTAGRAM_ACCOUNT_ID=<id da conta profissional de TESTE>
    M15_CONNECT_INSTAGRAM_APP_SECRET / _VERIFY_TOKEN / _ACCESS_TOKEN
    M15_CONNECT_INSTAGRAM_TESTERS=<1 a 5 IGSIDs de usuários de teste autorizados>

    M15_CONNECT_WEBCHAT_STAGE=homologation
    M15_CONNECT_WEBCHAT_TENANT=soprolife
    M15_CONNECT_WEBCHAT_ORIGINS=https://<ambiente isolado>
    M15_CONNECT_WEBCHAT_SESSION_KEY=<>= 32 bytes, exclusiva>
    M15_CONNECT_WEBCHAT_INVITES=<1 a 5 convites>

Fail-closed: faltou, fraco ou repetido ⇒ `ChannelConfigError` (só o código). Mesmo completa, a
configuração NÃO liga nada enquanto `CHANNEL_AUTHORIZED_UP_TO` do canal for `simulated` — o
construtor do adaptador recusa com `channel_stage_not_authorized`.
"""
from __future__ import annotations


class ChannelConfigError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _secret(value, code: str, minimum: int) -> str:
    raw = value.get_secret_value().strip() if value is not None else ""
    if len(raw) < minimum:
        raise ChannelConfigError(code)
    return raw


def _list(value) -> frozenset[str]:
    raw = value.get_secret_value() if value is not None else ""
    return frozenset(x.strip() for x in raw.split(",") if x.strip())


def build_instagram_homologation(settings, identity_key: bytes, *, clock=None, transport=None):
    from .graph_http import HttpGraphTransport
    from .meta_channels import IgAccount, InstagramAdapter
    app_secret = _secret(settings.connect_instagram_app_secret, "instagram_app_secret_missing", 16)
    verify = _secret(settings.connect_instagram_verify_token, "instagram_verify_token_missing", 16)
    token = _secret(settings.connect_instagram_access_token, "instagram_access_token_missing", 20)
    if len({app_secret, verify, token}) != 3:
        raise ChannelConfigError("instagram_secrets_reused")
    cloud = [settings.connect_cloud_app_secret, settings.connect_cloud_access_token]
    if any(c is not None and c.get_secret_value() in (app_secret, token) for c in cloud):
        raise ChannelConfigError("instagram_secrets_reused")
    account = (settings.connect_instagram_account_id or "").strip()
    if not account:
        raise ChannelConfigError("instagram_account_missing")
    return InstagramAdapter(app_secret=app_secret.encode(), verify_token=verify, identity_key=identity_key,
                            accounts=[IgAccount(settings.connect_instagram_tenant, account, "homologation")],
                            transport=transport or HttpGraphTransport(stage="instagram_homologation"),
                            access_token=token, env=settings.env, clock=clock,
                            testers=_list(settings.connect_instagram_testers))


def build_webchat_homologation(settings, identity_key: bytes, *, clock=None):
    from .meta_channels import WebchatAdapter, WebchatSite
    key = _secret(settings.connect_webchat_session_key, "webchat_session_key_missing", 32).encode()
    if key == identity_key or (settings.connect_sim_secret is not None
                               and key == settings.connect_sim_secret.get_secret_value().encode()):
        raise ChannelConfigError("webchat_session_key_reused")
    origins = tuple(o.strip().rstrip("/") for o in settings.connect_webchat_origins.split(",") if o.strip())
    if not origins:
        raise ChannelConfigError("webchat_origins_missing")
    return WebchatAdapter(session_key=key, identity_key=identity_key,
                          sites=[WebchatSite(settings.connect_webchat_tenant, origins, "homologation")],
                          env=settings.env, clock=clock, testers=_list(settings.connect_webchat_invites))
