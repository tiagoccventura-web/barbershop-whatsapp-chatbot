# barbershop_flow.py
# Fluxo de conversa de agendamento: serviço → barbeiro → data → horário → confirmação
#
# A lógica de conversa (handle_message) não depende de WhatsApp nem de HTTP:
# recebe (user_id, texto) e devolve o texto da resposta. O acesso ao banco fica
# isolado em _fetch_booked / _insert_appointment, o que facilita testar.

import logging
import os
import re
import time
import unicodedata
from datetime import date, datetime, timedelta, timezone

import psycopg2
import psycopg2.errors

from db import get_conn

try:
    from zoneinfo import ZoneInfo

    TZ = ZoneInfo(os.getenv("BARBERSHOP_TZ", "America/Sao_Paulo"))
except Exception:  # tzdata ausente (comum no Windows) → UTC-3 fixo
    TZ = timezone(timedelta(hours=-3))

log = logging.getLogger(__name__)

BARBERSHOP_NAME = os.getenv("BARBERSHOP_NAME", "Barbearia Cabral")
SESSION_TTL_SECONDS = 30 * 60   # conversa abandonada por 30 min é descartada
MAX_DAYS_AHEAD = 60             # não aceita agendamento além de 60 dias


# --- ERROS DE DOMÍNIO ---

class DatabaseUnavailable(RuntimeError):
    """Banco fora do ar / mal configurado. O bot avisa o cliente em vez de fingir que deu certo."""


class SlotTaken(RuntimeError):
    """O horário foi ocupado por outra pessoa entre a escolha e a confirmação."""


# --- CATÁLOGO (serviços, barbeiros, horários) ---

SERVICES = {
    "1": "Corte de cabelo",
    "2": "Barba",
    "3": "Sobrancelha",
    "4": "Corte + Barba",
    "5": "Corte + Sobrancelha",
    "6": "Barba + Sobrancelha",
    "7": "Corte + Barba + Sobrancelha",
}

# Palavras-chave já normalizadas (minúsculas, sem acento). A busca usa fronteira
# de palavra e prioriza a expressão mais longa ("corte e barba" vence "corte").
SERVICE_KEYWORDS = {
    # Corte + barba
    "corte e barba": "4", "corte barba": "4", "corte + barba": "4",
    "barba e corte": "4", "cabelo e barba": "4", "cabelo + barba": "4",
    "barba e cabelo": "4", "corte de cabelo e barba": "4",
    "cortar cabelo e barba": "4", "barba e corte de cabelo": "4",
    # Corte + sobrancelha
    "corte e sobrancelha": "5", "corte sobrancelha": "5", "corte + sobrancelha": "5",
    "sobrancelha e corte": "5", "cabelo e sobrancelha": "5", "cabelo + sobrancelha": "5",
    "sobrancelha e cabelo": "5", "corte de cabelo e sobrancelha": "5",
    "sobrancelha e corte de cabelo": "5",
    # Barba + sobrancelha
    "barba e sobrancelha": "6", "barba sobrancelha": "6", "barba + sobrancelha": "6",
    "sobrancelha e barba": "6",
    # Completo
    "pacote completo": "7", "combo completo": "7", "completo": "7", "combo": "7", "tudo": "7",
    # Individuais
    "corte": "1", "cabelo": "1", "barba": "2", "sobrancelha": "3", "sobrancelhas": "3",
    # Erros comuns de digitação
    "sombrancelha": "3", "sobracelha": "3", "sombancelha": "3",
}

NO_PREFERENCE = "Sem preferencia"
REAL_BARBERS = ["Gustavo", "Joao", "Pedro"]   # "Joao" sem acento = valor já gravado no banco

BARBERS = {
    "1": "Gustavo", "2": "Joao", "3": "Pedro", "4": NO_PREFERENCE,
    "gustavo": "Gustavo", "joao": "Joao", "pedro": "Pedro",
    "sem preferencia": NO_PREFERENCE, "qualquer": NO_PREFERENCE,
    "qualquer um": NO_PREFERENCE, "tanto faz": NO_PREFERENCE, "nenhum": NO_PREFERENCE,
}

AVAILABLE_TIMES = ["09:00", "10:00", "11:00", "14:00", "15:00", "16:00", "17:00"]

SERVICE_MENU = (
    "✂️ Escolha o serviço:\n\n"
    "1 - Corte de cabelo\n"
    "2 - Barba\n"
    "3 - Sobrancelha\n"
    "4 - Corte + Barba\n"
    "5 - Corte + Sobrancelha\n"
    "6 - Barba + Sobrancelha\n"
    "7 - Corte + Barba + Sobrancelha (combo completo)\n\n"
    "Pode responder com o número ou o nome do serviço."
)

