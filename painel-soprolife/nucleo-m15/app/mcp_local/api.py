"""Cliente GET restrito ao M15 local; nunca chama banco nem serviço externo."""

from __future__ import annotations

import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class ApiError(RuntimeError):
    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status = status
        self.code = code


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def _validate_base_url(base_url: str) -> str:
    parts = urlsplit(base_url)
    try:
        parts.port
    except ValueError:
        raise ValueError("MCP M15 base URL has an invalid port") from None
    if (parts.scheme not in {"http", "https"} or parts.hostname not in {"127.0.0.1", "localhost", "::1"}
            or parts.username or parts.password or parts.query or parts.fragment):
        raise ValueError("MCP M15 base URL must be loopback HTTP(S)")
    path = parts.path.rstrip("/")
    if path and path != "/api/v1":
        raise ValueError("MCP M15 base URL path must be empty or /api/v1")
    return f"{parts.scheme}://{parts.netloc}{path or '/api/v1'}"


class M15ApiClient:
    """Read-only HTTP adapter; authorization is the current user's M15 bearer."""

    def __init__(self, base_url: str | None = None, token: str | None = None, *, opener=None):
        self.base_url = _validate_base_url(base_url or os.getenv(
            "MCP_M15_API_BASE_URL", "http://127.0.0.1:8015/api/v1"))
        self.token = token if token is not None else os.getenv("MCP_M15_API_BEARER_TOKEN")
        if self.token and any(char in self.token for char in "\r\n"):
            raise ValueError("invalid bearer token")
        self._opener = opener or build_opener(ProxyHandler({}), _NoRedirect()).open

    def get_json(self, path: str, params: dict[str, str] | None = None):
        if path not in {"/health", "/connect/metrics", "/connect/soprana/facts"}:
            raise ValueError("API path is not in the read-only allowlist")
        query = f"?{urlencode(params or {})}" if params else ""
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        request = Request(self.base_url + path + query, headers=headers, method="GET")
        try:
            with self._opener(request, timeout=5) as response:
                body = response.read(256 * 1024 + 1)
                if len(body) > 256 * 1024:
                    raise ApiError(502, "upstream_response_too_large")
                return json.loads(body)
        except HTTPError as exc:
            # Não repassar detalhe do upstream, que pode conter dados internos.
            raise ApiError(exc.code, "upstream_request_denied" if exc.code in (401, 403, 404) else
                           "upstream_request_failed") from None
        except (URLError, TimeoutError, json.JSONDecodeError):
            raise ApiError(503, "upstream_unavailable") from None
