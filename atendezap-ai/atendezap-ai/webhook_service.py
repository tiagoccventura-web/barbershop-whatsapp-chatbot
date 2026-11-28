# webhook_service.py
# Processa os webhooks da WhatsApp Cloud API (Meta): extrai as mensagens do
# envelope "entry -> changes -> value -> messages", chama o fluxo do bot e
# envia a resposta de volta.

import logging
import threading
from collections import OrderedDict
from typing import Any, Iterator

from barbershop_flow import handle_message
from meta_client import META_PHONE_NUMBER_ID, MetaApiError, send_message

log = logging.getLogger(__name__)

# Tipos que o cliente pode mandar e que o bot não entende (responde com um aviso).
UNSUPPORTED_MEDIA_TYPES = {"image", "audio", "video", "document", "sticker", "location", "contacts"}
UNSUPPORTED_REPLY = "Por aqui eu só consigo ler mensagens de texto 😅 Envie *oi* para começar o agendamento."
ERROR_REPLY = "Tive um problema para processar sua mensagem. Tente de novo em instantes, por favor. 💈"

# A Meta reenvia o webhook se a resposta demorar; guardamos os últimos IDs para
# não responder duas vezes à mesma mensagem.
_MAX_SEEN_IDS = 2000
_seen_ids: "OrderedDict[str, None]" = OrderedDict()
_seen_lock = threading.Lock()


def get_path(source: Any, *path: str) -> Any:
    """Navega em dicionários aninhados; devolve None se alguma chave não existir."""
    current = source
    for key in path:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def clean_number(value: Any) -> str | None:
    """Mantém só os dígitos do número (a Cloud API já entrega algo como '5531...')."""
    if not value:
        return None
    number = "".join(ch for ch in str(value) if ch.isdigit())
    return number or None


def mask_number(number: str) -> str:
    """Esconde o número nos logs (LGPD): '5531999999999' → '*********9999'."""
    return "*" * max(len(number) - 4, 0) + number[-4:]


def extract_text_from_message(message: dict[str, Any]) -> str | None:
    """Texto de uma mensagem: texto simples, resposta de botão ou de lista interativa."""
    msg_type = message.get("type")
    if msg_type == "text":
        return get_path(message, "text", "body")
    if msg_type == "button":
        return get_path(message, "button", "text")
    if msg_type == "interactive":
        interactive = message.get("interactive") or {}
        kind = interactive.get("type")
        if kind == "button_reply":
            return get_path(interactive, "button_reply", "title")
        if kind == "list_reply":
            return get_path(interactive, "list_reply", "title")
    return None


def iter_incoming_messages(payload: Any) -> Iterator[tuple[dict[str, Any], str]]:
    """Percorre TODAS as mensagens do payload (a Meta pode agrupar várias num único POST).

    Gera tuplas (mensagem, phone_number_id). Eventos de status (enviado/lido) não
    têm "messages" e são ignorados naturalmente.
    """
    if not isinstance(payload, dict):
        return
    for entry in payload.get("entry") or []:
        if not isinstance(entry, dict):
            continue
        for change in entry.get("changes") or []:
            value = change.get("value") if isinstance(change, dict) else None
            if not isinstance(value, dict):
                continue
            phone_number_id = get_path(value, "metadata", "phone_number_id") or META_PHONE_NUMBER_ID
            for message in value.get("messages") or []:
                if isinstance(message, dict):
                    yield message, str(phone_number_id or "")


def extract_webhook_message(payload: dict[str, Any]) -> dict[str, str] | None:
    """Primeira mensagem de texto válida do payload (mantida por compatibilidade)."""
    for message, phone_number_id in iter_incoming_messages(payload):
        text = extract_text_from_message(message)
        number = clean_number(message.get("from"))
        if text and number:
            return {
                "number": number,
                "message": str(text),
                "message_id": str(message.get("id") or ""),
                "phone_number_id": phone_number_id,
            }
    return None


def _already_processed(message_id: str) -> bool:
    if not message_id:
        return False
    with _seen_lock:
        if message_id in _seen_ids:
            return True
        _seen_ids[message_id] = None
        while len(_seen_ids) > _MAX_SEEN_IDS:
            _seen_ids.popitem(last=False)
    return False


def handle_webhook_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Processa um webhook da Meta. Nunca lança exceção: a Meta precisa receber 200 rápido.

    Erros de envio ficam registrados em "send_error" no retorno e nos logs.
    """
    results: list[dict[str, Any]] = []

    for message, phone_number_id in iter_incoming_messages(payload):
        number = clean_number(message.get("from"))
        if not number:
            continue
        if _already_processed(str(message.get("id") or "")):
            log.info("Mensagem duplicada ignorada | %s", mask_number(number))
            continue

        text = extract_text_from_message(message)
        if text:
            try:
                reply = handle_message(number, str(text))
            except Exception:
                log.exception("Erro no fluxo do bot | %s", mask_number(number))
                reply = ERROR_REPLY
        elif message.get("type") in UNSUPPORTED_MEDIA_TYPES:
            reply = UNSUPPORTED_REPLY
        else:
            continue  # reações, mensagens de sistema etc.

        log.info("Mensagem processada | %s | tipo=%s", mask_number(number), message.get("type"))

        item: dict[str, Any] = {"number": mask_number(number), "response": reply}
        try:
            send_message(number, reply, phone_number_id=phone_number_id or None)
        except (MetaApiError, ValueError) as exc:
            log.error("Erro ao enviar resposta | %s | %s", mask_number(number), exc)
            item["send_error"] = str(exc)
        results.append(item)

    return {"ok": True, "processed": bool(results), "messages": results}
