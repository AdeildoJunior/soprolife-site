"""SoproLife Connect — fundação omnichannel (CONNECT-01) + persistência (CONNECT-02-A).

Camadas (de fora para dentro):

    adapters.py   canal ⇄ contrato canônico (simulado; Meta bloqueado)
    cloud_api.py  WhatsApp Cloud API oficial (CONNECT-03-A; transporte HTTP simulado)
    templates.py  modelos aprovados (fora da janela de 24 h)
    activation.py sequência de ativação Meta, fail-closed
    coexistence.py arquitetura do histórico de coexistência (nada importado)
    funnel_bridge.py ponte idempotente para o funil/CRM existentes
    contracts.py  eventos, mensagens, estados, identidade — sem dependências
    engine.py     caixa de entrada, idempotência, handoff, envio aprovado
    store.py      repositório com unidade de trabalho (memória | SQL)
    crypto.py     AES-256-GCM do conteúdo persistido, chaves versionadas
    maintenance.py expurgo, rotação de chave, reaplicação de eliminações
    soprana.py    triagem determinística + base de conhecimento aprovada
    directory.py  porta somente-leitura para pessoas/consentimentos existentes

Regras de negócio da SoproLife ficam em `directory.py` (quem é a pessoa,
pode ou não ser contatada) e na base de conhecimento; o resto é reutilizável
por outro tenant (ex.: Medicaralia) com outro diretório e outra base.
"""
from __future__ import annotations

import hashlib
import hmac
from pathlib import Path

from .adapters import MetaPendingAdapter, SimulatedAdapter
from .cloud_api import CloudApiAdapter, CloudNumber, SimulatedGraph
from .contracts import Channel, ChannelAccount
from .engine import ConnectEngine
from .soprana import KnowledgeBase

KB_FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "connect" / "knowledge-base.json"

# Contas SIMULADAS. Contas reais só entram após a ativação Meta (CONNECT-03),
# e nunca por configuração livre: cada conta é ligada a um único tenant.
SIM_ACCOUNTS = (
    ChannelAccount("soprolife", Channel.WHATSAPP, "sim-soprolife-wa", "simulated"),
    ChannelAccount("soprolife", Channel.INSTAGRAM, "sim-soprolife-ig", "simulated"),
    ChannelAccount("soprolife", Channel.WEBCHAT, "sim-soprolife-web", "simulated"),
    ChannelAccount("eeglife", Channel.WHATSAPP, "sim-eeglife-wa", "simulated"),
)
# CONNECT-03-A — números Cloud API FICTÍCIOS (IDs técnicos inventados; telefone
# de exibição na faixa não discável 55 21 0000-xxxx). Os números reais da
# sequência de ativação (teste Meta → homologação assistida 1775 → operação gradual 1775) nunca entram por aqui.
CLOUD_NUMBERS = (
    CloudNumber("soprolife", "200000000000001", "100000000000001", "552100000101"),
    CloudNumber("eeglife", "200000000000002", "100000000000002", "552100000201"),
)
CLOUD_ACCOUNTS = tuple(ChannelAccount(n.tenant, Channel.WHATSAPP, n.phone_number_id, "whatsapp_cloud")
                       for n in CLOUD_NUMBERS)


def _derive(secret: bytes, purpose: str) -> bytes:
    return hmac.new(secret, ("connect-cloud-sim\0" + purpose).encode(), hashlib.sha256).hexdigest().encode()


def build_cloud_simulation(sim_secret: bytes, identity_key: bytes, *, clock=None, stage: str = "simulated",
                           env: str = "dev") -> CloudApiAdapter:
    """Cloud API com o "Meta" simulado. Segredos DERIVADOS do segredo da simulação (nunca os reais)."""
    token = _derive(sim_secret, "access-token").decode()
    numbers = [CloudNumber(n.tenant, n.waba_id, n.phone_number_id, n.display_phone_number, stage)
               for n in CLOUD_NUMBERS]
    return CloudApiAdapter(app_secret=_derive(sim_secret, "app-secret"),
                           verify_token=_derive(sim_secret, "verify-token").decode(),
                           identity_key=identity_key, numbers=numbers, transport=SimulatedGraph(token),
                           access_token=token, env=env, clock=clock)


# PILOT-FINAL-01 — Instagram e chat do site com adaptador real (transporte simulado).
IG_ACCOUNTS = (("soprolife", "17840000000000101"), ("eeglife", "17840000000000201"))
WEB_SITES = (("soprolife", ("https://soprolife.com.br",)), ("eeglife", ("https://eeglife.com.br",)))


