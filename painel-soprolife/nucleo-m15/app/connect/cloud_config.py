"""Configuração segregada do número de teste Meta e do número oficial 1775.

Tudo vem de `m15.env` (fora do Git), nunca de argv, banco, log ou tela:

    M15_CONNECT_CLOUD_TRANSPORT=graph_http          # padrão: simulated
    M15_CONNECT_WHATSAPP_CLOUD_STAGE=meta_test_number
    M15_CONNECT_CLOUD_TEST_TENANT=soprolife
    M15_CONNECT_CLOUD_TEST_WABA_ID=<dígitos>
    M15_CONNECT_CLOUD_TEST_PHONE_NUMBER_ID=<dígitos>
    M15_CONNECT_CLOUD_TEST_DISPLAY_PHONE=<E.164 sem +, número de TESTE da Meta>
    M15_CONNECT_CLOUD_APP_SECRET=<segredo do app>
    M15_CONNECT_CLOUD_VERIFY_TOKEN=<token de verificação do webhook>
    M15_CONNECT_CLOUD_ACCESS_TOKEN=<token de usuário do sistema>
    M15_CONNECT_CLOUD_TEST_RECIPIENTS=<até 5 telefones E.164 ou BSUIDs, vírgula>

Homologação assistida do número oficial (mesma conta da operação gradual):

    M15_CONNECT_WHATSAPP_CLOUD_STAGE=official_homologation_1775
    M15_CONNECT_CLOUD_PROD_WABA_ID=<dígitos>
    M15_CONNECT_CLOUD_PROD_PHONE_NUMBER_ID=<dígitos>
    M15_CONNECT_CLOUD_PROD_DISPLAY_PHONE=5521998901775   # exatamente este
    M15_CONNECT_CLOUD_OFFICIAL_TESTERS=<1 a 5 testadores autorizados, vírgula>

Regras:

- incompleto, fraco, repetido ou reaproveitado de outra integração ⇒ recusa
  (código de erro, nunca o valor);
- destinatários: 1 a 5 (limite do número de teste), únicos; fora da lista,
  entrada é descartada sem gravar e saída é recusada;
- as etapas reais dependem de `activation.AUTHORIZED_UP_TO` e continuam
  bloqueadas neste RC;
- `describe()` só expõe booleanos e contagens.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re

from .cloud_api import BSUID, E164, MAX_TEST_RECIPIENTS

_DIGITS = re.compile(r"^[0-9]{5,40}$")
TEST_STAGE = "meta_test_number"
OFFICIAL_STAGE = "official_homologation_1775"
# Único número empresarial do Connect (decisão de 07/12/2026). O 7192 não é etapa.
OFFICIAL_E164 = "5521998901775"


class CloudConfigError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class CloudTestConfig:
    tenant: str
    waba_id: str
    phone_number_id: str
    display_phone: str = field(repr=False)
    app_secret: bytes = field(repr=False)
    verify_token: str = field(repr=False)
    access_token: str = field(repr=False)
    recipients: frozenset[str] = field(repr=False)

    def __repr__(self) -> str:
        return (f"CloudTestConfig(tenant={self.tenant}, phone_number_id={self.phone_number_id}, "
                f"recipients={len(self.recipients)})")


def _secret(value) -> str | None:
    if value is None:
        return None
    raw = value.get_secret_value() if hasattr(value, "get_secret_value") else str(value)
    raw = raw.strip()
    return raw or None


def parse_recipients(spec: str | None) -> frozenset[str]:
    items = [x.strip().lstrip("+") for x in (spec or "").split(",") if x.strip()]
    if (not 1 <= len(items) <= MAX_TEST_RECIPIENTS or len(set(items)) != len(items)
            or any(not (E164.fullmatch(x) or BSUID.fullmatch(x)) for x in items)):
        raise CloudConfigError("cloud_test_recipients_invalid")
    return frozenset(items)


def cloud_test_config(settings) -> CloudTestConfig:
    return _number_config(settings, TEST_STAGE)


def official_config(settings) -> CloudTestConfig:
    return _number_config(settings, OFFICIAL_STAGE)


def _number_config(s, stage) -> CloudTestConfig:
    app_secret, verify, token = (_secret(s.connect_cloud_app_secret), _secret(s.connect_cloud_verify_token),
                                 _secret(s.connect_cloud_access_token))
    if stage == OFFICIAL_STAGE:
        ids = (s.connect_cloud_prod_waba_id, s.connect_cloud_prod_phone_number_id,
               _secret(s.connect_cloud_prod_display_phone))
        if ids[2] and ids[2].lstrip("+") != OFFICIAL_E164:
            raise CloudConfigError("cloud_official_number_mismatch")
        if ids[1] and ids[1] == s.connect_cloud_test_phone_number_id:
            raise CloudConfigError("cloud_official_number_not_independent")
        tenant, recipients = "soprolife", s.connect_cloud_official_testers
    else:
        ids = (s.connect_cloud_test_waba_id, s.connect_cloud_test_phone_number_id, s.connect_cloud_test_display_phone)
        tenant, recipients = s.connect_cloud_test_tenant, s.connect_cloud_test_recipients
    if not all((app_secret, verify, token, *ids)):
        raise CloudConfigError("cloud_test_config_incomplete")
    if not (_DIGITS.fullmatch(ids[0]) and _DIGITS.fullmatch(ids[1]) and E164.fullmatch(ids[2].lstrip("+"))):
        raise CloudConfigError("cloud_test_ids_invalid")
    if len(app_secret) < 32 or len(verify) < 24 or len(token) < 32 or any(ch.isspace() for ch in token):
        raise CloudConfigError("cloud_test_secret_weak")
    own = [app_secret, verify, token]
    others = [_secret(x) for x in (s.connect_sim_secret, s.connect_identity_key, s.connect_content_keys,
                                   s.whatsapp_app_secret, s.whatsapp_verify_token, s.whatsapp_identity_key)]
    others = [x for x in others if x]
    # Igual é sempre recusado; "contido" só conta para valores longos (≥ 24),
    # para não confundir um token de verificação curto com um segredo embutido.
    if len(set(own)) != 3 or any(o in own or (len(o) >= 24 and any(o in x for x in own)) for o in others):
        raise CloudConfigError("cloud_test_secret_reused")
    return CloudTestConfig(tenant, ids[0], ids[1], ids[2].lstrip("+"), app_secret.encode(),
                           verify, token, parse_recipients(_secret(recipients)))


def describe(settings) -> dict:
    """Para a tela de status: nunca valores, só se está configurado e quantos."""
    try:
        cfg = cloud_test_config(settings)
        problem, recipients = None, len(cfg.recipients)
    except CloudConfigError as exc:
        problem, recipients = exc.code, 0
    return {"transport": settings.connect_cloud_transport, "test_number_configured": problem is None,
            "test_config_problem": problem, "test_recipients": recipients}


def live_templates(settings):
    from .templates import FIXTURE, TemplateRegistry
    path = settings.connect_cloud_template_registry
    if path is None:
        return TemplateRegistry([])
    try:
        if not path.is_absolute() or path.resolve() == FIXTURE.resolve():
            raise ValueError
        return TemplateRegistry.from_file(path)
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        raise CloudConfigError("cloud_template_registry_invalid") from None


def build_cloud_real(settings, identity_key: bytes, *, clock=None, transport=None):
    """Adaptador da etapa real revisada, com uma única conta autorizada."""
    from .activation import assert_stage
    from .cloud_api import CloudApiAdapter, CloudNumber
    from .graph_http import HttpGraphTransport
    stage = settings.connect_whatsapp_cloud_stage
    if stage not in (TEST_STAGE, OFFICIAL_STAGE):
        raise CloudConfigError("cloud_transport_stage_mismatch")
    assert_stage(stage, env=settings.env)
    cfg = _number_config(settings, stage)
    if stage == OFFICIAL_STAGE:
        from .funnel_bridge import bridge_ready
        reason = bridge_ready(settings, cfg.waba_id, cfg.phone_number_id, cfg.tenant)
        if reason:
            raise CloudConfigError(reason)
    number = CloudNumber(cfg.tenant, cfg.waba_id, cfg.phone_number_id, cfg.display_phone, stage)
    return CloudApiAdapter(app_secret=cfg.app_secret, verify_token=cfg.verify_token, identity_key=identity_key,
                           numbers=[number], transport=transport or HttpGraphTransport(stage=stage),
                           access_token=cfg.access_token, env=settings.env, clock=clock,
                           allowed_recipients=cfg.recipients)
