"""Conexão com o PostgreSQL (por variáveis de ambiente) e consultas de catálogo.

Variáveis: PGHOST, PGPORT, PGDATABASE, PGUSER, PGPASSWORD, PGSSLMODE e,
opcionalmente, BARBERSHOP_ID (UUID da barbearia; sem ele usa a mais antiga).
"""

import os

import psycopg2

import config  # noqa: F401  (carrega o .env)


def get_conn():
    return psycopg2.connect(
        host=os.environ["PGHOST"],
        port=os.environ.get("PGPORT", "5432"),
        dbname=os.environ.get("PGDATABASE", "postgres"),
        user=os.environ["PGUSER"],
        password=os.environ["PGPASSWORD"],
        sslmode=os.environ.get("PGSSLMODE", "require"),
        connect_timeout=5,  # não deixa o bot travar se o banco não responder
    )


def barbershop_id():
    """UUID da barbearia atendida por esta instância (opcional)."""
    return os.environ.get("BARBERSHOP_ID")


def load_services(conn, shop_id=None):
    """Serviços ativos vindos do banco."""
    shop_id = shop_id or barbershop_id()
    with conn.cursor() as cur:
        if shop_id:
            cur.execute(
                "SELECT name, keywords, duration_minutes FROM services "
                "WHERE active AND barbershop_id = %s ORDER BY sort_order",
                (shop_id,),
            )
        else:
            cur.execute(
                "SELECT s.name, s.keywords, s.duration_minutes FROM services s "
                "JOIN barbershops b ON b.id = s.barbershop_id "
                "WHERE s.active ORDER BY b.created_at, s.sort_order"
            )
        return [{"name": r[0], "keywords": r[1], "duration": r[2]} for r in cur.fetchall()]


def load_barbers(conn, shop_id=None):
    """Barbeiros ativos vindos do banco."""
    shop_id = shop_id or barbershop_id()
    with conn.cursor() as cur:
        if shop_id:
            cur.execute(
                "SELECT name FROM barbers WHERE active AND barbershop_id = %s ORDER BY sort_order",
                (shop_id,),
            )
        else:
            cur.execute(
                "SELECT br.name FROM barbers br JOIN barbershops b ON b.id = br.barbershop_id "
                "WHERE br.active ORDER BY b.created_at, br.sort_order"
            )
        return [r[0] for r in cur.fetchall()]


def load_working_hours(conn, weekday, shop_id=None):
    """Faixas de horário do dia da semana (0=domingo ... 6=sábado)."""
    shop_id = shop_id or barbershop_id()
    with conn.cursor() as cur:
        if shop_id:
            cur.execute(
                "SELECT start_time, end_time, slot_minutes FROM working_hours "
                "WHERE weekday = %s AND barbershop_id = %s ORDER BY start_time",
                (weekday, shop_id),
            )
        else:
            cur.execute(
                "SELECT wh.start_time, wh.end_time, wh.slot_minutes FROM working_hours wh "
                "JOIN barbershops b ON b.id = wh.barbershop_id "
                "WHERE wh.weekday = %s ORDER BY b.created_at, wh.start_time",
                (weekday,),
            )
        return [{"start": r[0], "end": r[1], "slot": r[2]} for r in cur.fetchall()]