def build_channel_simulation(sim_secret: bytes, identity_key: bytes, *, clock=None, env: str = "dev",
                             demo_origins: tuple[str, ...] = ()):
    """Instagram + chat do site, etapa `simulated`, segredos DERIVADOS (nunca os reais)."""
    from .meta_channels import IgAccount, InstagramAdapter, SimulatedInstagramGraph, WebchatAdapter, WebchatSite
    token = _derive(sim_secret, "ig-access-token").decode()
    ig = InstagramAdapter(app_secret=_derive(sim_secret, "ig-app-secret"),
                          verify_token=_derive(sim_secret, "ig-verify-token").decode(), identity_key=identity_key,
                          accounts=[IgAccount(t, i) for t, i in IG_ACCOUNTS],
                          transport=SimulatedInstagramGraph(token), access_token=token, env=env, clock=clock)
    web = WebchatAdapter(session_key=_derive(sim_secret, "webchat-session"), identity_key=identity_key,
                         sites=[WebchatSite(t, o + (demo_origins if env != "prod" else ())) for t, o in WEB_SITES],
                         env=env, clock=clock)
    accounts = [ChannelAccount(a.tenant, Channel.INSTAGRAM, a.ig_id, "instagram_graph") for a in ig.accounts.values()]
    accounts += [ChannelAccount(s.tenant, Channel.WEBCHAT, s.account_id, "webchat") for s in web.sites.values()]
    return {"instagram_graph": ig, "webchat": web}, accounts


def build_simulation(sim_secret: bytes, identity_key: bytes, *, clock=None,
                     kb_path: Path = KB_FIXTURE, store=None, retention=None, cloud_stage: str = "simulated",
                     env: str = "dev", settings=None) -> ConnectEngine:
    sim = SimulatedAdapter(sim_secret, identity_key, clock=clock)
    cloud_accounts = list(CLOUD_ACCOUNTS)
    kwargs = {"clock": clock} if clock else {}
    if settings is not None and settings.connect_cloud_transport == "graph_http":
        from .cloud_config import build_cloud_real, live_templates
        cloud = build_cloud_real(settings, identity_key, clock=clock)
        kwargs["templates"] = live_templates(settings)
        cloud_accounts = [ChannelAccount(n.tenant, Channel.WHATSAPP, n.phone_number_id, "whatsapp_cloud")
                          for n in cloud.numbers.values()]
    else:
        cloud = build_cloud_simulation(sim_secret, identity_key, clock=clock, stage=cloud_stage, env=env)
    if store is not None:
        kwargs["store"] = store
    if retention is not None:
        kwargs["retention"] = retention
    demo = tuple(o.strip().rstrip("/") for o in (getattr(settings, "connect_webchat_demo_origins", "") or "").split(",")
                 if o.strip())
    channel_adapters, channel_accounts = build_channel_simulation(sim_secret, identity_key, clock=clock, env=env,
                                                                  demo_origins=demo)
    # CLOSURE-01 — homologação configurada substitui o canal simulado (fail-closed no construtor).
    if settings is not None and getattr(settings, "connect_instagram_stage", "simulated") != "simulated":
        from .channel_config import build_instagram_homologation
        ig = build_instagram_homologation(settings, identity_key, clock=clock)
        channel_adapters["instagram_graph"] = ig
        channel_accounts = [a for a in channel_accounts if a.channel != Channel.INSTAGRAM] + [
            ChannelAccount(a.tenant, Channel.INSTAGRAM, a.ig_id, "instagram_graph") for a in ig.accounts.values()]
    if settings is not None and getattr(settings, "connect_webchat_stage", "simulated") != "simulated":
        from .channel_config import build_webchat_homologation
        web = build_webchat_homologation(settings, identity_key, clock=clock)
        channel_adapters["webchat"] = web
        channel_accounts = [a for a in channel_accounts if a.channel != Channel.WEBCHAT] + [
            ChannelAccount(s.tenant, Channel.WEBCHAT, s.account_id, "webchat") for s in web.sites.values()]
    return ConnectEngine(list(SIM_ACCOUNTS) + cloud_accounts + channel_accounts,
                         {"simulated": sim, "whatsapp_cloud": cloud, "meta_pending": MetaPendingAdapter(),
                          **channel_adapters},
                         KnowledgeBase.from_file(kb_path), **kwargs)
