import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient

import barbershop_flow as flow
import main
import webhook_service


@pytest.fixture
def client(db, monkeypatch):
    sent = []
    monkeypatch.setattr(webhook_service, "send_message", lambda number, text, phone_number_id=None: sent.append((number, text)) or {"ok": True})
    monkeypatch.setattr(webhook_service, "_seen_ids", webhook_service.OrderedDict())
    monkeypatch.setattr(main, "META_APP_SECRET", "")
    monkeypatch.setattr(main, "META_VERIFY_TOKEN", "segredo123")
    c = TestClient(main.app)
    c.sent = sent
    return c


def text_payload(*texts, msg_id="wamid.1", sender="5531999999999"):
    messages = [
        {"from": sender, "id": f"{msg_id}-{i}", "type": "text", "text": {"body": t}}
        for i, t in enumerate(texts)
    ]
    return {"object": "whatsapp_business_account", "entry": [{"id": "1", "changes": [
        {"field": "messages", "value": {"metadata": {"phone_number_id": "123"}, "messages": messages}}]}]}


def sign(body: bytes, secret="s3cret"):
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


# ---------- rotas públicas ----------

def test_health(client):
    assert client.get("/health").json() == {"ok": True}


def test_debug_routes_off_by_default(client):
    assert client.get("/chat", params={"message": "oi"}).status_code == 404


# ---------- verificação do webhook ----------

def test_webhook_verification_ok(client):
    r = client.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "segredo123", "hub.challenge": "abc"})
    assert (r.status_code, r.text) == (200, "abc")


@pytest.mark.parametrize("params", [
    {"hub.mode": "subscribe", "hub.verify_token": "errado", "hub.challenge": "abc"},
    {"hub.mode": "subscribe", "hub.challenge": "abc"},
    {},
])
def test_webhook_verification_rejects(client, params):
    assert client.get("/webhook", params=params).status_code == 403


# ---------- recebimento de mensagens ----------

def test_incoming_message_is_answered(client):
    r = client.post("/webhook", json=text_payload("oi"))
    assert r.status_code == 200 and r.json()["processed"] is True
    assert client.sent and client.sent[0][0] == "5531999999999"
    assert "Escolha o serviço" in client.sent[0][1]


def test_response_does_not_leak_full_phone_number(client):
    body = client.post("/webhook", json=text_payload("oi")).json()
    assert "5531999999999" not in json.dumps(body)


def test_batched_messages_are_all_processed(client):
    client.post("/webhook", json=text_payload("oi", "barba", msg_id="batch"))
    assert len(client.sent) == 2


def test_duplicate_message_id_answered_once(client):
    payload = text_payload("oi")
    client.post("/webhook", json=payload)
    client.post("/webhook", json=payload)           # reenvio da Meta
    assert len(client.sent) == 1


def test_status_events_are_ignored(client):
    payload = {"object": "x", "entry": [{"changes": [{"value": {"statuses": [{"id": "1", "status": "read"}]}}]}]}
    r = client.post("/webhook", json=payload)
    assert r.status_code == 200 and r.json()["processed"] is False and not client.sent


def test_audio_gets_friendly_reply(client):
    payload = text_payload("x")
    payload["entry"][0]["changes"][0]["value"]["messages"] = [
        {"from": "5531999999999", "id": "wamid.audio", "type": "audio", "audio": {"id": "a"}}]
    client.post("/webhook", json=payload)
    assert "mensagens de texto" in client.sent[0][1]


@pytest.mark.parametrize("junk", [b"", b"nao-e-json", b"[1,2,3]", b'{"entry": "x"}', b'{"entry": [null, 5]}'])
def test_malformed_payloads_never_crash(client, junk):
    assert client.post("/webhook", content=junk).status_code == 200


def test_bot_crash_is_contained(client, monkeypatch):
    monkeypatch.setattr(webhook_service, "handle_message", lambda *a: 1 / 0)
    r = client.post("/webhook", json=text_payload("oi"))
    assert r.status_code == 200
    assert "Tive um problema" in client.sent[0][1]


def test_send_failure_is_reported_not_raised(client, monkeypatch):
    def boom(*a, **k):
        raise webhook_service.MetaApiError("token expirado")
    monkeypatch.setattr(webhook_service, "send_message", boom)
    r = client.post("/webhook", json=text_payload("oi"))
    assert r.status_code == 200 and "token expirado" in r.json()["messages"][0]["send_error"]


# ---------- assinatura da Meta ----------

def test_signature_required_when_secret_configured(client, monkeypatch):
    monkeypatch.setattr(main, "META_APP_SECRET", "s3cret")
    body = json.dumps(text_payload("oi")).encode()
    assert client.post("/webhook", content=body).status_code == 403
    assert client.post("/webhook", content=body, headers={"X-Hub-Signature-256": "sha256=deadbeef"}).status_code == 403
    assert not client.sent


def test_valid_signature_accepted(client, monkeypatch):
    monkeypatch.setattr(main, "META_APP_SECRET", "s3cret")
    body = json.dumps(text_payload("oi")).encode()
    r = client.post("/webhook", content=body, headers={"X-Hub-Signature-256": sign(body)})
    assert r.status_code == 200 and client.sent


# ---------- rotas administrativas ----------

def test_admin_routes_disabled_without_key(client, monkeypatch):
    monkeypatch.delenv("ADMIN_API_KEY", raising=False)
    r = client.post("/whatsapp/send-text", json={"number": "5531999999999", "text": "oi"})
    assert r.status_code == 503


def test_admin_routes_reject_wrong_key(client, monkeypatch):
    monkeypatch.setenv("ADMIN_API_KEY", "minha-chave")
    for headers in ({}, {"X-API-Key": "errada"}):
        r = client.post("/whatsapp/send-text", json={"number": "5531999999999", "text": "oi"}, headers=headers)
        assert r.status_code == 401
    assert client.get("/whatsapp/status").status_code == 401
    assert client.post("/whatsapp/connect/callback", json={"code": "x"}).status_code == 401


def test_admin_route_accepts_correct_key(client, monkeypatch):
    monkeypatch.setenv("ADMIN_API_KEY", "minha-chave")
    monkeypatch.setattr(main, "send_message", lambda number, text, phone_number_id=None: {"sent": number})
    r = client.post("/whatsapp/send-text", json={"number": "5531999999999", "text": "oi"},
                    headers={"X-API-Key": "minha-chave"})
    assert r.status_code == 200 and r.json() == {"sent": "5531999999999"}
