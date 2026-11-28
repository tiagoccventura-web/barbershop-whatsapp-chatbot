# meta_client.py
# Responsável por toda comunicação com a WhatsApp Cloud API (Meta)
#
# Documentação oficial:
# https://developers.facebook.com/docs/whatsapp/cloud-api

import config  # noqa: F401  (carrega o .env antes de ler as variáveis abaixo)
import json   # para converter dicionários Python em JSON
import os     # para ler variáveis de ambiente
from typing import Any
from urllib import error, request  # para fazer requisições HTTP sem bibliotecas externas
from urllib.parse import urlencode


# --- CONFIGURAÇÕES DA API ---

# Versão da Graph API usada pela Cloud API (ex: "v21.0")
META_GRAPH_API_VERSION = os.getenv("META_GRAPH_API_VERSION", "v21.0")

# Token de acesso (do WhatsApp Business App / System User) — NUNCA hardcode isso
META_ACCESS_TOKEN = os.getenv("META_ACCESS_TOKEN", "")

# ID do número de telefone (phone_number_id) configurado no WhatsApp Business
# Hoje é único (single-tenant). No futuro, cada barbearia terá o seu, resolvido
# dinamicamente (ver comentário em send_message).
META_PHONE_NUMBER_ID = os.getenv("META_PHONE_NUMBER_ID", "")

# ID da WhatsApp Business Account (WABA) — usado em fluxos de gerenciamento/onboarding
META_WABA_ID = os.getenv("META_WABA_ID", "")

# Token de verificação do webhook — você escolhe uma string qualquer e configura
# o MESMO valor no painel da Meta (App > WhatsApp > Configuration > Webhook)
META_VERIFY_TOKEN = os.getenv("META_VERIFY_TOKEN", "")

# App ID e App Secret do App da Meta (developers.facebook.com/apps)
# Necessários para o fluxo de Embedded Signup (conectar novos números/tenants)
META_APP_ID = os.getenv("META_APP_ID", "")
META_APP_SECRET = os.getenv("META_APP_SECRET", "")

# Configuration ID do Embedded Signup (criado no painel da Meta para o seu app)
META_CONFIG_ID = os.getenv("META_CONFIG_ID", "")

GRAPH_BASE_URL = f"https://graph.facebook.com/{META_GRAPH_API_VERSION}"


# --- CLASSE DE ERRO ---

class MetaApiError(RuntimeError):
    """
    Erro personalizado lançado quando a Graph API / Cloud API retorna um erro.
    Herda de RuntimeError para ser tratado como exceção de tempo de execução.
    """
    pass


# --- FUNÇÕES INTERNAS ---

def _headers() -> dict[str, str]:
    """
    Monta os headers HTTP necessários para autenticação na Cloud API.
    A Cloud API usa Bearer token (Authorization header).
    """
    if not META_ACCESS_TOKEN:
        raise MetaApiError(
            "META_ACCESS_TOKEN não configurado. Defina a variável de ambiente "
            "com o token de acesso do WhatsApp Business."
        )
    return {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {META_ACCESS_TOKEN}",
    }


def _request(method: str, url: str, payload: dict[str, Any] | None = None,
             headers: dict[str, str] | None = None) -> Any:
    """
    Função genérica para fazer requisições HTTP para a Graph API da Meta.
    method = "GET", "POST", "DELETE", etc.
    url = URL completa da requisição
    payload = dados a enviar no corpo da requisição (opcional)
    headers = headers customizados (opcional, usa _headers() por padrão)
    """
    body = None
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")

    req = request.Request(
        url,
        data=body,
        method=method,
        headers=headers if headers is not None else _headers(),
    )

    try:
        with request.urlopen(req, timeout=15) as response:
            raw = response.read().decode("utf-8")
            return json.loads(raw) if raw else {}

    except error.HTTPError as exc:
        # A Graph API retornou um erro HTTP (4xx, 5xx) — o corpo costuma trazer
        # um JSON com detalhes em "error.message" / "error.code"
        details = exc.read().decode("utf-8", errors="replace")
        raise MetaApiError(f"Meta Graph API retornou {exc.code}: {details}") from exc

    except error.URLError as exc:
        raise MetaApiError(f"Não foi possível conectar à Meta Graph API: {exc.reason}") from exc


# --- FUNÇÕES PÚBLICAS — MENSAGENS ---

