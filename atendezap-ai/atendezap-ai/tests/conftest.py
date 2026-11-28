import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

import barbershop_flow as flow


@pytest.fixture
def db(monkeypatch):
    """Banco falso em memória: permite simular horários ocupados e banco fora do ar."""
    store = {"booked": {}, "saved": [], "down": False}

    def fetch(date_str):
        if store["down"]:
            raise flow.DatabaseUnavailable("down")
        return {k: set(v) for k, v in store["booked"].get(date_str, {}).items()}

    def insert(numero, servico, profissional, data, horario):
        if store["down"]:
            raise flow.DatabaseUnavailable("down")
        if horario in store["booked"].get(data, {}).get(profissional, set()):
            raise flow.SlotTaken()
        store["saved"].append((numero, servico, profissional, data, horario))
        store["booked"].setdefault(data, {}).setdefault(profissional, set()).add(horario)

    monkeypatch.setattr(flow, "_fetch_booked", fetch)
    monkeypatch.setattr(flow, "_insert_appointment", insert)
    flow.sessions.clear()
    yield store
    flow.sessions.clear()
