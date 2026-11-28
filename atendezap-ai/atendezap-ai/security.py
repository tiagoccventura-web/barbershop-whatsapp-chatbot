"""Funções de segurança: assinatura do webhook da Meta e proteção das rotas administrativas."""

import hashlib
import hmac
import os

from fastapi import Header, HTTPException


def verify_meta_signature(raw_body: bytes, signature_header: str | None, app_secret: str) -> bool:
    """Confere o header X-Hub-Signature-256 que a Meta envia em cada POST do webhook.

    A Meta assina o corpo bruto com HMAC-SHA256 usando o App Secret. Sem essa
    checagem, qualquer pessoa que descubra a URL poderia forjar mensagens.
    """
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode(), raw_body, hashlib.sha256).hexdigest()
    received = signature_header.removeprefix("sha256=")
    return hmac.compare_digest(expected.encode(), received.encode())


def require_admin(x_api_key: str | None = Header(default=None)) -> None:
    """Dependência FastAPI para rotas que enviam mensagens ou mexem em credenciais.

    - Sem ADMIN_API_KEY configurada no servidor: as rotas ficam desativadas (503).
    - Com a chave configurada: o cliente precisa mandar o header `X-API-Key`.
    """
    expected = os.getenv("ADMIN_API_KEY", "")
    if not expected:
        raise HTTPException(status_code=503, detail="Rotas administrativas desativadas (ADMIN_API_KEY não configurada)")
    if not x_api_key or not hmac.compare_digest(x_api_key.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="API key inválida")