def send_message(number: str, text: str, phone_number_id: str | None = None) -> Any:
    """
    Envia uma mensagem de texto para um número via WhatsApp Cloud API.
    number = número do destinatário em formato E.164 sem "+" (ex: "55XXXXXXXXXXX")
    text = texto da mensagem
    phone_number_id = de qual número da barbearia enviar (opcional).
                       Se não informado, usa META_PHONE_NUMBER_ID (padrão/único tenant).

    Nota multi-tenant: no futuro, cada barbearia terá seu próprio phone_number_id
    (e possivelmente seu próprio token). Esta função já aceita phone_number_id
    como parâmetro para que essa evolução não exija reescrever a assinatura.
    """
    if not number:
        raise ValueError("number is required")
    if not text:
        raise ValueError("text is required")

    phone_number_id = phone_number_id or META_PHONE_NUMBER_ID
    if not phone_number_id:
        raise ValueError("phone_number_id is required (defina META_PHONE_NUMBER_ID)")

    payload = {
        "messaging_product": "whatsapp",
        "to": number,
        "type": "text",
        "text": {"body": text},
    }

    url = f"{GRAPH_BASE_URL}/{phone_number_id}/messages"
    return _request("POST", url, payload)


def mark_as_read(message_id: str, phone_number_id: str | None = None) -> Any:
    """
    Marca uma mensagem recebida como lida (opcional, melhora a experiência do cliente
    mostrando o "visto" no WhatsApp). Chamada ao processar o webhook.
    """
    phone_number_id = phone_number_id or META_PHONE_NUMBER_ID
    if not phone_number_id:
        raise ValueError("phone_number_id is required")

    payload = {
        "messaging_product": "whatsapp",
        "status": "read",
        "message_id": message_id,
    }
    url = f"{GRAPH_BASE_URL}/{phone_number_id}/messages"
    return _request("POST", url, payload)


# --- FUNÇÕES PÚBLICAS — STATUS DA CONEXÃO ---

def phone_number_status(phone_number_id: str | None = None) -> Any:
    """
    Consulta o status do número no WhatsApp Business Retorna nome verificado, status de
    verificação do código e qualidade da conta.
    """
    phone_number_id = phone_number_id or META_PHONE_NUMBER_ID
    if not phone_number_id:
        raise ValueError("phone_number_id is required")

    url = (
        f"{GRAPH_BASE_URL}/{phone_number_id}"
        "?fields=verified_name,code_verification_status,quality_rating,display_phone_number"
    )
    return _request("GET", url)


# --- FUNÇÕES PÚBLICAS — CONEXÃO / ONBOARDING (Embedded Signup) ---
#
# A Cloud API não usa QR Code. O fluxo oficial da Meta para o
# lojista "conectar o WhatsApp dele" no seu SaaS é o EMBEDDED SIGNUP:
#
# 1. No frontend, você carrega o SDK JS da Meta e chama FB.login()
#    usando o META_CONFIG_ID (criado no painel da Meta para o seu app).
# 2. O dono da barbearia faz login com a conta Business dele e autoriza.
# 3. A Meta devolve um "code" de autorização via postMessage no frontend.
# 4. O frontend envia esse "code" para o seu backend (endpoint abaixo).
# 5. O backend troca o code por um access_token (via exchange_code_for_token).
# 6. Com esse token, você descobre o WABA ID e o phone_number_id do cliente
#    e os salva associados ao tenant (barbearia) — isso é o ponto onde,
#    futuramente, entra a tabela multi-tenant.
#
# Por ora (single-tenant), essas funções deixam o backend PRONTO para o
# frontend, mas a persistência por barbearia ainda não existe — ver TODO
# em whatsapp_connect_callback no main.py.

def embedded_signup_config() -> dict[str, str]:
    """
    Retorna as configurações públicas necessárias para o frontend inicializar
    o widget de Embedded Signup da Meta. Nada aqui é secreto.
    """
    return {
        "app_id": META_APP_ID,
        "config_id": META_CONFIG_ID,
        "graph_api_version": META_GRAPH_API_VERSION,
    }


def exchange_code_for_token(code: str) -> Any:
    """
    Troca o "code" de autorização (recebido do Embedded Signup no frontend)
    por um access_token de curta duração.
    Requer META_APP_ID e META_APP_SECRET configurados no backend.
    """
    if not code:
        raise ValueError("code is required")
    if not META_APP_ID or not META_APP_SECRET:
        raise MetaApiError("META_APP_ID e META_APP_SECRET precisam estar configurados")

    query = urlencode({"client_id": META_APP_ID, "client_secret": META_APP_SECRET, "code": code})
    url = f"{GRAPH_BASE_URL}/oauth/access_token?{query}"
    return _request("GET", url, headers={"Content-Type": "application/json"})


def debug_token(token: str) -> Any:
    """
    Consulta metadados de um token (validade, escopos, etc). Útil para checar
    se o token trocado no onboarding é válido antes de salvá-lo.
    """
    if not META_APP_ID or not META_APP_SECRET:
        raise MetaApiError("META_APP_ID e META_APP_SECRET precisam estar configurados")

    app_access_token = f"{META_APP_ID}|{META_APP_SECRET}"
    query = urlencode({"input_token": token, "access_token": app_access_token})
    url = f"{GRAPH_BASE_URL}/debug_token?{query}"
    return _request("GET", url, headers={"Content-Type": "application/json"})
