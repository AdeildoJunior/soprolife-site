"""HTTP local para a mesa de testes. Sem rotas compartilhadas com o painel."""

from pathlib import Path
import secrets
from typing import Annotated, Literal

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from . import Lab
from ..adapters import AdapterError
from ..engine import ConnectError
from ..intelligence import IntelError

ASSETS = Path(__file__).with_name("web")
Tenant = Literal["soprolife", "eeglife"]
Token = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
COOKIE = "soprana_homologacao"


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class NewConversation(Input):
    tenant: Tenant
    channel: Literal["whatsapp", "instagram", "webchat"]
    outside: bool = False
    ambiguous: bool = False


class Turn(Input):
    id: Token
    action: Literal["patient", "assign", "operator", "resolve"]
    message: Annotated[str, Field(min_length=1, max_length=1000)] | None = None
    seconds: Annotated[int, Field(strict=True, ge=0, le=7200)] = 0

    @model_validator(mode="after")
    def check_message(self):
        if (self.action in ("patient", "operator")) != (self.message is not None):
            raise ValueError("mensagem_invalida")
        if self.message and any(0xD800 <= ord(ch) <= 0xDFFF for ch in self.message):
            raise ValueError("texto_invalido")
        return self


class Review(Input):
    tenant: Tenant
    id: Annotated[str, Field(pattern=r"^[a-f0-9-]{36}$")]
    reviewed: StrictBool

    @model_validator(mode="after")
    def attest_review(self):
        if not self.reviewed:
            raise ValueError("revisao_requerida")
        return self


def create_app(lab: Lab, port: int, *, public_origin: str | None = None, entry_key: str | None = None):
    """`public_origin` (https://<nó do tailnet>:<porta>) só existe atrás da borda TLS da demo;
    por ele o cookie só sai com a chave de entrada da execução (`/?k=`), nunca de graça."""
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    host = f"127.0.0.1:{port}"
    origins = {host: "http://" + host}
    if public_origin:
        if not (public_origin.startswith("https://") and entry_key and len(entry_key) >= 32):
            raise ValueError("origem publica exige https e chave de entrada")
        origins[public_origin.removeprefix("https://")] = public_origin
    access = secrets.token_urlsafe(32)

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        req_host = request.headers.get("host")
        if req_host not in origins:
            return JSONResponse({"detail": "host_local_requerido"}, status_code=403)
        origin = origins[req_host]
        if req_host != host and request.url.path == "/" and not secrets.compare_digest(
                request.query_params.get("k", "").encode(), entry_key.encode()):
            if not secrets.compare_digest(request.cookies.get(COOKIE, "").encode(), access.encode()):
                return JSONResponse({"detail": "chave_de_entrada_requerida"}, status_code=403)
        if request.url.path.startswith("/api/"):
            if (not secrets.compare_digest(request.cookies.get(COOKIE, "").encode(), access.encode())
                    or request.headers.get("x-soprana-lab") != "1"):
                return JSONResponse({"detail": "sessao_local_requerida"}, status_code=403)
            if request.method == "POST":
                if request.headers.get("origin") != origin:
                    return JSONResponse({"detail": "origem_local_requerida"}, status_code=403)
                length = request.headers.get("content-length", "")
                if not (length.isascii() and length.isdigit() and len(length) <= 5 and int(length) <= 10000):
                    return JSONResponse({"detail": "corpo_invalido"}, status_code=413)
        response = await call_next(request)
        response.headers.update({
            "Cache-Control": "no-store",
            "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
                                       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
        })
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_input(_, exc):
        return JSONResponse({"detail": "entrada_invalida"}, status_code=422)

    async def domain_error(_, exc):
        return JSONResponse({"detail": exc.code}, status_code=exc.status)

    for error in (ConnectError, AdapterError, IntelError):
        app.add_exception_handler(error, domain_error)

    @app.get("/")
    def home(request: Request):
        response = FileResponse(ASSETS / "index.html")
        # Cookie aleatório por execução, HttpOnly e SameSite Strict (Secure pela borda TLS).
        response.set_cookie(COOKIE, access, httponly=True, samesite="strict",
                            secure=request.headers.get("host") != host)
        return response

    @app.get("/lab.css")
    def stylesheet():
        return FileResponse(ASSETS / "lab.css", media_type="text/css")

    @app.get("/lab.js")
    def script():
        return FileResponse(ASSETS / "lab.js", media_type="text/javascript")

    @app.get("/api/knowledge")
    def knowledge(tenant: Tenant):
        return lab.knowledge(tenant)

    @app.post("/api/review")
    def review(data: Review):
        return lab.review(data.tenant, data.id)

    @app.post("/api/conversations")
    def new(data: NewConversation):
        return lab.new(data.tenant, data.channel, data.outside, data.ambiguous)

    @app.post("/api/turn")
    def turn(data: Turn):
        return lab.turn(data.id, data.action, data.message, data.seconds)

    return app