BARBER_MENU = (
    "💈 Agora escolha o profissional:\n\n"
    "1 - Gustavo\n"
    "2 - João\n"
    "3 - Pedro\n"
    "4 - Sem preferência"
)

DISPLAY_NAME = {"Joao": "João", NO_PREFERENCE: "Sem preferência"}

DB_DOWN_MESSAGE = (
    "⚠️ Nossa agenda está fora do ar neste momento. "
    "Tente novamente em alguns minutos, por favor. 💈"
)

GREETING_WORDS = {
    "oi", "ola", "opa", "eai", "e", "ai", "bom", "dia", "boa", "tarde", "noite",
    "menu", "start", "inicio", "iniciar",
}
CANCEL_WORDS = {"cancelar", "cancela", "sair"}
YES_WORDS = {"sim", "s", "confirmar", "confirmo", "ok", "pode", "bora", "claro"}
NO_WORDS = {"nao", "n", "nope"} | CANCEL_WORDS


# --- SESSÕES (em memória, com expiração) ---
# Chave = número do cliente. Limitação conhecida: se o servidor reiniciar, as
# conversas em andamento são perdidas (ver "Roadmap" no README).

sessions: dict[str, dict] = {}


def _new_session(user_id: str) -> dict:
    sessions[user_id] = {"step": "service", "updated": time.monotonic()}
    return sessions[user_id]


def _purge_expired_sessions() -> None:
    limit = time.monotonic() - SESSION_TTL_SECONDS
    for user_id in [u for u, s in sessions.items() if s.get("updated", 0) < limit]:
        sessions.pop(user_id, None)


# --- UTILITÁRIOS DE TEXTO ---

def normalize(text: str) -> str:
    """minúsculo, sem acentos e sem espaços duplicados ("João  " → "joao")."""
    text = unicodedata.normalize("NFD", text.strip().lower())
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", text)


def is_greeting(msg: str) -> bool:
    """True para 'oi', 'bom dia', 'oi, boa tarde!', '/start'... (mensagem composta só de saudações)."""
    tokens = re.findall(r"\w+", msg)
    return bool(tokens) and all(t in GREETING_WORDS for t in tokens)


_KEYWORD_PATTERNS = [
    (re.compile(rf"(?<!\w){re.escape(keyword)}(?!\w)"), service_id, len(keyword))
    for keyword, service_id in SERVICE_KEYWORDS.items()
]


def detect_service(message: str) -> str | None:
    """Identifica o serviço por número ("4") ou por palavras-chave (a mais longa vence)."""
    message = normalize(message)
    if message in SERVICES:
        return message
    message = re.sub(r"(?<!\w)tudo bem(?!\w)", "", message)  # "tudo bem?" não é "combo completo"
    matches = [(size, sid) for pattern, sid, size in _KEYWORD_PATTERNS if pattern.search(message)]
    if not matches:
        return None
    return max(matches)[1]


def normalize_time(message: str) -> str | None:
    """Converte "14h", "9h", "14h30", "14:00", "14.00", "1400", "900", "às 14" em "HH:MM"."""
    value = normalize(message)
    value = re.sub(r"^(as|a)\s+", "", value).replace(" ", "")
    match = re.fullmatch(r"(\d{1,2})(?:[:h.]?(\d{2}))?h?", value)
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2) or 0)
    if hour > 23 or minute > 59:
        return None
    return f"{hour:02d}:{minute:02d}"


def parse_date(text: str) -> tuple[date | None, str | None]:
    """Valida DD/MM/AAAA (ou DD/MM/AA). Retorna (data, None) ou (None, mensagem_de_erro)."""
    text = re.sub(r"[-.]", "/", text)
    match = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{2}|\d{4})", text)
    if not match:
        return None, f"❌ Data inválida. Envie no formato DD/MM/AAAA.\nExemplo: {example_date()}"
    day, month, year = (int(g) for g in match.groups())
    year += 2000 if year < 100 else 0
    try:
        parsed = date(year, month, day)
    except ValueError:
        return None, "❌ Data inválida. Confira dia e mês e envie novamente."
    today = datetime.now(TZ).date()
    if parsed < today:
        return None, "❌ Essa data já passou. Escolha uma data a partir de hoje."
    if parsed > today + timedelta(days=MAX_DAYS_AHEAD):
        return None, f"❌ Só agendamos até {MAX_DAYS_AHEAD} dias à frente. Escolha uma data mais próxima."
    return parsed, None


