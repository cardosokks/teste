#!/usr/bin/env python3
"""
Agenda Barbearia — vitrine + agendamento por barbeiro + confirmação/lembretes
no WhatsApp (Evolution API) + painel com login e papéis (admin/barbeiro).
Zero dependências: só biblioteca padrão do Python 3.11+.
"""
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

# ---------------------------------------------------------------- config
def env(name, default=""):
    value = os.environ.get(name, "").strip()
    return value if value else default

def env_int(name, default):
    try:
        return int(env(name, str(default)))
    except ValueError:
        return default

BUSINESS_NAME = env("BUSINESS_NAME", "Barbearia Real Premise")
BUSINESS_TAGLINE = env("BUSINESS_TAGLINE", "Corte, barba e estilo — com horário marcado, sem espera.")
BUSINESS_ADDRESS = env("BUSINESS_ADDRESS", "")
INSTAGRAM_URL = env("INSTAGRAM_URL", "")
try:
    TZ = ZoneInfo(env("BUSINESS_TIMEZONE", "America/Sao_Paulo"))
except Exception:
    TZ = ZoneInfo("America/Sao_Paulo")
PORT = env_int("PORT", 8000)
DB_PATH = env("DATABASE_PATH", "/data/app.db")
ADMIN_USERNAME = env("ADMIN_USERNAME", "admin").lower()
ADMIN_PASSWORD = env("ADMIN_PASSWORD", "admin123")
SECRET_KEY = env("SECRET_KEY", "troque-esta-chave-secreta")
EVO_URL = env("EVOLUTION_API_URL").rstrip("/")
if EVO_URL and not EVO_URL.startswith(("http://", "https://")):
    EVO_URL = "https://" + EVO_URL
EVO_KEY = env("EVOLUTION_API_KEY")
EVO_INSTANCE = env("EVOLUTION_INSTANCE")
WEBHOOK_SECRET = env("WEBHOOK_SECRET")
GOOGLE_REVIEW_URL = env("GOOGLE_REVIEW_URL")
if not GOOGLE_REVIEW_URL.startswith(("http://", "https://")):
    GOOGLE_REVIEW_URL = ""
DRY_RUN = env("DRY_RUN_WHATSAPP", "").lower() in ("1", "true", "sim")
OPEN_HOUR = env_int("OPEN_HOUR", 9)
CLOSE_HOUR = env_int("CLOSE_HOUR", 19)
SLOT_MINUTES = env_int("SLOT_MINUTES", 30)
WORK_DAYS = {int(d) for d in env("WORK_DAYS", "1,2,3,4,5").split(",") if d.strip().isdigit()}  # 0=seg ... 6=dom

DB_LOCK = threading.Lock()
RATE = {}

# ---------------------------------------------------------------- banco
def db():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn

def _add_column(conn, table, column, definition):
    cols = [r["name"] for r in conn.execute(f"PRAGMA table_info({table})")]
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 200_000).hex()
    return f"pbkdf2${salt}${digest}"

def check_password(password, stored):
    try:
        _, salt, _ = stored.split("$", 2)
    except (ValueError, AttributeError):
        return False
    return hmac.compare_digest(hash_password(password, salt), stored)

