"""SoproLife Connect — cifra autenticada do conteúdo persistido (CONNECT-02-A).

Todo texto que pode conter conteúdo de terceiro (mensagem de entrada, resposta,
rascunho) e as preferências por contato são gravados cifrados com AES-256-GCM
no nível da aplicação. O banco, o dump e o backup só veem bytes opacos.

- Chaves versionadas (`v1`, `v2`...) vêm de `M15_CONNECT_CONTENT_KEYS`
  (`v1:<base64 de 32 bytes>,v2:...`), fora do Git e do banco. A versão ativa
  (`M15_CONNECT_CONTENT_KEY_ACTIVE`) cifra; as demais só decifram, para a
  rotação (`rotate`).
- Nonce aleatório de 96 bits por operação (nunca reaproveitado).
- Dados associados autenticados (AAD) = marca, classe do objeto e ID do
  objeto. Copiar o ciphertext de uma linha para outra, de outra marca ou de
  outra classe faz a verificação falhar: o conteúdo fica indisponível em vez
  de aparecer no lugar errado.
- Chave ausente, versão desconhecida ou tag inválida ⇒ `ContentUnavailable`.
  Quem lê trata como "conteúdo indisponível"; nunca devolve bytes crus.
- As chaves de conteúdo são independentes das chaves HMAC de identidade e de
  assinatura da simulação (validado em `keyring_from_settings`).
"""
from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
import os
import re

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

AAD_PREFIX = "connect.content.v1"
NONCE_LEN = 12
_VERSION = re.compile(r"^v[0-9]{1,4}$")
KINDS = frozenset({"message", "draft", "preference", "address", "history"})


class ContentUnavailable(Exception):
    """Conteúdo não pode ser decifrado. Nunca carrega bytes nem texto."""


class KeyringError(ValueError):
    """Configuração de chave inválida — mensagem sem material da chave."""


@dataclass(frozen=True)
class Sealed:
    key_version: str
    nonce: bytes
    ciphertext: bytes

    def __repr__(self) -> str:  # nunca vaza bytes em log/traceback
        return f"Sealed({self.key_version}, <{len(self.ciphertext)} bytes>)"


def _aad(tenant: str, kind: str, object_id: str) -> bytes:
    if kind not in KINDS:
        raise ValueError("connect_crypto_kind_invalid")
    return f"{AAD_PREFIX}|{tenant}|{kind}|{object_id}".encode()


class ContentCipher:
    def __init__(self, keys: dict[str, bytes], active: str):
        if not keys:
            raise KeyringError("connect_content_keys_missing")
        for version, key in keys.items():
            if not _VERSION.fullmatch(version):
                raise KeyringError("connect_content_key_version_invalid")
            if len(key) != 32:
                raise KeyringError("connect_content_key_must_be_256_bits")
        if active not in keys:
            raise KeyringError("connect_content_key_active_unknown")
        if len(set(keys.values())) != len(keys):
            raise KeyringError("connect_content_key_reused_across_versions")
        self._aead = {v: AESGCM(k) for v, k in keys.items()}
        self._raw = frozenset(keys.values())
        self.active = active

    def __repr__(self) -> str:
        return f"ContentCipher(active={self.active}, versions={sorted(self._aead)})"

    @property
    def versions(self) -> tuple[str, ...]:
        return tuple(sorted(self._aead))

    def uses_key(self, key: bytes) -> bool:
        return key in self._raw

    def seal(self, plaintext: str, *, tenant: str, kind: str, object_id: str) -> Sealed:
        nonce = os.urandom(NONCE_LEN)
        ct = self._aead[self.active].encrypt(nonce, plaintext.encode("utf-8"), _aad(tenant, kind, object_id))
        return Sealed(self.active, nonce, ct)

    def open(self, sealed: Sealed, *, tenant: str, kind: str, object_id: str) -> str:
        aead = self._aead.get(sealed.key_version)
        if aead is None or len(sealed.nonce) != NONCE_LEN:
            raise ContentUnavailable()
        try:
            return aead.decrypt(sealed.nonce, sealed.ciphertext, _aad(tenant, kind, object_id)).decode("utf-8")
        except (InvalidTag, UnicodeDecodeError, ValueError):
            raise ContentUnavailable() from None


def parse_keys(spec: str) -> dict[str, bytes]:
    keys: dict[str, bytes] = {}
    for part in (p.strip() for p in spec.split(",")):
        if not part:
            continue
        version, sep, encoded = part.partition(":")
        if not sep or version in keys:
            raise KeyringError("connect_content_keys_malformed")
        try:
            keys[version] = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            raise KeyringError("connect_content_keys_malformed") from None
    return keys


def keyring_from_settings(settings, *, other_secrets: tuple[bytes, ...] = ()) -> ContentCipher:
    spec = settings.connect_content_keys
    if spec is None:
        raise KeyringError("connect_content_keys_missing")
    keys = parse_keys(spec.get_secret_value())
    cipher = ContentCipher(keys, settings.connect_content_key_active or "")
    if any(cipher.uses_key(s) for s in other_secrets if s):
        raise KeyringError("connect_content_key_not_independent")
    return cipher


def generate_key_spec(version: str = "v1") -> str:
    """Utilitário para ambiente local/teste: nunca imprimir em log compartilhado."""
    return f"{version}:{base64.b64encode(AESGCM.generate_key(bit_length=256)).decode()}"
