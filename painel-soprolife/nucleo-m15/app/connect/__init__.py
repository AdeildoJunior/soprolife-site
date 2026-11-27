"""SoproLife Connect — fundação omnichannel (CONNECT-01) + persistência (CONNECT-02-A).

Camadas (de fora para dentro):

    adapters.py   canal ⇄ contrato canônico (simulado; Meta bloqueado)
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

from pathlib import Path

from .adapters import MetaPendingAdapter, SimulatedAdapter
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


def build_simulation(sim_secret: bytes, identity_key: bytes, *, clock=None,
                     kb_path: Path = KB_FIXTURE, store=None, retention=None) -> ConnectEngine:
    sim = SimulatedAdapter(sim_secret, identity_key, clock=clock)
    kwargs = {"clock": clock} if clock else {}
    if store is not None:
        kwargs["store"] = store
    if retention is not None:
        kwargs["retention"] = retention
    return ConnectEngine(list(SIM_ACCOUNTS), {"simulated": sim, "meta_pending": MetaPendingAdapter()},
                         KnowledgeBase.from_file(kb_path), **kwargs)