def init_db():
    with DB_LOCK, db() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS services(
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
            description TEXT DEFAULT '', duration_min INTEGER NOT NULL DEFAULT 60,
            price_cents INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE IF NOT EXISTS barbers(
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
            specialty TEXT DEFAULT '', bio TEXT DEFAULT '',
            active INTEGER NOT NULL DEFAULT 1, sort INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS users(
            id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'barber',
            barber_id INTEGER REFERENCES barbers(id),
            active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS appointments(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            service_id INTEGER REFERENCES services(id), service_name TEXT NOT NULL,
            barber_id INTEGER REFERENCES barbers(id), barber_name TEXT DEFAULT '',
            duration_min INTEGER NOT NULL, price_cents INTEGER NOT NULL DEFAULT 0,
            customer_name TEXT NOT NULL, phone TEXT NOT NULL, starts_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending', consent INTEGER NOT NULL DEFAULT 0,
            notes TEXT DEFAULT '', reminder_24_sent_at TEXT, reminder_2_sent_at TEXT,
            review_sent_at TEXT, created_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_appt_start ON appointments(starts_at);
        CREATE INDEX IF NOT EXISTS idx_appt_phone ON appointments(phone);
        CREATE TABLE IF NOT EXISTS time_blocks(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            barber_id INTEGER REFERENCES barbers(id),
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL, reason TEXT DEFAULT '');
        CREATE TABLE IF NOT EXISTS messages_log(
            id INTEGER PRIMARY KEY AUTOINCREMENT, appointment_id INTEGER,
            phone TEXT, kind TEXT, status TEXT, detail TEXT, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS opt_outs(phone TEXT PRIMARY KEY, created_at TEXT NOT NULL);
        """)
        # migração de bancos da v1
        _add_column(conn, "services", "description", "TEXT DEFAULT ''")
        _add_column(conn, "appointments", "barber_id", "INTEGER")
        _add_column(conn, "appointments", "barber_name", "TEXT DEFAULT ''")
        _add_column(conn, "appointments", "price_cents", "INTEGER NOT NULL DEFAULT 0")
        if conn.execute("SELECT COUNT(*) c FROM services").fetchone()["c"] == 0:
            conn.executemany(
                "INSERT INTO services(name,description,duration_min,price_cents) VALUES(?,?,?,?)",
                [("Corte", "Degradê, social ou na tesoura, com acabamento na navalha.", 45, 5000),
                 ("Barba", "Toalha quente, navalha e óleo finalizador.", 30, 3500),
                 ("Corte + Barba", "O combo completo pra sair renovado.", 75, 7500),
                 ("Pigmentação", "Cobertura e definição pra barba e cabelo.", 60, 7000),
                 ("Sobrancelha", "Design e limpeza na navalha.", 15, 2000),
                 ("Platinado / Luzes", "Descoloração e tonalização com tratamento.", 120, 15000)])
        if conn.execute("SELECT COUNT(*) c FROM barbers").fetchone()["c"] == 0:
            conn.executemany(
                "INSERT INTO barbers(name,specialty,bio,sort) VALUES(?,?,?,?)",
                [("Rafael", "Degradê e barba clássica", "10 anos de navalha. Especialista em degradê navalhado.", 1),
                 ("Lucas", "Cortes modernos", "Freestyle, pigmentação e platinado.", 2),
                 ("Thiago", "Social e tesoura", "Corte social, infantil e acabamento fino.", 3)])
        if conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"] == 0:
            conn.execute(
                "INSERT INTO users(username,password_hash,role,created_at) VALUES(?,?,'admin',?)",
                (ADMIN_USERNAME, hash_password(ADMIN_PASSWORD), now().isoformat()))
            print(f"Usuário admin criado: {ADMIN_USERNAME} (senha = ADMIN_PASSWORD)")

def now():
    return datetime.now(TZ)

def parse_dt(value):
    return datetime.fromisoformat(value)

def fmt_dt(dt):
    dias = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]
    return f"{dias[dt.weekday()]}, {dt:%d/%m} às {dt:%H:%M}"

def money(cents):
    return f"R$ {cents/100:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")

def normalize_phone(raw):
    digits = re.sub(r"\D", "", raw or "")
    if digits.startswith("0"):
        digits = digits[1:]
    if len(digits) in (10, 11):
        digits = "55" + digits
    if len(digits) in (12, 13) and digits.startswith("55"):
        return digits
    return None

def esc(value):
    return html.escape(str(value if value is not None else ""), quote=True)

def initials(name):
    parts = [p for p in name.split() if p]
    return "".join(p[0] for p in parts[:2]).upper() or "?"

# ---------------------------------------------------------------- WhatsApp
def log_message(appointment_id, phone, kind, status, detail=""):
    with DB_LOCK, db() as conn:
        conn.execute("INSERT INTO messages_log(appointment_id,phone,kind,status,detail,created_at)"
                     " VALUES(?,?,?,?,?,?)",
                     (appointment_id, phone, kind, status, str(detail)[:500], now().isoformat()))

def is_opted_out(phone):
    with db() as conn:
        return conn.execute("SELECT 1 FROM opt_outs WHERE phone=?", (phone,)).fetchone() is not None

def evo_headers(extra=None):
    # User-Agent de navegador: sem isso, Cloudflare na frente da Evolution
    # bloqueia o Python com "HTTP 403: error code: 1010".
    headers = {
        "apikey": EVO_KEY,
        "Accept": "application/json",
        "User-Agent": ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
    }
    headers.update(extra or {})
    return headers

def send_whatsapp(phone, text, kind="message", appointment_id=None):
    if is_opted_out(phone):
        log_message(appointment_id, phone, kind, "opt_out")
        return False
    if DRY_RUN or not (EVO_URL and EVO_KEY and EVO_INSTANCE):
        print(f"[dry-run] WhatsApp -> {phone}: {text[:120]}")
        log_message(appointment_id, phone, kind, "dry_run", text[:200])
        return True
    url = f"{EVO_URL}/message/sendText/{urllib.parse.quote(EVO_INSTANCE)}"
    payload = json.dumps({"number": phone, "text": text, "delay": 1200, "linkPreview": False}).encode()
    req = urllib.request.Request(url, data=payload, method="POST",
                                 headers=evo_headers({"Content-Type": "application/json"}))
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = resp.read().decode(errors="replace")
        log_message(appointment_id, phone, kind, "sent", body[:200])
        return True
    except Exception as exc:
        if isinstance(exc, urllib.error.HTTPError):
            detail = f"HTTP {exc.code}: {exc.read().decode(errors='replace')[:300]}"
        else:
            detail = f"{type(exc).__name__}: {exc}"
        print(f"[whatsapp] falha para {phone}: {detail}")
        log_message(appointment_id, phone, kind, "error", detail)
        return False

def evo_diagnostic():
    """Consulta o estado da instância na Evolution (sem expor a apikey)."""
    if not (EVO_URL and EVO_KEY and EVO_INSTANCE):
        return "Evolution não configurada (faltam URL, apikey ou instância)."
    url = f"{EVO_URL}/instance/connectionState/{urllib.parse.quote(EVO_INSTANCE)}"
    req = urllib.request.Request(url, headers=evo_headers())
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode(errors="replace") or "{}")
        state = (data.get("instance") or {}).get("state") or data.get("state") or str(data)[:200]
        return f"Evolution respondeu: instância '{EVO_INSTANCE}' está '{state}'."
    except urllib.error.HTTPError as exc:
        body = exc.read().decode(errors="replace")[:300]
        hint = " Cloudflare bloqueou a requisição (error 1010)." if "1010" in body else \
               " Apikey provavelmente errada." if exc.code in (401, 403) else \
               " Instância provavelmente não existe com esse nome." if exc.code == 404 else ""
        return f"Evolution respondeu HTTP {exc.code}: {body}.{hint}"
    except Exception as exc:
        return (f"Não consegui alcançar a Evolution em {EVO_URL} ({type(exc).__name__}: {exc}). "
                f"Se ela roda na mesma VPS, tente a URL interna do Docker/Coolify.")

def _with_barber(appt):
    return f" com {appt['barber_name']}" if appt["barber_name"] else ""

def msg_confirmation(appt):
    return (f"Olá, {appt['customer_name'].split()[0]}! Seu horário na *{BUSINESS_NAME}* "
            f"foi reservado ✅\n\n*{appt['service_name']}*{_with_barber(appt)}\n"
            f"📅 {fmt_dt(parse_dt(appt['starts_at']))}\n\n"
            f"Responda *1* para confirmar ou *2* para cancelar.\n"
            f"Para não receber lembretes, responda SAIR.")

def msg_reminder(appt, quando):
    return (f"Lembrete da *{BUSINESS_NAME}* ⏰\n\n"
            f"{appt['customer_name'].split()[0]}, seu horário de *{appt['service_name']}*"
            f"{_with_barber(appt)} é {quando}, {fmt_dt(parse_dt(appt['starts_at']))}.\n\n"
            f"Responda *1* para confirmar ou *2* para cancelar.")

def msg_review(appt):
    return (f"Obrigado pela visita à *{BUSINESS_NAME}*, {appt['customer_name'].split()[0]}! 🙏\n\n"
            f"Se puder, deixe sua avaliação — ajuda demais:\n{GOOGLE_REVIEW_URL}")

# ---------------------------------------------------------------- agenda
def _busy_intervals(conn, date_str, barber_id):
    rows = conn.execute(
        "SELECT starts_at, duration_min FROM appointments WHERE status IN ('pending','confirmed')"
        " AND starts_at LIKE ? AND (barber_id=? OR barber_id IS NULL)",
        (date_str + "%", barber_id)).fetchall()
    busy = [(parse_dt(r["starts_at"]), parse_dt(r["starts_at"]) + timedelta(minutes=r["duration_min"]))
            for r in rows]
    for r in conn.execute(
            "SELECT starts_at, ends_at FROM time_blocks WHERE starts_at LIKE ?"
            " AND (barber_id=? OR barber_id IS NULL)", (date_str + "%", barber_id)):
        busy.append((parse_dt(r["starts_at"]), parse_dt(r["ends_at"])))
    return busy

def _free_barbers(conn, start, end, barber_id=None):
    """Barbeiros ativos livres no intervalo (ou só o escolhido, se livre)."""
    if barber_id:
        barbers = conn.execute("SELECT * FROM barbers WHERE id=? AND active=1", (barber_id,)).fetchall()
    else:
        barbers = conn.execute("SELECT * FROM barbers WHERE active=1 ORDER BY sort, name").fetchall()
    date_str = start.date().isoformat()
    free = []
    for barber in barbers:
        busy = _busy_intervals(conn, date_str, barber["id"])
        if not any(start < b_end and end > b_start for b_start, b_end in busy):
            free.append(barber)
    return free

def available_slots(date_str, service, barber_id=None):
    try:
        day = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=TZ)
    except ValueError:
        return []
    if day.weekday() not in WORK_DAYS or day.date() < now().date():
        return []
    duration = timedelta(minutes=service["duration_min"])
    slots, cursor = [], day.replace(hour=OPEN_HOUR, minute=0)
    closing = day.replace(hour=CLOSE_HOUR, minute=0)
    with db() as conn:
        while cursor + duration <= closing:
            if cursor > now() + timedelta(minutes=30) and _free_barbers(conn, cursor, cursor + duration, barber_id):
                slots.append(cursor)
            cursor += timedelta(minutes=SLOT_MINUTES)
    return slots

def create_appointment(service_id, barber_id, customer_name, phone_raw, date_str, time_str, consent, notes=""):
    phone = normalize_phone(phone_raw)
    if not customer_name.strip():
        return None, "Informe seu nome."
    if not phone:
        return None, "WhatsApp inválido. Use DDD + número, ex.: 11 99999-9999."
    if not consent:
        return None, "É preciso autorizar o envio de confirmação e lembretes no WhatsApp."
    with db() as conn:
        service = conn.execute("SELECT * FROM services WHERE id=? AND active=1", (service_id,)).fetchone()
    if not service:
        return None, "Serviço inválido."
    try:
        start = datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
    except ValueError:
        return None, "Data ou horário inválido."
    end = start + timedelta(minutes=service["duration_min"])
    if start.weekday() not in WORK_DAYS or start <= now() + timedelta(minutes=30) \
            or start.hour < OPEN_HOUR or end > start.replace(hour=CLOSE_HOUR, minute=0):
        return None, "Horário fora do funcionamento ou muito em cima da hora."
    chosen_barber_id = int(barber_id) if str(barber_id or "").isdigit() and int(barber_id) > 0 else None
    with DB_LOCK, db() as conn:
        free = _free_barbers(conn, start, end, chosen_barber_id)
        if not free:
            return None, "Esse horário acabou de ser ocupado. Escolha outro horário ou barbeiro."
        barber = free[0]
        cur = conn.execute(
            "INSERT INTO appointments(service_id,service_name,barber_id,barber_name,duration_min,"
            "price_cents,customer_name,phone,starts_at,status,consent,notes,created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,'pending',1,?,?)",
            (service["id"], service["name"], barber["id"], barber["name"], service["duration_min"],
             service["price_cents"], customer_name.strip(), phone, start.isoformat(),
             notes.strip(), now().isoformat()))
        conn.execute("DELETE FROM opt_outs WHERE phone=?", (phone,))
        appt = conn.execute("SELECT * FROM appointments WHERE id=?", (cur.lastrowid,)).fetchone()
    return appt, None

# ---------------------------------------------------------------- scheduler
def claim_and_send(appt, column, text, kind):
    with DB_LOCK, db() as conn:
        cur = conn.execute(f"UPDATE appointments SET {column}=? WHERE id=? AND {column} IS NULL",
                           (now().isoformat(), appt["id"]))
        if cur.rowcount == 0:
            return
    if not send_whatsapp(appt["phone"], text, kind, appt["id"]):
        with DB_LOCK, db() as conn:
            conn.execute(f"UPDATE appointments SET {column}=NULL WHERE id=?", (appt["id"],))

def run_reminders():
    current = now()
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM appointments WHERE status IN ('pending','confirmed','completed')"
            " ORDER BY starts_at").fetchall()
    for appt in rows:
        start = parse_dt(appt["starts_at"])
        if appt["status"] in ("pending", "confirmed"):
            if not appt["reminder_24_sent_at"] and current + timedelta(hours=2) < start <= current + timedelta(hours=24):
                claim_and_send(appt, "reminder_24_sent_at", msg_reminder(appt, "amanhã"), "reminder_24")
            elif not appt["reminder_2_sent_at"] and current < start <= current + timedelta(hours=2):
                claim_and_send(appt, "reminder_2_sent_at", msg_reminder(appt, "daqui a pouco"), "reminder_2")
        if appt["status"] == "completed" and GOOGLE_REVIEW_URL and not appt["review_sent_at"] and start < current:
            claim_and_send(appt, "review_sent_at", msg_review(appt), "review")

def scheduler_loop():
    while True:
        try:
            run_reminders()
        except Exception as exc:
            print(f"[scheduler] erro: {exc}")
        time.sleep(60)


# ---------------------------------------------------------------- design
CSS = """
:root{--bg:#0e0d0b;--panel:#171512;--panel2:#1f1c17;--line:#2c2820;--text:#f3ede2;
--muted:#b8ad99;--gold:#c9a24b;--gold2:#e6c87a;--green:#25d366;--red:#e05252}
*{box-sizing:border-box}html{scroll-behavior:smooth}
body{font-family:system-ui,-apple-system,'Segoe UI',Roboto,sans-serif;margin:0;background:var(--bg);color:var(--text)}
main{max-width:1080px;margin:0 auto;padding:0 18px 70px}
a{color:var(--gold2)}h1{font-size:clamp(34px,6vw,58px);line-height:1.05;margin:14px 0}
h2{font-size:26px;margin:0 0 8px}h3{margin:0 0 6px}
.muted{color:var(--muted)}.gold{color:var(--gold2)}
.topbar{display:flex;justify-content:space-between;align-items:center;padding:18px 0;gap:12px;flex-wrap:wrap}
.logo{font-weight:900;letter-spacing:.14em;text-transform:uppercase}.logo span{color:var(--gold)}
.btn{display:inline-block;background:var(--gold);color:#171207;border:0;border-radius:12px;
padding:14px 22px;font-size:16px;font-weight:800;cursor:pointer;text-decoration:none;text-align:center}
.btn:hover{background:var(--gold2)}.btn.ghost{background:transparent;color:var(--text);border:1px solid var(--line)}
.btn.small{padding:7px 12px;font-size:13px;border-radius:9px}.btn.danger{background:var(--red);color:#fff}
.btn.wa{background:var(--green);color:#062b16}
.hero{padding:44px 0 30px;border-bottom:1px solid var(--line)}
.badge{display:inline-block;border:1px solid var(--gold);color:var(--gold2);border-radius:99px;
padding:5px 12px;font-size:12px;font-weight:800;letter-spacing:.12em;text-transform:uppercase}
.hero p{font-size:19px;color:var(--muted);max-width:640px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:16px;margin:18px 0}
.card{background:var(--panel);border:1px solid var(--line);border-radius:18px;padding:22px;margin:16px 0}
.svc{display:flex;justify-content:space-between;gap:14px;align-items:flex-start}
.price{font-size:22px;font-weight:900;color:var(--gold2);white-space:nowrap}
.avatar{width:64px;height:64px;border-radius:50%;background:linear-gradient(135deg,var(--gold),#7a5c1e);
color:#171207;display:flex;align-items:center;justify-content:center;font-size:24px;font-weight:900;margin-bottom:12px}
label{display:block;font-weight:700;margin:14px 0 6px}
input,select,textarea{width:100%;padding:13px;border:1px solid var(--line);border-radius:11px;
font-size:16px;background:var(--panel2);color:var(--text)}
.row{display:flex;gap:14px;flex-wrap:wrap}.row>*{flex:1;min-width:180px}
.erro{background:#3a1717;border:1px solid #6e2b2b;padding:13px;border-radius:12px;margin:14px 0}
.ok{background:#14301f;border:1px solid #245c3a;padding:13px;border-radius:12px;margin:14px 0}
.check{display:flex;gap:10px;align-items:flex-start;font-weight:400}.check input{width:auto;margin-top:4px}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:14px;margin:18px 0}
.stat{background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:18px}
.stat b{font-size:28px;display:block;color:var(--gold2)}
table{width:100%;border-collapse:collapse;font-size:14px}
td,th{padding:10px 7px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
.pill{padding:3px 10px;border-radius:99px;background:var(--panel2);border:1px solid var(--line);
font-size:12px;font-weight:800;white-space:nowrap}
.pill.confirmed{color:#7be495}.pill.pending{color:var(--gold2)}.pill.cancelled,.pill.no_show{color:#ff9a9a}
.nav{display:flex;gap:10px;flex-wrap:wrap;align-items:center}
footer{text-align:center;color:var(--muted);font-size:13px;padding:30px 18px;border-top:1px solid var(--line)}
.sticky-cta{position:fixed;left:14px;right:14px;bottom:14px;z-index:10;display:none}
@media(max-width:640px){.sticky-cta{display:block}main{padding-bottom:110px}}
.login-wrap{max-width:420px;margin:8vh auto}
"""

def page(title, body, sticky=False):
    cta = "<a class='btn sticky-cta' href='#agendar'>Agendar horário</a>" if sticky else ""
    return (f"<!doctype html><html lang='pt-BR'><head><meta charset='utf-8'>"
            f"<meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>{esc(title)} · {esc(BUSINESS_NAME)}</title><style>{CSS}</style></head>"
            f"<body><main>{body}</main>{cta}"
            f"<footer>{esc(BUSINESS_NAME)}"
            f"{' · ' + esc(BUSINESS_ADDRESS) if BUSINESS_ADDRESS else ''}"
            f" · agendamento online com confirmação no WhatsApp</footer></body></html>")

def work_days_label():
    names = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]
    return ", ".join(names[d] for d in sorted(WORK_DAYS))

def booking_page(error="", values=None):
    values = values or {}
    with db() as conn:
        services = conn.execute("SELECT * FROM services WHERE active=1 ORDER BY price_cents").fetchall()
        barbers = conn.execute("SELECT * FROM barbers WHERE active=1 ORDER BY sort, name").fetchall()
    service_cards = "".join(
        f"<article class='card' style='margin:0'><div class='svc'><div><h3>{esc(s['name'])}</h3>"
        f"<p class='muted' style='margin:4px 0'>{esc(s['description'])}</p>"
        f"<span class='pill'>{s['duration_min']} min</span></div>"
        f"<div class='price'>{money(s['price_cents']) if s['price_cents'] else '—'}</div></div></article>"
        for s in services)
    barber_cards = "".join(
        f"<article class='card' style='margin:0'><div class='avatar'>{esc(initials(b['name']))}</div>"
        f"<h3>{esc(b['name'])}</h3><p class='gold' style='margin:2px 0;font-weight:700'>{esc(b['specialty'])}</p>"
        f"<p class='muted'>{esc(b['bio'])}</p></article>" for b in barbers)
    service_options = "".join(
        f"<option value='{s['id']}'>{esc(s['name'])} · {s['duration_min']} min"
        f"{' · ' + money(s['price_cents']) if s['price_cents'] else ''}</option>" for s in services)
    barber_options = "<option value='0'>Primeiro disponível</option>" + "".join(
        f"<option value='{b['id']}'>{esc(b['name'])} — {esc(b['specialty'])}</option>" for b in barbers)
    today = now().date().isoformat()
    insta = f"<a class='btn ghost' href='{esc(INSTAGRAM_URL)}' target='_blank' rel='noopener'>Instagram</a>" if INSTAGRAM_URL else ""
    body = f"""
    <header class="topbar"><div class="logo">✂ {esc(BUSINESS_NAME)}</div>
      <nav class="nav"><a href="#servicos">Serviços</a><a href="#barbeiros">Barbeiros</a>
      {insta}<a class="btn small" href="#agendar">Agendar</a></nav></header>
    <section class="hero">
      <span class="badge">Barbearia · {esc(work_days_label())} · {OPEN_HOUR}h às {CLOSE_HOUR}h</span>
      <h1>Seu estilo,<br>no <span class="gold">horário certo</span>.</h1>
      <p>{esc(BUSINESS_TAGLINE)} Escolha o serviço e o barbeiro, reserve em menos de um minuto
      e receba a confirmação e os lembretes direto no WhatsApp.</p>
      <p><a class="btn" href="#agendar">Reservar meu horário</a></p>
      {'<p class="muted">📍 ' + esc(BUSINESS_ADDRESS) + '</p>' if BUSINESS_ADDRESS else ''}
    </section>
    <section id="servicos" style="padding-top:34px"><h2>Serviços</h2>
      <p class="muted">Preço fechado, sem surpresa na hora de pagar.</p>
      <div class="grid">{service_cards}</div></section>
    <section id="barbeiros" style="padding-top:20px"><h2>Nossos barbeiros</h2>
      <p class="muted">Escolha quem vai cuidar do seu visual — ou deixe com o primeiro disponível.</p>
      <div class="grid">{barber_cards}</div></section>
    <section id="agendar" style="padding-top:20px"><h2>Agendar horário</h2>
      {'<div class="erro">' + esc(error) + '</div>' if error else ''}
      <form class="card" method="post" action="/book">
        <div class="row">
          <div><label>Serviço</label><select name="service_id" id="service" required>{service_options}</select></div>
          <div><label>Barbeiro</label><select name="barber_id" id="barber">{barber_options}</select></div>
        </div>
        <div class="row">
          <div><label>Data</label><input type="date" name="date" id="date" min="{today}"
            value="{esc(values.get('date', today))}" required></div>
          <div><label>Horário</label><select name="time" id="time" required>
            <option value="">Escolha a data…</option></select></div>
        </div>
        <label>Seu nome</label>
        <input name="customer_name" value="{esc(values.get('customer_name',''))}" required autocomplete="name">
        <label>Seu WhatsApp (com DDD)</label>
        <input name="phone" value="{esc(values.get('phone',''))}" placeholder="11 99999-9999"
          inputmode="tel" required autocomplete="tel">
        <label class="check" style="margin-top:16px">
          <input type="checkbox" name="consent" value="1" required>
          <span>Autorizo o envio da confirmação e dos lembretes deste agendamento no meu WhatsApp.</span>
        </label>
        <button class="btn" type="submit" style="width:100%;margin-top:18px">Reservar horário</button>
      </form>
      <p class="muted">Depois de reservar, você recebe uma mensagem no WhatsApp:
      responda <b>1</b> para confirmar ou <b>2</b> para cancelar. A gente te lembra 24h e 2h antes.</p>
    </section>
    <script>
    const service=document.getElementById('service'),barber=document.getElementById('barber'),
          date=document.getElementById('date'),time=document.getElementById('time');
    async function loadSlots(){{
      time.innerHTML='<option value="">Carregando…</option>';
      const r=await fetch(`/api/slots?date=${{date.value}}&service_id=${{service.value}}&barber_id=${{barber.value}}`);
      const data=await r.json();
      time.innerHTML=data.slots.length
        ? data.slots.map(s=>`<option value="${{s}}">${{s}}</option>`).join('')
        : '<option value="">Sem horários livres neste dia</option>';
    }}
    service.onchange=barber.onchange=date.onchange=loadSlots; loadSlots();
    </script>"""
    return page("Agendar", body, sticky=True)

STATUS_LABEL = {"pending": "aguardando", "confirmed": "confirmado", "cancelled": "cancelado",
                "completed": "concluído", "no_show": "faltou"}

def login_page(error=""):
    body = f"""<div class="login-wrap">
      <div class="logo" style="text-align:center">✂ {esc(BUSINESS_NAME)}</div>
      <form class="card" method="post" action="/admin/login">
        <h2 style="text-align:center">Painel da barbearia</h2>
        <p class="muted" style="text-align:center">Entre com seu usuário para ver a agenda.</p>
        {'<div class="erro">' + esc(error) + '</div>' if error else ''}
        <label>Usuário</label><input name="username" required autofocus autocomplete="username">
        <label>Senha</label><input type="password" name="password" required autocomplete="current-password">
        <button class="btn" style="width:100%;margin-top:18px">Entrar</button>
      </form>
      <p style="text-align:center"><a href="/">← voltar para a página de agendamento</a></p>
    </div>"""
    return page("Entrar", body)

# ---------------------------------------------------------------- sessão
def sign(value):
    return hmac.new(SECRET_KEY.encode(), value.encode(), hashlib.sha256).hexdigest()

def make_session(user_id):
    payload = f"{user_id}:{int(time.time()) + 7 * 24 * 3600}"
    return f"{payload}.{sign(payload)}"

def session_user_id(value):
    if not value or "." not in value:
        return None
    payload, signature = value.rsplit(".", 1)
    if not hmac.compare_digest(signature, sign(payload)):
        return None
    try:
        user_id, expiry = payload.split(":", 1)
        return int(user_id) if int(expiry) > time.time() else None
    except ValueError:
        return None

def csrf_token(session):
    return sign("csrf:" + session)


# ---------------------------------------------------------------- painel
def admin_page(user, csrf, message="", filters=None):
    filters = filters or {}
    is_admin = user["role"] == "admin"
    current = now()
    with db() as conn:
        services = conn.execute("SELECT * FROM services ORDER BY name").fetchall()
        barbers = conn.execute("SELECT * FROM barbers ORDER BY sort, name").fetchall()
        users = conn.execute(
            "SELECT u.*, b.name AS barber_name FROM users u LEFT JOIN barbers b ON b.id=u.barber_id"
            " ORDER BY u.role, u.username").fetchall() if is_admin else []
        blocks = conn.execute(
            "SELECT t.*, b.name AS barber_name FROM time_blocks t LEFT JOIN barbers b ON b.id=t.barber_id"
            " WHERE t.ends_at>=? ORDER BY t.starts_at", (current.isoformat(),)).fetchall() if is_admin else []
        logs = conn.execute("SELECT * FROM messages_log ORDER BY id DESC LIMIT 15").fetchall() if is_admin else []
        all_appts = conn.execute("SELECT * FROM appointments ORDER BY starts_at").fetchall()
    visible = all_appts if is_admin else [a for a in all_appts if a["barber_id"] == user["barber_id"]]
    # filtros da lista
    listed = [a for a in visible if parse_dt(a["starts_at"]) >= current - timedelta(days=1)]
    if filters.get("date"):
        listed = [a for a in listed if a["starts_at"].startswith(filters["date"])]
    if filters.get("status"):
        listed = [a for a in listed if a["status"] == filters["status"]]
    if filters.get("barber_id"):
        listed = [a for a in listed if str(a["barber_id"]) == filters["barber_id"]]
    if filters.get("q"):
        q = filters["q"].lower()
        listed = [a for a in listed if q in a["customer_name"].lower() or q in a["phone"]]
    listed = listed[:120]
    today = [a for a in visible if parse_dt(a["starts_at"]).date() == current.date()
             and a["status"] in ("pending", "confirmed")]
    confirmed = [a for a in visible if a["status"] == "confirmed" and parse_dt(a["starts_at"]) >= current]
    pending = [a for a in visible if a["status"] == "pending" and parse_dt(a["starts_at"]) >= current]
    month = [a for a in visible if parse_dt(a["starts_at"]).strftime("%Y-%m") == current.strftime("%Y-%m")]
    revenue = sum(a["price_cents"] for a in month if a["status"] == "completed")
    no_shows = len([a for a in month if a["status"] == "no_show"])

    def hidden():
        return f"<input type='hidden' name='csrf' value='{csrf}'>"

    def actions(a):
        btns = ""
        for status, label in [("confirmed", "Confirmar"), ("completed", "Concluir"),
                              ("no_show", "Faltou"), ("cancelled", "Cancelar")]:
            if a["status"] != status:
                cls = "btn small danger" if status == "cancelled" else "btn small ghost"
                btns += (f"<form method='post' action='/admin/status' style='display:inline'>{hidden()}"
                         f"<input type='hidden' name='id' value='{a['id']}'>"
                         f"<input type='hidden' name='status' value='{status}'>"
                         f"<button class='{cls}'>{label}</button></form> ")
        return btns

    rows = "".join(
        f"<tr><td><b>{esc(fmt_dt(parse_dt(a['starts_at'])))}</b><br>"
        f"<span class='pill {esc(a['status'])}'>{STATUS_LABEL.get(a['status'], a['status'])}</span></td>"
        f"<td><b>{esc(a['customer_name'])}</b><br>{esc(a['service_name'])}"
        f"{' · ' + money(a['price_cents']) if a['price_cents'] else ''}<br>"
        f"<span class='muted'>{esc(a['barber_name'] or '—')} · {esc(a['phone'])}</span></td>"
        f"<td>{actions(a)}</td></tr>" for a in listed) \
        or "<tr><td colspan='3' class='muted'>Nenhum agendamento com esses filtros.</td></tr>"

    service_options = "".join(f"<option value='{s['id']}'>{esc(s['name'])}</option>"
                               for s in services if s["active"])
    barber_options = "".join(f"<option value='{b['id']}'>{esc(b['name'])}</option>"
                              for b in barbers if b["active"])
    status_options = "<option value=''>Todos os status</option>" + "".join(
        f"<option value='{k}'{' selected' if filters.get('status') == k else ''}>{v}</option>"
        for k, v in STATUS_LABEL.items())
    filter_barber_options = "<option value=''>Todos os barbeiros</option>" + "".join(
        f"<option value='{b['id']}'{' selected' if filters.get('barber_id') == str(b['id']) else ''}>"
        f"{esc(b['name'])}</option>" for b in barbers)

    admin_sections = ""
    if is_admin:
        service_rows = "".join(
            f"<tr><td><b>{esc(s['name'])}</b><br><span class='muted'>{esc(s['description'])}</span></td>"
            f"<td>{s['duration_min']} min</td><td>{money(s['price_cents']) if s['price_cents'] else '—'}</td>"
            f"<td>{'ativo' if s['active'] else 'inativo'}</td>"
            f"<td><form method='post' action='/admin/service/toggle'>{hidden()}"
            f"<input type='hidden' name='id' value='{s['id']}'>"
            f"<button class='btn small ghost'>{'Desativar' if s['active'] else 'Ativar'}</button></form></td></tr>"
            for s in services)
        barber_rows = "".join(
            f"<tr><td><b>{esc(b['name'])}</b><br><span class='muted'>{esc(b['specialty'])}</span></td>"
            f"<td>{'ativo' if b['active'] else 'inativo'}</td>"
            f"<td><form method='post' action='/admin/barber/toggle'>{hidden()}"
            f"<input type='hidden' name='id' value='{b['id']}'>"
            f"<button class='btn small ghost'>{'Desativar' if b['active'] else 'Ativar'}</button></form></td></tr>"
            for b in barbers)
        user_rows = "".join(
            f"<tr><td><b>{esc(u['username'])}</b></td>"
            f"<td>{'administrador' if u['role'] == 'admin' else 'barbeiro' + (' · ' + esc(u['barber_name']) if u['barber_name'] else '')}</td>"
            f"<td>{'ativo' if u['active'] else 'inativo'}</td>"
            f"<td><form method='post' action='/admin/user/toggle' style='display:inline'>{hidden()}"
            f"<input type='hidden' name='id' value='{u['id']}'>"
            f"<button class='btn small ghost'>{'Desativar' if u['active'] else 'Ativar'}</button></form> "
            f"<form method='post' action='/admin/user/reset' style='display:inline'>{hidden()}"
            f"<input type='hidden' name='id' value='{u['id']}'>"
            f"<input name='password' type='password' placeholder='nova senha' required "
            f"style='width:130px;display:inline-block;padding:7px'> "
            f"<button class='btn small ghost'>Redefinir senha</button></form></td></tr>" for u in users)
        block_rows = "".join(
            f"<tr><td>{esc(fmt_dt(parse_dt(t['starts_at'])))} → {esc(fmt_dt(parse_dt(t['ends_at'])))}</td>"
            f"<td>{esc(t['barber_name'] or 'todos')}</td><td>{esc(t['reason'])}</td>"
            f"<td><form method='post' action='/admin/block/delete'>{hidden()}"
            f"<input type='hidden' name='id' value='{t['id']}'>"
            f"<button class='btn small ghost'>Remover</button></form></td></tr>" for t in blocks) \
            or "<tr><td colspan='4' class='muted'>Nenhum bloqueio futuro.</td></tr>"
        clients = {}
        for a in all_appts:
            c = clients.setdefault(a["phone"], {"name": a["customer_name"], "visits": 0, "last": a["starts_at"]})
            c["name"] = a["customer_name"]
            c["visits"] += 1 if a["status"] == "completed" else 0
            c["last"] = max(c["last"], a["starts_at"])
        client_rows = "".join(
            f"<tr><td><b>{esc(c['name'])}</b></td><td>{esc(phone)}</td><td>{c['visits']}</td>"
            f"<td>{esc(fmt_dt(parse_dt(c['last'])))}</td></tr>"
            for phone, c in sorted(clients.items(), key=lambda kv: -kv[1]["visits"])[:20]) \
            or "<tr><td colspan='4' class='muted'>Nenhum cliente ainda.</td></tr>"
        log_rows = "".join(
            f"<tr><td>{esc(l['created_at'][:16].replace('T', ' '))}</td><td>{esc(l['kind'])}</td>"
            f"<td>{esc(l['phone'])}</td><td>{esc(l['status'])}</td>"
            f"<td class='muted' style='word-break:break-word;max-width:340px'>{esc(l['detail'])}</td></tr>"
            for l in logs)
        evo_state = "configurada" if (EVO_URL and EVO_KEY and EVO_INSTANCE and not DRY_RUN) else "modo demonstração (não envia)"
        admin_sections = f"""
    <section class="card"><h2>Serviços</h2>
      <div style="overflow-x:auto"><table>{service_rows}</table></div>
      <form method="post" action="/admin/service">{hidden()}
        <div class="row"><div><label>Nome</label><input name="name" required></div>
        <div><label>Duração (min)</label><input name="duration_min" type="number" value="45" min="5" required></div>
        <div><label>Preço (R$)</label><input name="price" type="number" step="0.01" min="0" value="50"></div></div>
        <label>Descrição</label><input name="description" placeholder="Ex.: degradê com acabamento na navalha">
        <button class="btn" style="margin-top:16px">Adicionar serviço</button>
      </form></section>
    <section class="card"><h2>Barbeiros</h2>
      <div style="overflow-x:auto"><table>{barber_rows}</table></div>
      <form method="post" action="/admin/barber">{hidden()}
        <div class="row"><div><label>Nome</label><input name="name" required></div>
        <div><label>Especialidade</label><input name="specialty" placeholder="Ex.: degradê e barba"></div></div>
        <label>Bio curta</label><input name="bio" placeholder="Aparece na página pública">
        <button class="btn" style="margin-top:16px">Adicionar barbeiro</button>
      </form></section>
    <section class="card"><h2>Bloqueios de horário</h2>
      <p class="muted">Folga, almoço estendido, feriado — o horário some da página de agendamento.</p>
      <div style="overflow-x:auto"><table>{block_rows}</table></div>
      <form method="post" action="/admin/block">{hidden()}
        <div class="row">
          <div><label>Barbeiro</label><select name="barber_id">
            <option value="0">Todos (barbearia fechada)</option>{barber_options}</select></div>
          <div><label>Motivo</label><input name="reason" placeholder="Ex.: folga"></div></div>
        <div class="row">
          <div><label>Início</label><input type="datetime-local" name="starts_at" required></div>
          <div><label>Fim</label><input type="datetime-local" name="ends_at" required></div></div>
        <button class="btn" style="margin-top:16px">Bloquear horário</button>
      </form></section>
    <section class="card"><h2>Usuários do painel</h2>
      <p class="muted">Administrador vê e gerencia tudo. Barbeiro entra com o próprio login
      e vê só a agenda dele.</p>
      <div style="overflow-x:auto"><table>{user_rows}</table></div>
      <form method="post" action="/admin/user">{hidden()}
        <div class="row">
          <div><label>Usuário</label><input name="username" required placeholder="ex.: rafael"></div>
          <div><label>Senha</label><input name="password" type="password" required minlength="6"></div>
          <div><label>Papel</label><select name="role">
            <option value="barber">Barbeiro</option><option value="admin">Administrador</option></select></div>
          <div><label>Barbeiro vinculado</label><select name="barber_id">
            <option value="0">—</option>{barber_options}</select></div></div>
        <button class="btn" style="margin-top:16px">Criar usuário</button>
      </form></section>
    <section class="card"><h2>Clientes</h2>
      <div style="overflow-x:auto"><table>
      <tr><th>Nome</th><th>WhatsApp</th><th>Visitas concluídas</th><th>Último agendamento</th></tr>
      {client_rows}</table></div></section>
    <section class="card"><h2>WhatsApp</h2>
      <p class="muted">Evolution API: <b>{evo_state}</b> · lembretes automáticos 24h e 2h antes.<br>
      URL: <b>{esc(EVO_URL or '—')}</b> · Instância: <b>{esc(EVO_INSTANCE or '—')}</b> ·
      Apikey: <b>{'definida (' + str(len(EVO_KEY)) + ' caracteres)' if EVO_KEY else 'não definida'}</b></p>
      <form method="post" action="/admin/evo-check" style="display:inline">{hidden()}
        <button class="btn ghost">Diagnosticar conexão com a Evolution</button>
      </form>
      <form method="post" action="/admin/test">{hidden()}
        <label>Seu número (com DDD)</label><input name="phone" required>
        <button class="btn" style="margin-top:14px">Enviar mensagem de teste</button>
      </form>
      <h3 style="margin-top:22px">Últimas mensagens</h3>
      <div style="overflow-x:auto"><table>{log_rows or "<tr><td class='muted'>Nada ainda.</td></tr>"}</table></div>
    </section>"""

    body = f"""
    <header class="topbar"><div class="logo">✂ {esc(BUSINESS_NAME)}</div>
      <nav class="nav"><span class="muted">Olá, <b>{esc(user['username'])}</b>
        ({'administrador' if is_admin else 'barbeiro'})</span>
        <a class="btn small ghost" href="/">Página pública</a>
        <form method="post" action="/admin/logout" style="display:inline">{hidden()}
          <button class="btn small ghost">Sair</button></form></nav></header>
    {'<div class="ok">' + esc(message) + '</div>' if message else ''}
    <div class="stats">
      <div class="stat"><b>{len(today)}</b>horários hoje</div>
      <div class="stat"><b>{len(confirmed)}</b>confirmados</div>
      <div class="stat"><b>{len(pending)}</b>aguardando confirmação</div>
      <div class="stat"><b>{money(revenue)}</b>receita do mês (concluídos)</div>
      <div class="stat"><b>{no_shows}</b>faltas no mês</div>
    </div>
    <section class="card"><h2>Agendamentos</h2>
      <form method="get" action="/admin"><div class="row">
        <div><label>Data</label><input type="date" name="date" value="{esc(filters.get('date',''))}"></div>
        <div><label>Status</label><select name="status">{status_options}</select></div>
        {'<div><label>Barbeiro</label><select name="barber_id">' + filter_barber_options + '</select></div>' if is_admin else ''}
        <div><label>Buscar cliente/telefone</label><input name="q" value="{esc(filters.get('q',''))}"></div>
      </div><button class="btn small" style="margin-top:14px">Filtrar</button>
      <a class="btn small ghost" href="/admin">Limpar</a></form>
      <div style="overflow-x:auto;margin-top:14px"><table>{rows}</table></div></section>
    <section class="card"><h2>Novo agendamento manual</h2>
      <form method="post" action="/admin/book">{hidden()}
        <div class="row">
          <div><label>Serviço</label><select name="service_id">{service_options}</select></div>
          <div><label>Barbeiro</label><select name="barber_id">
            {'<option value="0">Primeiro disponível</option>' + barber_options if is_admin else barber_options}
          </select></div></div>
        <div class="row"><div><label>Data</label><input type="date" name="date" required></div>
        <div><label>Hora</label><input type="time" name="time" step="{SLOT_MINUTES*60}" required></div></div>
        <label>Nome do cliente</label><input name="customer_name" required>
        <label>WhatsApp (com DDD)</label><input name="phone" required>
        <button class="btn" style="margin-top:16px">Agendar e enviar confirmação</button>
      </form></section>
    {admin_sections}
    <section class="card"><h2>Minha senha</h2>
      <form method="post" action="/admin/password">{hidden()}
        <div class="row">
          <div><label>Senha atual</label><input type="password" name="current" required></div>
          <div><label>Nova senha</label><input type="password" name="new" required minlength="6"></div></div>
        <button class="btn" style="margin-top:16px">Trocar minha senha</button>
      </form></section>"""
    return page("Painel", body)


# ---------------------------------------------------------------- webhook
def extract_webhook_message(payload):
    """Retorna (telefone, texto, jid_bruto). Suporta remoteJidAlt (LID do WhatsApp)."""
    data = payload.get("data") or payload
    if isinstance(data, list):
        data = data[0] if data else {}
    key = data.get("key") or {}
    if key.get("fromMe"):
        return None, None, "fromMe"
    candidates = [key.get("remoteJidAlt"), data.get("remoteJidAlt"),
                  key.get("participantAlt"), key.get("remoteJid"),
                  data.get("remoteJid"), key.get("participant")]
    phone, raw_jid = None, ""
    for jid in candidates:
        if not jid or str(jid).endswith("@g.us"):
            continue
        raw_jid = raw_jid or str(jid)
        phone = normalize_phone(str(jid).split("@")[0].split(":")[0])
        if phone:
            raw_jid = str(jid)
            break
    message = data.get("message") or {}
    text = (message.get("conversation")
            or (message.get("extendedTextMessage") or {}).get("text")
            or data.get("text") or "")
    return phone, text.strip(), raw_jid

def handle_whatsapp_reply(phone, text):
    normalized = re.sub(r"[^a-z0-9 ]", "", text.lower()).strip()
    if normalized in ("sair", "parar", "stop"):
        with DB_LOCK, db() as conn:
            conn.execute("INSERT OR REPLACE INTO opt_outs(phone,created_at) VALUES(?,?)",
                         (phone, now().isoformat()))
        log_message(None, phone, "webhook", "opt_out", text[:100])
        return
    if normalized in ("1", "confirmar", "confirmo", "sim"):
        new_status, reply = "confirmed", "Perfeito, horário confirmado! Até lá ✅"
    elif normalized in ("2", "cancelar", "cancelo", "nao"):
        new_status, reply = "cancelled", "Horário cancelado. Quando quiser, é só agendar de novo pelo link."
    else:
        log_message(None, phone, "webhook", "ignored", text[:100])
        return
    with DB_LOCK, db() as conn:
        appt = conn.execute(
            "SELECT * FROM appointments WHERE phone=? AND status IN ('pending','confirmed')"
            " AND starts_at>? ORDER BY starts_at LIMIT 1", (phone, now().isoformat())).fetchone()
        if not appt:
            # tolera diferença do 9º dígito: compara os últimos 8 dígitos
            suffix = phone[-8:]
            appt = conn.execute(
                "SELECT * FROM appointments WHERE phone LIKE ?"
                " AND status IN ('pending','confirmed') AND starts_at>?"
                " ORDER BY starts_at LIMIT 1", ("%" + suffix, now().isoformat())).fetchone()
        if appt:
            conn.execute("UPDATE appointments SET status=? WHERE id=?", (new_status, appt["id"]))
    if appt:
        log_message(appt["id"], phone, "webhook", new_status, text[:100])
        send_whatsapp(appt["phone"], reply, "reply", appt["id"])
    else:
        log_message(None, phone, "webhook", "no_match",
                    f"resposta '{text[:50]}' sem agendamento futuro para este número")
        send_whatsapp(phone, "Não encontrei um agendamento futuro para este número. "
                             "Se você agendou com outro telefone, responda por ele.", "reply")

# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "AgendaBarbearia/2.0"

    def log_message(self, fmt, *args):
        print(f"{self.client_address[0]} {fmt % args}")

    def send_html(self, content, status=200, headers=None):
        body = content.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, data, status=200):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def redirect(self, location, headers=None):
        self.send_response(303)
        self.send_header("Location", location)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()

    def form(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(min(length, 100_000)).decode(errors="replace")
        return {k: v[0] for k, v in urllib.parse.parse_qs(raw).items()}

    def current_user(self):
        jar = cookies.SimpleCookie(self.headers.get("Cookie", ""))
        morsel = jar.get("session")
        user_id = session_user_id(morsel.value if morsel else "")
        if not user_id:
            return None, ""
        with db() as conn:
            user = conn.execute("SELECT * FROM users WHERE id=? AND active=1", (user_id,)).fetchone()
        return (user, morsel.value) if user else (None, "")

    def rate_limited(self, limit=20, window=600):
        current = time.time()
        hits = [t for t in RATE.get(self.client_address[0], []) if current - t < window]
        hits.append(current)
        RATE[self.client_address[0]] = hits
        return len(hits) > limit

    def require_user(self, form=None, admin_only=False):
        user, session = self.current_user()
        if not user:
            self.redirect("/admin/login")
            return None, ""
        if form is not None and not hmac.compare_digest(form.get("csrf", ""), csrf_token(session)):
            self.send_html(page("Erro", "<div class='erro'>Sessão expirada. Recarregue a página.</div>"), 403)
            return None, ""
        if admin_only and user["role"] != "admin":
            self.redirect("/admin?msg=" + urllib.parse.quote("Seu usuário não tem acesso a essa área."))
            return None, ""
        return user, session

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        if parsed.path == "/health":
            return self.send_json({"ok": True, "business": BUSINESS_NAME})
        if parsed.path == "/":
            return self.send_html(booking_page())
        if parsed.path == "/api/slots":
            with db() as conn:
                service = conn.execute("SELECT * FROM services WHERE id=? AND active=1",
                                       (query.get("service_id", ""),)).fetchone()
            barber_id = int(query["barber_id"]) if query.get("barber_id", "").isdigit() and int(query["barber_id"]) > 0 else None
            slots = [s.strftime("%H:%M") for s in available_slots(query.get("date", ""), service, barber_id)] if service else []
            return self.send_json({"slots": slots})
        if parsed.path == "/admin/login":
            user, _ = self.current_user()
            return self.redirect("/admin") if user else self.send_html(login_page())
        if parsed.path == "/admin":
            user, session = self.require_user()
            if user:
                return self.send_html(admin_page(user, csrf_token(session), query.get("msg", ""), query))
            return
        return self.send_html(page("Não encontrado", "<h1>Página não encontrada</h1>"), 404)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}

        if parsed.path == "/webhook/evolution" or parsed.path.startswith("/webhook/evolution/"):
            provided = (query.get("secret", "") or self.headers.get("x-webhook-secret", "")).split("/")[0]
            if WEBHOOK_SECRET and not hmac.compare_digest(provided, WEBHOOK_SECRET):
                log_message(None, "", "webhook", "bad_secret", "segredo do webhook não confere")
                return self.send_json({"ok": False}, 403)
            length = int(self.headers.get("Content-Length") or 0)
            try:
                payload = json.loads(self.rfile.read(min(length, 500_000)) or b"{}")
            except json.JSONDecodeError:
                return self.send_json({"ok": False}, 400)
            phone, text, raw_jid = extract_webhook_message(payload)
            if phone and text:
                log_message(None, phone, "webhook", "received", text[:100])
                threading.Thread(target=handle_whatsapp_reply, args=(phone, text), daemon=True).start()
            elif raw_jid != "fromMe":
                log_message(None, phone or "", "webhook", "unparsed",
                            f"jid={raw_jid} evento={payload.get('event', '')}")
            return self.send_json({"ok": True})

        form = self.form()

        if parsed.path == "/book":
            if self.rate_limited():
                return self.send_html(booking_page("Muitas tentativas. Aguarde alguns minutos.", form), 429)
            appt, error = create_appointment(
                form.get("service_id"), form.get("barber_id"), form.get("customer_name", ""),
                form.get("phone", ""), form.get("date", ""), form.get("time", ""),
                form.get("consent") == "1")
            if error:
                return self.send_html(booking_page(error, form), 400)
            threading.Thread(target=send_whatsapp,
                             args=(appt["phone"], msg_confirmation(appt), "confirmation", appt["id"]),
                             daemon=True).start()
            body = f"""<div class="card ok" style="margin-top:40px"><h1 style="font-size:34px">Horário reservado ✅</h1>
              <p><b>{esc(appt['service_name'])}</b>{esc(_with_barber(appt))}<br>
              {esc(fmt_dt(parse_dt(appt['starts_at'])))} · {esc(BUSINESS_NAME)}</p>
              <p>Enviamos a confirmação para o seu WhatsApp. Responda <b>1</b> por lá para confirmar.</p>
              <p><a class="btn" href="/">Voltar</a></p></div>"""
            return self.send_html(page("Reservado", body))

        if parsed.path == "/admin/login":
            if self.rate_limited(limit=10):
                return self.send_html(login_page("Muitas tentativas. Aguarde alguns minutos."), 429)
            username = form.get("username", "").strip().lower()
            with db() as conn:
                user = conn.execute("SELECT * FROM users WHERE username=? AND active=1", (username,)).fetchone()
            if user and check_password(form.get("password", ""), user["password_hash"]):
                cookie = f"session={make_session(user['id'])}; Path=/; HttpOnly; SameSite=Lax; Max-Age={7*24*3600}"
                return self.redirect("/admin", {"Set-Cookie": cookie})
            return self.send_html(login_page("Usuário ou senha incorretos."), 401)

        if parsed.path.startswith("/admin/"):
            admin_only = parsed.path in ("/admin/service", "/admin/service/toggle", "/admin/barber",
                                         "/admin/barber/toggle", "/admin/block", "/admin/block/delete",
                                         "/admin/user", "/admin/user/toggle", "/admin/user/reset",
                                         "/admin/test", "/admin/evo-check")
            user, _ = self.require_user(form, admin_only=admin_only)
            if not user:
                return
            is_admin = user["role"] == "admin"
            msg = lambda text: self.redirect("/admin?msg=" + urllib.parse.quote(text))

            if parsed.path == "/admin/logout":
                return self.redirect("/admin/login",
                                     {"Set-Cookie": "session=; Path=/; HttpOnly; Max-Age=0"})
            if parsed.path == "/admin/status":
                status = form.get("status")
                if status in STATUS_LABEL:
                    with DB_LOCK, db() as conn:
                        if is_admin:
                            conn.execute("UPDATE appointments SET status=? WHERE id=?", (status, form.get("id")))
                        else:
                            conn.execute("UPDATE appointments SET status=? WHERE id=? AND barber_id=?",
                                         (status, form.get("id"), user["barber_id"]))
                    if status == "completed":
                        threading.Thread(target=run_reminders, daemon=True).start()
                return msg("Agendamento atualizado.")
            if parsed.path == "/admin/book":
                barber_id = form.get("barber_id") if is_admin else str(user["barber_id"] or "")
                appt, error = create_appointment(
                    form.get("service_id"), barber_id, form.get("customer_name", ""),
                    form.get("phone", ""), form.get("date", ""), form.get("time", ""), True)
                if error:
                    return msg(error)
                threading.Thread(target=send_whatsapp,
                                 args=(appt["phone"], msg_confirmation(appt), "confirmation", appt["id"]),
                                 daemon=True).start()
                return msg("Agendamento criado e confirmação enviada.")
            if parsed.path == "/admin/password":
                if not check_password(form.get("current", ""), user["password_hash"]):
                    return msg("Senha atual incorreta.")
                if len(form.get("new", "")) < 6:
                    return msg("A nova senha precisa de pelo menos 6 caracteres.")
                with DB_LOCK, db() as conn:
                    conn.execute("UPDATE users SET password_hash=? WHERE id=?",
                                 (hash_password(form["new"]), user["id"]))
                return msg("Senha trocada com sucesso.")
            if parsed.path == "/admin/service":
                try:
                    duration = max(5, int(form.get("duration_min", "45")))
                    price_cents = int(round(float(form.get("price", "0").replace(",", ".")) * 100))
                except ValueError:
                    return msg("Dados do serviço inválidos.")
                if form.get("name", "").strip():
                    with DB_LOCK, db() as conn:
                        conn.execute("INSERT INTO services(name,description,duration_min,price_cents)"
                                     " VALUES(?,?,?,?)",
                                     (form["name"].strip(), form.get("description", "").strip(),
                                      duration, price_cents))
                return msg("Serviço adicionado.")
            if parsed.path == "/admin/service/toggle":
                with DB_LOCK, db() as conn:
                    conn.execute("UPDATE services SET active=1-active WHERE id=?", (form.get("id"),))
                return msg("Serviço atualizado.")
            if parsed.path == "/admin/barber":
                if form.get("name", "").strip():
                    with DB_LOCK, db() as conn:
                        conn.execute("INSERT INTO barbers(name,specialty,bio) VALUES(?,?,?)",
                                     (form["name"].strip(), form.get("specialty", "").strip(),
                                      form.get("bio", "").strip()))
                return msg("Barbeiro adicionado.")
            if parsed.path == "/admin/barber/toggle":
                with DB_LOCK, db() as conn:
                    conn.execute("UPDATE barbers SET active=1-active WHERE id=?", (form.get("id"),))
                return msg("Barbeiro atualizado.")
            if parsed.path == "/admin/block":
                try:
                    starts = datetime.fromisoformat(form["starts_at"]).replace(tzinfo=TZ)
                    ends = datetime.fromisoformat(form["ends_at"]).replace(tzinfo=TZ)
                except (KeyError, ValueError):
                    return msg("Datas do bloqueio inválidas.")
                if ends <= starts:
                    return msg("O fim do bloqueio precisa ser depois do início.")
                barber_id = int(form["barber_id"]) if form.get("barber_id", "").isdigit() and int(form["barber_id"]) > 0 else None
                with DB_LOCK, db() as conn:
                    conn.execute("INSERT INTO time_blocks(barber_id,starts_at,ends_at,reason) VALUES(?,?,?,?)",
                                 (barber_id, starts.isoformat(), ends.isoformat(), form.get("reason", "").strip()))
                return msg("Horário bloqueado.")
            if parsed.path == "/admin/block/delete":
                with DB_LOCK, db() as conn:
                    conn.execute("DELETE FROM time_blocks WHERE id=?", (form.get("id"),))
                return msg("Bloqueio removido.")
            if parsed.path == "/admin/user":
                username = form.get("username", "").strip().lower()
                role = form.get("role") if form.get("role") in ("admin", "barber") else "barber"
                barber_id = int(form["barber_id"]) if form.get("barber_id", "").isdigit() and int(form["barber_id"]) > 0 else None
                if not re.fullmatch(r"[a-z0-9._-]{3,30}", username):
                    return msg("Usuário inválido: use letras, números, ponto, hífen ou underline (3 a 30).")
                if len(form.get("password", "")) < 6:
                    return msg("A senha precisa de pelo menos 6 caracteres.")
                if role == "barber" and not barber_id:
                    return msg("Vincule o usuário a um barbeiro.")
                try:
                    with DB_LOCK, db() as conn:
                        conn.execute("INSERT INTO users(username,password_hash,role,barber_id,created_at)"
                                     " VALUES(?,?,?,?,?)",
                                     (username, hash_password(form["password"]), role, barber_id,
                                      now().isoformat()))
                except sqlite3.IntegrityError:
                    return msg("Já existe um usuário com esse nome.")
                return msg(f"Usuário {username} criado.")
            if parsed.path == "/admin/user/toggle":
                if str(user["id"]) == form.get("id"):
                    return msg("Você não pode desativar o próprio usuário.")
                with DB_LOCK, db() as conn:
                    conn.execute("UPDATE users SET active=1-active WHERE id=?", (form.get("id"),))
                return msg("Usuário atualizado.")
            if parsed.path == "/admin/user/reset":
                if len(form.get("password", "")) < 6:
                    return msg("A nova senha precisa de pelo menos 6 caracteres.")
                with DB_LOCK, db() as conn:
                    conn.execute("UPDATE users SET password_hash=? WHERE id=?",
                                 (hash_password(form["password"]), form.get("id")))
                return msg("Senha redefinida.")
            if parsed.path == "/admin/evo-check":
                return msg(evo_diagnostic())
            if parsed.path == "/admin/test":
                phone = normalize_phone(form.get("phone", ""))
                if not phone:
                    return msg("Número inválido.")
                ok = send_whatsapp(phone, f"Teste da {BUSINESS_NAME} ✅ Se chegou, a Evolution API está funcionando.", "test")
                return msg("Mensagem de teste enviada." if ok else "Falha no envio. Veja o log de mensagens.")

        return self.send_html(page("Não encontrado", "<h1>Página não encontrada</h1>"), 404)

def main():
    init_db()
    if ADMIN_PASSWORD == "admin123" or SECRET_KEY == "troque-esta-chave-secreta":
        print("AVISO: troque ADMIN_PASSWORD e SECRET_KEY nas variáveis de ambiente!")
    if not (EVO_URL and EVO_KEY and EVO_INSTANCE):
        print("AVISO: Evolution API não configurada — mensagens em modo demonstração (só log).")
    threading.Thread(target=scheduler_loop, daemon=True).start()
    print(f"{BUSINESS_NAME} rodando na porta {PORT}")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()

if __name__ == "__main__":
    main()