def example_date() -> str:
    """Data de exemplo sempre no futuro (amanhã), para não ficar desatualizada."""
    return (datetime.now(TZ).date() + timedelta(days=1)).strftime("%d/%m/%Y")


# --- ACESSO AO BANCO (isolado para facilitar testes) ---

def _fetch_booked(date_str: str) -> dict[str, set[str]]:
    """Horários ocupados no dia: {barbeiro: {"14:00", ...}}. Lança DatabaseUnavailable em falha."""
    conn = None
    try:
        conn = get_conn()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT profissional, horario FROM agendamentos "
                "WHERE data = %s AND status != 'cancelado'",
                (date_str,),
            )
            rows = cur.fetchall()
    except Exception as exc:
        log.error("Falha ao consultar agenda: %r", exc)
        raise DatabaseUnavailable(str(exc)) from exc
    finally:
        if conn is not None:
            conn.close()

    booked: dict[str, set[str]] = {}
    for profissional, horario in rows:
        booked.setdefault(profissional, set()).add(str(horario)[:5])
    return booked


def _insert_appointment(numero: str, servico: str, profissional: str, data: str, horario: str) -> None:
    """Grava o agendamento (status 'pendente'). Relê o horário na mesma transação.

    Lança SlotTaken se o horário já foi ocupado e DatabaseUnavailable em falha de banco.
    """
    conn = None
    try:
        conn = get_conn()
        with conn:  # commit/rollback automático
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT 1 FROM agendamentos "
                    "WHERE profissional = %s AND data = %s AND horario = %s AND status != 'cancelado'",
                    (profissional, data, horario),
                )
                if cur.fetchone():
                    raise SlotTaken()
                cur.execute(
                    "INSERT INTO agendamentos (nome_cliente, servico, profissional, data, horario, status) "
                    "VALUES (%s, %s, %s, %s, %s, 'pendente')",
                    (numero, servico, profissional, data, horario),
                )
    except SlotTaken:
        raise
    except psycopg2.errors.UniqueViolation as exc:  # índice único no banco (ver README)
        raise SlotTaken() from exc
    except Exception as exc:
        log.error("Falha ao salvar agendamento: %r", exc)
        raise DatabaseUnavailable(str(exc)) from exc
    finally:
        if conn is not None:
            conn.close()


# --- REGRAS DE DISPONIBILIDADE ---

def free_times(booked: dict[str, set[str]], barber: str, day: date) -> list[str]:
    """Horários livres do barbeiro (ou de pelo menos um barbeiro, se 'sem preferência').

    Se o dia for hoje, descarta horários que já passaram.
    """
    now = datetime.now(TZ)
    result = []
    for slot in AVAILABLE_TIMES:
        if day == now.date() and slot <= now.strftime("%H:%M"):
            continue
        if barber == NO_PREFERENCE:
            ok = any(slot not in booked.get(b, set()) for b in REAL_BARBERS)
        else:
            ok = slot not in booked.get(barber, set())
        if ok:
            result.append(slot)
    return result


def assign_barber(booked: dict[str, set[str]], barber: str, slot: str) -> str | None:
    """Para 'sem preferência', escolhe o primeiro barbeiro livre naquele horário."""
    if barber != NO_PREFERENCE:
        return barber
    return next((b for b in REAL_BARBERS if slot not in booked.get(b, set())), None)


# --- MENSAGENS ---

def start_session(user_id: str) -> str:
    """Reinicia a conversa e devolve a boas-vindas + menu de serviços."""
    _new_session(user_id)
    return (
        f"Fala, parceiro! Beleza? 💈 A {BARBERSHOP_NAME} agradece o contato.\n\n"
        "Para a gente já agilizar o seu lado e mandar aquela boa no visual, "
        "vou te perguntar:\n\n"
        "✂️ O serviço (cabelo, barba, sobrancelha ou combos)\n"
        "💈 O barbeiro da sua preferência (Gustavo, João, Pedro ou sem preferência)\n"
        "📅 O dia e o horário que você quer colar\n\n"
        "Tamo junto! 👊🔥\n\n"
        f"{SERVICE_MENU}"
    )


def _times_text(times: list[str]) -> str:
    return ", ".join(times)


# --- PROCESSADOR PRINCIPAL ---

