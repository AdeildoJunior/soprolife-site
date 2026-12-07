"""LIFE-SOPRANA-CLOSURE-01 — configuração de homologação de Instagram e chat: inerte e fail-closed."""
from __future__ import annotations

import httpx
import pytest
from pydantic import SecretStr

from app.config import Settings
from app.connect import meta_channels
from app.connect.adapters import AdapterError
from app.connect.channel_config import (ChannelConfigError, build_instagram_homologation,
                                        build_webchat_homologation)
from app.connect.graph_http import HttpGraphTransport
from app.connect.meta_channels import ChannelStageRefused
from tests.test_connect_persistence import KEY

IG = dict(connect_instagram_stage="homologation", connect_instagram_account_id="17841400000000001",
          connect_instagram_app_secret=SecretStr("a" * 32), connect_instagram_verify_token=SecretStr("v" * 32),
          connect_instagram_access_token=SecretStr("t" * 40), connect_instagram_testers=SecretStr("17841400000009001"))
WEB = dict(connect_webchat_stage="homologation", connect_webchat_origins="https://homolog.soprolife.com.br",
           connect_webchat_session_key=SecretStr("s" * 48), connect_webchat_invites=SecretStr("convite-a"))


def _mock():
    return HttpGraphTransport(transport=httpx.MockTransport(lambda r: httpx.Response(500)))


def test_code_lock_keeps_homologation_inert_even_with_full_config(monkeypatch):
    # Build congelado (6fbd5c8): a configuração completa não liga nada.
    monkeypatch.setitem(meta_channels.CHANNEL_AUTHORIZED_UP_TO, "instagram", "simulated")
    monkeypatch.setitem(meta_channels.CHANNEL_AUTHORIZED_UP_TO, "webchat", "simulated")
    s = Settings(**IG, **WEB)
    with pytest.raises(AdapterError) as e:
        build_instagram_homologation(s, KEY, transport=_mock())
    assert e.value.code == "channel_stage_not_authorized"
    with pytest.raises(ChannelStageRefused):
        HttpGraphTransport(stage="instagram_homologation")          # transporte real também recusa
    with pytest.raises(AdapterError) as e:
        build_webchat_homologation(s, KEY)
    assert e.value.code == "channel_stage_not_authorized"


def test_after_approved_stage_config_builds_and_refuses_bad_values(monkeypatch):
    monkeypatch.setitem(meta_channels.CHANNEL_AUTHORIZED_UP_TO, "instagram", "homologation")
    monkeypatch.setitem(meta_channels.CHANNEL_AUTHORIZED_UP_TO, "webchat", "homologation")
    ig = build_instagram_homologation(Settings(**IG), KEY, transport=_mock())
    assert ig.stage == "homologation" and list(ig.accounts) == ["17841400000000001"]
    web = build_webchat_homologation(Settings(**WEB), KEY)
    assert web.stage == "homologation"
    with pytest.raises(AdapterError):                                # convite obrigatório
        web.issue_session("web-soprolife", "https://homolog.soprolife.com.br")
    for bad, code in [({"connect_instagram_access_token": None}, "instagram_access_token_missing"),
                      ({"connect_instagram_verify_token": SecretStr("a" * 32)}, "instagram_secrets_reused"),
                      ({"connect_instagram_account_id": None}, "instagram_account_missing")]:
        with pytest.raises(ChannelConfigError) as e:
            build_instagram_homologation(Settings(**{**IG, **bad}), KEY, transport=_mock())
        assert e.value.code == code
    with pytest.raises(AdapterError):                                # 6 testadores: acima do teto
        build_instagram_homologation(Settings(**{**IG, "connect_instagram_testers": SecretStr(
            ",".join(f"1784140000000{i:04d}" for i in range(6)))}), KEY, transport=_mock())
    with pytest.raises(ChannelConfigError):
        build_webchat_homologation(Settings(**{**WEB, "connect_webchat_session_key": SecretStr(KEY.decode())}), KEY)
    with pytest.raises(AdapterError):                                # http fora do simulado
        build_webchat_homologation(Settings(**{**WEB, "connect_webchat_origins": "http://homolog.example"}), KEY)
    with pytest.raises(AdapterError) as e:                           # produção nunca
        build_webchat_homologation(Settings(**WEB).model_copy(update={"env": "prod"}), KEY)
    assert e.value.code == "channel_refused_in_prod"
