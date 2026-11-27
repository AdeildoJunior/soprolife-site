"""CONNECT-03-B — cliente HTTP oficial da Graph API (DESLIGADO por padrão).

Só é montado quando a etapa de ativação autorizada permite transporte real
(`activation.AUTHORIZED_UP_TO` ≥ `meta_test_number`) E a configuração pede
`M15_CONNECT_CLOUD_TRANSPORT=graph_http`. Neste build a etapa autorizada é
`simulated`, então este cliente não é usado fora dos testes — que o exercitam
com `httpx.MockTransport` (sem rede).

Garantias:

- destino fixo `https://graph.facebook.com`, caminho validado
  (`/vNN.0/<phone_number_id>/messages`), TLS verificado, sem redirecionamento,
  sem proxy do ambiente (`trust_env=False`) e sem retry automático (`retries=0`):
  quem decide repetir é o outbox, sabendo se o pedido saiu ou não;
- timeouts separados (conexão 3 s, escrita 5 s, leitura 10 s, pool 2 s);
- erro de CONEXÃO (o pedido não foi escrito) ⇒ `TransportNotSent` (pode
  tentar de novo); qualquer falha DEPOIS de começar a escrever (timeout de
  escrita/leitura, conexão caída, protocolo) ⇒ `TransportUncertain` (não se
  sabe se a Meta aceitou: decisão humana ou webhook);
- resposta limitada a 256 KiB; corpo maior ⇒ incerto;
- o token só existe no cabeçalho `Authorization` do pedido: nunca em URL,
  exceção, `repr`, log ou resposta. Exceções do httpx não são encadeadas
  (`from None`) para não carregar o pedido no traceback.
"""
from __future__ import annotations

import json
import re

from .cloud_api import GraphResponse, TransportNotSent, TransportUncertain

GRAPH_BASE = "https://graph.facebook.com"
MAX_RESPONSE = 256 * 1024
_PATH = re.compile(r"^/v[0-9]{2}\.0/[0-9]{1,40}/messages$")
USER_AGENT = "soprolife-connect/1"


class HttpGraphTransport:
    simulated = False

    def __init__(self, *, transport=None, connect: float = 3.0, write: float = 5.0, read: float = 10.0,
                 pool: float = 2.0):
        import httpx
        if not isinstance(transport, httpx.MockTransport):
            from app.config import get_settings
            from .activation import assert_stage
            assert_stage("meta_test_number", env=get_settings().env)
        self._httpx = httpx
        self.timeout = httpx.Timeout(connect=connect, write=write, read=read, pool=pool)
        self._client = httpx.Client(
            base_url=GRAPH_BASE, timeout=self.timeout, follow_redirects=False, trust_env=False, verify=True,
            transport=transport or httpx.HTTPTransport(retries=0, verify=True),
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )

    def __repr__(self) -> str:
        return "HttpGraphTransport(base=graph.facebook.com)"

    def close(self) -> None:
        self._client.close()

    def post_json(self, path: str, payload: dict, *, token: str, timeout=None) -> GraphResponse:
        httpx = self._httpx
        if not isinstance(path, str) or not _PATH.fullmatch(path):
            raise ValueError("graph_path_invalid")
        if not isinstance(token, str) or not token or not token.isascii() or not token.isprintable() or " " in token:
            raise TransportNotSent("graph_token_invalid")
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        try:
            with self._client.stream("POST", path, content=body, headers={
                    "Authorization": "Bearer " + token, "Content-Type": "application/json"}) as resp:
                raw = bytearray()
                for chunk in resp.iter_bytes():
                    raw.extend(chunk)
                    if len(raw) > MAX_RESPONSE:
                        raise TransportUncertain("graph_response_too_large")
                status, headers = resp.status_code, {"retry-after": resp.headers.get("retry-after", "")}
        except TransportUncertain:
            raise
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.UnsupportedProtocol):
            raise TransportNotSent("graph_connect_failed") from None       # nada foi escrito
        except httpx.HTTPError:
            raise TransportUncertain("graph_transport_error") from None    # pode ter chegado
        try:
            parsed = json.loads(bytes(raw)) if raw else None
        except (ValueError, UnicodeDecodeError, RecursionError):
            parsed = None
        return GraphResponse(status, parsed if isinstance(parsed, dict) else None,
                             {k: v for k, v in headers.items() if v})