def handle_message(user_id: str, raw_message: str) -> str:
    """Recebe a mensagem do cliente e devolve a resposta do bot (máquina de estados por usuário)."""
    message = (raw_message or "").strip()
    if not message:
        return "Mensagem vazia. Envie uma opção para continuar."

    _purge_expired_sessions()
    msg = normalize(message)

    if is_greeting(msg):
        return start_session(user_id)

    if msg in CANCEL_WORDS and user_id in sessions:
        sessions.pop(user_id, None)
        return "❌ Agendamento cancelado. Envie *oi* quando quiser recomeçar. 👊"

    data = sessions.setdefault(user_id, {"step": "service"})
    data["updated"] = time.monotonic()
    step = data["step"]

    # ---- ETAPA 1: SERVIÇO ----
    if step == "service":
        service_id = detect_service(msg)
        if not service_id:
            return f"Não entendi o serviço. 😅\n\n{SERVICE_MENU}"
        data["service"] = SERVICES[service_id]
        data["step"] = "barber"
        return f"✅ Serviço escolhido: *{data['service']}*\n\n{BARBER_MENU}"

    # ---- ETAPA 2: BARBEIRO ----
    if step == "barber":
        barber = BARBERS.get(msg)
        if not barber:
            return f"Não entendi o profissional. 😅\n\n{BARBER_MENU}"
        data["barber"] = barber
        data["step"] = "date"
        return f"📅 Qual data você prefere? Envie no formato DD/MM/AAAA.\nExemplo: {example_date()}"

    # ---- ETAPA 3: DATA ----
    if step == "date":
        parsed, error = parse_date(msg)
        if error:
            return error
        date_str = parsed.strftime("%d/%m/%Y")
        try:
            times = free_times(_fetch_booked(date_str), data["barber"], parsed)
        except DatabaseUnavailable:
            return DB_DOWN_MESSAGE
        if not times:
            return "😕 Não há horários livres nesse dia. Escolha outra data (DD/MM/AAAA)."
        data["date"] = date_str
        data["step"] = "time"
        return f"🕒 Horários disponíveis para {date_str}:\n{_times_text(times)}\n\nQual horário você prefere?"

    # ---- ETAPA 4: HORÁRIO ----
    if step == "time":
        slot = normalize_time(message)
        if not slot:
            return "❌ Horário inválido. Envie no formato HH:MM (ex.: 14:00 ou 14h)."
        day = datetime.strptime(data["date"], "%d/%m/%Y").date()
        try:
            booked = _fetch_booked(data["date"])
        except DatabaseUnavailable:
            return DB_DOWN_MESSAGE
        available = free_times(booked, data["barber"], day)
        if slot not in available:
            if not available:
                data["step"] = "date"
                return "😕 Esse dia acabou de lotar. Escolha outra data (DD/MM/AAAA)."
            return f"❌ Esse horário não está disponível.\nHorários livres: {_times_text(available)}"
        data["time"] = slot
        data["assigned_barber"] = assign_barber(booked, data["barber"], slot)
        data["step"] = "confirm"
        shown = DISPLAY_NAME.get(data["assigned_barber"], data["assigned_barber"])
        return (
            "✅ Confira seu agendamento:\n\n"
            f"✂️ Serviço: {data['service']}\n"
            f"💈 Profissional: {shown}\n"
            f"📅 Data: {data['date']}\n"
            f"🕒 Horário: {data['time']}\n\n"
            "Confirmar? Responda *sim* ou *não*."
        )

    # ---- ETAPA 5: CONFIRMAÇÃO ----
    if step == "confirm":
        if msg in YES_WORDS:
            try:
                _insert_appointment(
                    user_id, data["service"], data["assigned_barber"], data["date"], data["time"]
                )
            except SlotTaken:
                data["step"] = "time"
                return "😕 Esse horário acabou de ser ocupado. Escolha outro horário, por favor."
            except DatabaseUnavailable:
                # Mantém a sessão: o cliente pode responder *sim* de novo quando o banco voltar.
                return (
                    "⚠️ Não consegui registrar o agendamento agora e ele NÃO foi confirmado.\n"
                    "Responda *sim* para tentar de novo ou *não* para cancelar."
                )
            sessions.pop(user_id, None)
            shown = DISPLAY_NAME.get(data["assigned_barber"], data["assigned_barber"])
            return (
                "🎉 Agendamento confirmado!\n\n"
                f"✂️ {data['service']} com {shown}\n"
                f"📅 {data['date']} às {data['time']}\n\n"
                f"Te esperamos na {BARBERSHOP_NAME}! 💈👊"
            )
        if msg in NO_WORDS:
            sessions.pop(user_id, None)
            return "❌ Agendamento cancelado. Envie *oi* quando quiser recomeçar. 👊"
        return "Não entendi. Responda *sim* ou *não* para confirmar. 💈"

    # Estado desconhecido → reinicia
    sessions.pop(user_id, None)
    return "Atendimento finalizado. Envie *oi* para iniciar um novo agendamento. 💈"
