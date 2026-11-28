# main.py
# Servidor FastAPI do AtendeZap AI: rotas públicas (health, webhook da Meta)
# e rotas administrativas protegidas por API key.

import hmac
import json
import logging
import os
from typing import Any

import config  # noqa: F401  (carrega o .env)
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from barbershop_flow import handle_message, start_session
from meta_client import (
    META_APP_SECRET,
    META_PHONE_NUMBER_ID,
    META_VERIFY_TOKEN,
    MetaApiError,
    embedded_signup_config,
    exchange_code_for_token,
    phone_number_status,
    send_message,
)
from security import require_admin, verify_meta_signature
from webhook_service import extract_webhook_message, handle_webhook_payload

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("atendezap")

if not META_APP_SECRET:
    log.warning(
        "META_APP_SECRET não configurado: a assinatura do webhook NÃO está sendo validada. "
        "Configure-o em produção."
    )

app = FastAPI(title="AtendeZap AI")

# Origens permitidas para o painel (ex.: "https://meu-painel.exemplo.com,https://outro.com").
# Sem a variável, libera todas — ok porque as rotas sensíveis exigem API key.
_origins = [o.strip() for o in os.getenv("ALLOWED_ORIGINS", "*").split(",") if o.strip()]
app.add_middleware(CORSMiddleware, allow_origins=_origins, allow_methods=["*"], allow_headers=["*"])


# --- MODELOS ---

class SendTextInput(BaseModel):
    number: str
    text: str
    phone_number_id: str | None = None   # opcional: de qual número enviar (multi-tenant futuro)


class ConnectCallbackInput(BaseModel):
    code: str   # "code" devolvido pelo Embedded Signup da Meta no frontend


# --- ROTAS PÚBLICAS ---

@app.get("/")
def root():
    return {
        "app": "AtendeZap AI",
        "channel": "whatsapp_cloud_api",
        "phone_number_id": META_PHONE_NUMBER_ID or None,
        "docs": "/docs",
    }


@app.get("/health")
def health():
    return {"ok": True}


# --- ROTAS DE TESTE (desligadas por padrão) ---
# Ative com DEBUG_ROUTES=1 apenas em ambiente local para conversar com o bot pelo navegador.

if os.getenv("DEBUG_ROUTES", "").lower() in {"1", "true", "yes"}:

    @app.get("/start")
    def start(user_id: str = "local"):
        return {"response": start_session(user_id)}

    @app.get("/chat")
    def chat(message: str, user_id: str = "local"):
        return {"response": handle_message(user_id, message)}


# --- WEBHOOK DA META ---
# A mesma URL atende dois comportamentos:
#   GET  -> verificação de propriedade (feita pela Meta ao cadastrar o webhook)
#   POST -> eventos reais (mensagens recebidas, status de entrega...)

@app.get("/webhook")
def verify_webhook(
    hub_mode: str | None = Query(default=None, alias="hub.mode"),
    hub_challenge: str | None = Query(default=None, alias="hub.challenge"),
    hub_verify_token: str | None = Query(default=None, alias="hub.verify_token"),
):
    if not META_VERIFY_TOKEN:
        raise HTTPException(status_code=500, detail="META_VERIFY_TOKEN não configurado no servidor")

    token_ok = hub_verify_token is not None and hmac.compare_digest(
        hub_verify_token.encode(), META_VERIFY_TOKEN.encode()
    )
    if hub_mode == "subscribe" and token_ok:
        return PlainTextResponse(content=hub_challenge or "")
    raise HTTPException(status_code=403, detail="Verificação de webhook falhou")


@app.post("/webhook")
async def webhook(request: Request):
    """Recebe os eventos da WhatsApp Cloud API.

    1. Valida a assinatura X-Hub-Signature-256 (quando META_APP_SECRET está configurado)
    2. Processa as mensagens em thread separada (o bot usa I/O bloqueante: banco e HTTP)
    3. Responde 200 sempre que a assinatura é válida, para a Meta não reenviar o evento
    """
    raw_body = await request.body()

    if META_APP_SECRET and not verify_meta_signature(
        raw_body, request.headers.get("X-Hub-Signature-256"), META_APP_SECRET
    ):
        raise HTTPException(status_code=403, detail="Assinatura inválida")

    try:
        payload = json.loads(raw_body or b"{}")
    except ValueError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {"body": payload}

    return await run_in_threadpool(handle_webhook_payload, payload)


# --- ROTAS ADMINISTRATIVAS (exigem o header X-API-Key = ADMIN_API_KEY) ---

@app.post("/whatsapp/send-text", dependencies=[Depends(require_admin)])
def whatsapp_send_text(input_data: SendTextInput):
    """Envia uma mensagem manual pela Cloud API (testes ou uso do dono da barbearia)."""
    try:
        return send_message(input_data.number, input_data.text, phone_number_id=input_data.phone_number_id)
    except (MetaApiError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/whatsapp/status", dependencies=[Depends(require_admin)])
def whatsapp_status(phone_number_id: str | None = None):
    """Status do número no WhatsApp Business (nome verificado, qualidade da conta)."""
    try:
        return phone_number_status(phone_number_id)
    except (MetaApiError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/whatsapp/connect/config")
def whatsapp_connect_config():
    """Configuração pública (app_id, config_id) para o botão "Conectar WhatsApp" do frontend."""
    config_data = embedded_signup_config()
    if not config_data["app_id"] or not config_data["config_id"]:
        raise HTTPException(
            status_code=500,
            detail="META_APP_ID e/ou META_CONFIG_ID não configurados no servidor.",
        )
    return config_data


@app.post("/whatsapp/connect/callback", dependencies=[Depends(require_admin)])
def whatsapp_connect_callback(input_data: ConnectCallbackInput):
    """Troca o "code" do Embedded Signup por um access_token.

    TODO (multi-tenant): salvar token + phone_number_id por barbearia no banco.
    """
    try:
        return exchange_code_for_token(input_data.code)
    except (MetaApiError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# --- AUXILIAR ---

def extract_incoming_text(payload: dict[str, Any]) -> dict[str, str] | None:
    """Extrai número e mensagem de um payload da Meta (útil para processar payloads manualmente)."""
    extracted = extract_webhook_message(payload)
    if not extracted:
        return None
    return {"number": extracted["number"], "message": extracted["message"]}
