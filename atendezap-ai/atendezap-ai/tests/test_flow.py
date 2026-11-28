from datetime import datetime, timedelta

import pytest

import barbershop_flow as flow
from barbershop_flow import detect_service, handle_message, normalize_time


def future_date(days=2):
    return (datetime.now(flow.TZ) + timedelta(days=days)).strftime("%d/%m/%Y")


def chat(user, *messages):
    reply = None
    for m in messages:
        reply = handle_message(user, m)
    return reply


# ---------- normalize_time ----------

@pytest.mark.parametrize("text,expected", [
    ("14h", "14:00"), ("14H", "14:00"), ("9h", "09:00"), ("14h30", "14:30"),
    ("14:00", "14:00"), ("14.00", "14:00"), ("1400", "14:00"), ("900", "09:00"),
    ("9", "09:00"), ("às 14", "14:00"), ("as 14h", "14:00"),
    ("25h", None), ("14:75", None), ("abc", None), ("", None),
])
def test_normalize_time(text, expected):
    assert normalize_time(text) == expected


# ---------- detect_service ----------

@pytest.mark.parametrize("text,expected", [
    ("4", "4"), ("corte", "1"), ("quero cortar o cabelo", "1"),
    ("cabelo e barba", "4"),            # a própria saudação do bot sugere esse texto
    ("barba e cabelo", "4"),
    ("cabelo e sobrancelha", "5"),
    ("barba e sobrancelha", "6"),
    ("quero tudo", "7"), ("combo completo", "7"),
    ("sobrancelhas", "3"), ("sombrancelha", "3"),
    ("tudo bem?", None),                # "tudo bem" não é "combo completo"
    ("blablabla", None),
])
def test_detect_service(text, expected):
    assert detect_service(text) == expected


# ---------- fluxo feliz ----------

def test_full_flow_saves_appointment(db):
    d = future_date()
    assert "Escolha o serviço" in chat("u1", "oi")
    assert "Corte + Barba" in chat("u1", "cabelo e barba")
    assert "Qual data" in chat("u1", "joão")
    assert "14:00" in chat("u1", d)
    summary = chat("u1", "14h")
    assert "Confira seu agendamento" in summary and "João" in summary
    assert "Agendamento confirmado" in chat("u1", "sim")
    assert db["saved"] == [("u1", "Corte + Barba", "Joao", d, "14:00")]
    assert "u1" not in flow.sessions


def test_cancel_at_confirmation(db):
    chat("u1", "oi", "barba", "pedro", future_date(), "10:00")
    assert "cancelado" in chat("u1", "não")
    assert db["saved"] == []


def test_global_cancel_command(db):
    chat("u1", "oi", "barba")
    assert "cancelado" in chat("u1", "cancelar")
    assert "u1" not in flow.sessions


@pytest.mark.parametrize("greeting", ["oi", "Oi!", "bom dia", "Oi, boa tarde!", "/start", "menu"])
def test_greetings_restart(db, greeting):
    chat("u1", "oi", "barba")
    assert "Escolha o serviço" in handle_message("u1", greeting)


# ---------- disponibilidade ----------

def test_booked_slot_is_hidden_and_rejected(db):
    d = future_date()
    db["booked"][d] = {"Gustavo": {"14:00"}}
    reply = chat("u1", "oi", "corte", "gustavo", d)
    assert "14:00" not in reply and "15:00" in reply
    assert "não está disponível" in handle_message("u1", "14:00")


def test_no_preference_assigns_first_free_barber(db):
    d = future_date()
    db["booked"][d] = {"Gustavo": {"14:00"}}          # Gustavo ocupado às 14h
    chat("u1", "oi", "corte", "sem preferência", d, "14:00")
    chat("u1", "sim")
    assert db["saved"][0][2] == "Joao"                  # caiu no próximo livre


def test_no_preference_slot_unavailable_only_if_everyone_busy(db):
    d = future_date()
    db["booked"][d] = {b: {"14:00"} for b in flow.REAL_BARBERS}
    reply = chat("u1", "oi", "corte", "tanto faz", d)
    assert "14:00" not in reply


def test_slot_taken_between_choice_and_confirm(db):
    d = future_date()
    chat("u1", "oi", "corte", "pedro", d, "15:00")
    db["booked"].setdefault(d, {}).setdefault("Pedro", set()).add("15:00")   # outro cliente chegou antes
    reply = handle_message("u1", "sim")
    assert "acabou de ser ocupado" in reply
    assert db["saved"] == []
    assert flow.sessions["u1"]["step"] == "time"


# ---------- datas ----------

@pytest.mark.parametrize("bad", ["ontem", "31/02/2099", "99/99/2026", "2026-13-40"])
def test_invalid_dates_rejected(db, bad):
    chat("u1", "oi", "corte", "pedro")
    assert "inválida" in handle_message("u1", bad)


def test_past_date_rejected(db):
    chat("u1", "oi", "corte", "pedro")
    assert "já passou" in handle_message("u1", "01/01/2020")


def test_too_far_date_rejected(db):
    chat("u1", "oi", "corte", "pedro")
    assert "dias à frente" in handle_message("u1", future_date(days=400))


def test_two_digit_year_and_dash_separator(db):
    d = datetime.now(flow.TZ) + timedelta(days=3)
    chat("u1", "oi", "corte", "pedro")
    assert "Horários disponíveis" in handle_message("u1", d.strftime("%d-%m-%y"))


# ---------- banco fora do ar ----------

def test_db_down_on_date_step_tells_customer_and_keeps_step(db):
    chat("u1", "oi", "corte", "pedro")
    db["down"] = True
    assert "fora do ar" in handle_message("u1", future_date())
    assert flow.sessions["u1"]["step"] == "date"


def test_db_down_on_confirm_never_claims_success_and_allows_retry(db):
    chat("u1", "oi", "corte", "pedro", future_date(), "10:00")
    db["down"] = True
    reply = handle_message("u1", "sim")
    assert "NÃO foi confirmado" in reply and "confirmado!" not in reply
    assert db["saved"] == []
    db["down"] = False                                   # banco voltou
    assert "Agendamento confirmado" in handle_message("u1", "sim")
    assert len(db["saved"]) == 1


# ---------- sessões ----------

def test_expired_session_is_discarded(db):
    chat("u1", "oi", "corte")                            # parou na etapa do barbeiro
    flow.sessions["u1"]["updated"] -= flow.SESSION_TTL_SECONDS + 1
    assert "Não entendi o serviço" in handle_message("u1", "joão")


def test_empty_message(db):
    assert "vazia" in handle_message("u1", "   ")
