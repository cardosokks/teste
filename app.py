#!/usr/bin/env python3
"""
Agenda WhatsApp — agendamento + confirmação + lembretes anti-falta.
Zero dependências: só biblioteca padrão do Python 3.11+.
Integra com Evolution API (POST /message/sendText/{instance}, header apikey).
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
from datetime import datetime, timedelta, timezone
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

# ---------------------------------------------------------------- config
def env(name, default=""):
    return os.environ.get(name, default).strip()

BUSINESS_NAME = env("BUSINESS_NAME", "Minha Empresa")
TZ = ZoneInfo(env("BUSINESS_TIMEZONE", "America/Sao_Paulo"))
PORT = int(env("PORT", "8000"))
DB_PATH = env("DATABASE_PATH", "/data/app.db")
ADMIN_PASSWORD = env("ADMIN_PASSWORD", "admin123")
SECRET_KEY = env("SECRET_KEY", "troque-esta-chave-secreta")
EVO_URL = env("EVOLUTION_API_URL").rstrip("/")
EVO_KEY = env("EVOLUTION_API_KEY")
EVO_INSTANCE = env("EVOLUTION_INSTANCE")
WEBHOOK_SECRET = env("WEBHOOK_SECRET")
GOOGLE_REVIEW_URL = env("GOOGLE_REVIEW_URL")
DRY_RUN = env("DRY_RUN_WHATSAPP", "").lower() in ("1", "true", "sim")
OPEN_HOUR = int(env("OPEN_HOUR", "9"))
CLOSE_HOUR = int(env("CLOSE_HOUR", "18"))
SLOT_MINUTES = int(env("SLOT_MINUTES", "30"))
# 0=segunda ... 6=domingo
WORK_DAYS = {int(d) for d in env("WORK_DAYS", "0,1,2,3,4,5").split(",") if d.strip().isdigit()}

DB_LOCK = threading.Lock()
RATE = {}  # ip -> [timestamps]

# ---------------------------------------------------------------- banco
def db():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn

def init_db():
    with DB_LOCK, db() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS services(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            duration_min INTEGER NOT NULL DEFAULT 60,
            price_cents INTEGER NOT NULL DEFAULT 0,
            active INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS appointments(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            service_id INTEGER REFERENCES services(id),
            service_name TEXT NOT NULL,
            duration_min INTEGER NOT NULL,
            customer_name TEXT NOT NULL,
            phone TEXT NOT NULL,
            starts_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            consent INTEGER NOT NULL DEFAULT 0,
            notes TEXT DEFAULT '',
            reminder_24_sent_at TEXT,
            reminder_2_sent_at TEXT,
            review_sent_at TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_appt_start ON appointments(starts_at);
        CREATE INDEX IF NOT EXISTS idx_appt_phone ON appointments(phone);
        CREATE TABLE IF NOT EXISTS messages_log(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            appointment_id INTEGER,
            phone TEXT, kind TEXT, status TEXT, detail TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS opt_outs(phone TEXT PRIMARY KEY, created_at TEXT NOT NULL);
        """)
        if conn.execute("SELECT COUNT(*) c FROM services").fetchone()["c"] == 0:
            conn.executemany(
                "INSERT INTO services(name,duration_min,price_cents) VALUES(?,?,?)",
                [("Corte de cabelo", 45, 5000), ("Barba", 30, 3500),
                 ("Avaliação / Consulta", 60, 0)])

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
    """Retorna número BR só com dígitos e DDI 55, ou None se inválido."""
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

# ---------------------------------------------------------------- WhatsApp
def log_message(appointment_id, phone, kind, status, detail=""):
    with DB_LOCK, db() as conn:
        conn.execute(
            "INSERT INTO messages_log(appointment_id,phone,kind,status,detail,created_at)"
            " VALUES(?,?,?,?,?,?)",
            (appointment_id, phone, kind, status, str(detail)[:500], now().isoformat()))

def is_opted_out(phone):
    with db() as conn:
        return conn.execute("SELECT 1 FROM opt_outs WHERE phone=?", (phone,)).fetchone() is not None

def send_whatsapp(phone, text, kind="message", appointment_id=None):
    """Envia via Evolution API. Sem config ou DRY_RUN: só registra no log."""
    if is_opted_out(phone):
        log_message(appointment_id, phone, kind, "opt_out")
        return False
    if DRY_RUN or not (EVO_URL and EVO_KEY and EVO_INSTANCE):
        print(f"[dry-run] WhatsApp -> {phone}: {text[:120]}")
        log_message(appointment_id, phone, kind, "dry_run", text[:200])
        return True
    url = f"{EVO_URL}/message/sendText/{urllib.parse.quote(EVO_INSTANCE)}"
    payload = json.dumps({"number": phone, "text": text,
                          "delay": 1200, "linkPreview": False}).encode()
    req = urllib.request.Request(url, data=payload, method="POST", headers={
        "Content-Type": "application/json", "apikey": EVO_KEY})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = resp.read().decode(errors="replace")
        log_message(appointment_id, phone, kind, "sent", body[:200])
        return True
    except Exception as exc:  # rede, 4xx/5xx da Evolution, etc.
        detail = exc.read().decode(errors="replace")[:300] if isinstance(exc, urllib.error.HTTPError) else str(exc)
        print(f"[whatsapp] falha para {phone}: {detail}")
        log_message(appointment_id, phone, kind, "error", detail)
        return False

def msg_confirmation(appt):
    start = parse_dt(appt["starts_at"])
    return (f"Olá, {appt['customer_name'].split()[0]}! Seu horário na *{BUSINESS_NAME}* "
            f"foi reservado ✅\n\n*{appt['service_name']}*\n📅 {fmt_dt(start)}\n\n"
            f"Responda *1* para confirmar ou *2* para cancelar.\n"
            f"Para não receber lembretes, responda SAIR.")

def msg_reminder(appt, quando):
    start = parse_dt(appt["starts_at"])
    return (f"Lembrete da *{BUSINESS_NAME}* ⏰\n\n"
            f"{appt['customer_name'].split()[0]}, seu horário de *{appt['service_name']}* "
            f"é {quando}, {fmt_dt(start)}.\n\n"
            f"Responda *1* para confirmar ou *2* para cancelar.")

def msg_review(appt):
    return (f"Obrigado pela visita à *{BUSINESS_NAME}*, {appt['customer_name'].split()[0]}! 🙏\n\n"
            f"Se puder, deixe sua avaliação — ajuda demais:\n{GOOGLE_REVIEW_URL}")

# ---------------------------------------------------------------- agendamento
def available_slots(date_str, service):
    try:
        day = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=TZ)
    except ValueError:
        return []
    if day.weekday() not in WORK_DAYS or day.date() < now().date():
        return []
    duration = timedelta(minutes=service["duration_min"])
    with db() as conn:
        rows = conn.execute(
            "SELECT starts_at, duration_min FROM appointments"
            " WHERE status IN ('pending','confirmed') AND starts_at LIKE ?",
            (date_str + "%",)).fetchall()
    busy = [(parse_dt(r["starts_at"]),
             parse_dt(r["starts_at"]) + timedelta(minutes=r["duration_min"])) for r in rows]
    slots, cursor = [], day.replace(hour=OPEN_HOUR, minute=0)
    closing = day.replace(hour=CLOSE_HOUR, minute=0)
    while cursor + duration <= closing:
        end = cursor + duration
        if cursor > now() + timedelta(minutes=30) and not any(cursor < b_end and end > b_start for b_start, b_end in busy):
            slots.append(cursor)
        cursor += timedelta(minutes=SLOT_MINUTES)
    return slots

def create_appointment(service_id, customer_name, phone_raw, date_str, time_str, consent, notes=""):
    """Retorna (appointment_row, erro)."""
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
    if start not in available_slots(date_str, service):
        return None, "Esse horário acabou de ser ocupado ou não está disponível. Escolha outro."
    with DB_LOCK, db() as conn:
        # reconfere conflito dentro do lock para evitar dupla reserva
        end = start + timedelta(minutes=service["duration_min"])
        for r in conn.execute(
                "SELECT starts_at, duration_min FROM appointments"
                " WHERE status IN ('pending','confirmed') AND starts_at LIKE ?", (date_str + "%",)):
            other_start = parse_dt(r["starts_at"])
            if start < other_start + timedelta(minutes=r["duration_min"]) and end > other_start:
                return None, "Esse horário acabou de ser ocupado. Escolha outro."
        cur = conn.execute(
            "INSERT INTO appointments(service_id,service_name,duration_min,customer_name,"
            "phone,starts_at,status,consent,notes,created_at) VALUES(?,?,?,?,?,?,'pending',1,?,?)",
            (service["id"], service["name"], service["duration_min"], customer_name.strip(),
             phone, start.isoformat(), notes.strip(), now().isoformat()))
        conn.execute("DELETE FROM opt_outs WHERE phone=?", (phone,))
        appt = conn.execute("SELECT * FROM appointments WHERE id=?", (cur.lastrowid,)).fetchone()
    return appt, None

# ---------------------------------------------------------------- scheduler
def claim_and_send(appt, column, text, kind):
    """Marca como enviado antes de enviar (evita duplicar); desfaz se falhar."""
    with DB_LOCK, db() as conn:
        cur = conn.execute(
            f"UPDATE appointments SET {column}=? WHERE id=? AND {column} IS NULL",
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
        if (appt["status"] == "completed" and GOOGLE_REVIEW_URL
                and not appt["review_sent_at"] and start < current):
            claim_and_send(appt, "review_sent_at", msg_review(appt), "review")

def scheduler_loop():
    while True:
        try:
            run_reminders()
        except Exception as exc:
            print(f"[scheduler] erro: {exc}")
        time.sleep(60)


# ---------------------------------------------------------------- páginas
CSS = """
*{box-sizing:border-box}body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;
margin:0;background:#f4f6f5;color:#17211c}main{max-width:720px;margin:0 auto;padding:24px 16px 48px}
.card{background:#fff;border:1px solid #e2e8e4;border-radius:16px;padding:22px;margin:16px 0;
box-shadow:0 2px 10px rgba(0,0,0,.04)}h1{font-size:26px;margin:8px 0}h2{font-size:18px;margin:0 0 14px}
label{display:block;font-weight:600;margin:14px 0 6px}input,select,textarea{width:100%;padding:12px;
border:1px solid #cbd5cf;border-radius:10px;font-size:16px;background:#fff}
button{background:#128c4b;color:#fff;border:0;border-radius:10px;padding:13px 18px;font-size:16px;
font-weight:700;cursor:pointer;width:100%;margin-top:18px}button.small{width:auto;padding:7px 12px;
font-size:13px;margin:2px}button.ghost{background:#eef2ef;color:#17211c}button.danger{background:#c0392b}
.erro{background:#fdecea;border:1px solid #f5c6c0;padding:12px;border-radius:10px}
.ok{background:#e8f7ee;border:1px solid #bfe6cd;padding:12px;border-radius:10px}
.muted{color:#5c6b62}.row{display:flex;gap:12px;flex-wrap:wrap}.row>*{flex:1}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:12px}
.stat{background:#fff;border:1px solid #e2e8e4;border-radius:14px;padding:16px}.stat b{font-size:26px;display:block}
table{width:100%;border-collapse:collapse;font-size:14px}td,th{padding:9px 6px;border-bottom:1px solid #edf1ee;text-align:left;vertical-align:top}
.badge{padding:2px 8px;border-radius:99px;background:#eef2ef;font-size:12px;font-weight:700;white-space:nowrap}
.check{display:flex;gap:10px;align-items:flex-start;font-weight:400}.check input{width:auto;margin-top:4px}
a{color:#0b6e39}footer{text-align:center;color:#8a978e;font-size:13px;margin-top:24px}
"""

def page(title, body):
    return (f"<!doctype html><html lang='pt-BR'><head><meta charset='utf-8'>"
            f"<meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>{esc(title)} · {esc(BUSINESS_NAME)}</title><style>{CSS}</style></head>"
            f"<body><main>{body}<footer>{esc(BUSINESS_NAME)} · agendamento online</footer>"
            f"</main></body></html>")

def booking_page(error="", values=None):
    values = values or {}
    with db() as conn:
        services = conn.execute("SELECT * FROM services WHERE active=1 ORDER BY name").fetchall()
    options = "".join(
        f"<option value='{s['id']}' data-duration='{s['duration_min']}'>"
        f"{esc(s['name'])} · {s['duration_min']} min"
        f"{' · ' + money(s['price_cents']) if s['price_cents'] else ''}</option>"
        for s in services)
    today = now().date().isoformat()
    body = f"""
    <h1>{esc(BUSINESS_NAME)}</h1>
    <p class="muted">Escolha o serviço e o horário. Você recebe a confirmação e os lembretes no WhatsApp.</p>
    {'<div class="erro">' + esc(error) + '</div>' if error else ''}
    <form class="card" method="post" action="/book">
      <label>Serviço</label><select name="service_id" id="service" required>{options}</select>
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
      <button type="submit">Reservar horário</button>
    </form>
    <script>
    const service=document.getElementById('service'),date=document.getElementById('date'),
          time=document.getElementById('time');
    async function loadSlots(){{
      time.innerHTML='<option value="">Carregando…</option>';
      const r=await fetch(`/api/slots?date=${{date.value}}&service_id=${{service.value}}`);
      const data=await r.json();
      time.innerHTML=data.slots.length
        ? data.slots.map(s=>`<option value="${{s}}">${{s}}</option>`).join('')
        : '<option value="">Sem horários livres neste dia</option>';
    }}
    service.onchange=date.onchange=loadSlots; loadSlots();
    </script>"""
    return page("Agendar", body)

STATUS_LABEL = {"pending": "aguardando", "confirmed": "confirmado", "cancelled": "cancelado",
                "completed": "concluído", "no_show": "faltou"}

def admin_page(csrf, message=""):
    current = now()
    with db() as conn:
        appts = conn.execute(
            "SELECT * FROM appointments WHERE starts_at>=? ORDER BY starts_at LIMIT 100",
            ((current - timedelta(days=1)).isoformat(),)).fetchall()
        services = conn.execute("SELECT * FROM services ORDER BY name").fetchall()
        logs = conn.execute("SELECT * FROM messages_log ORDER BY id DESC LIMIT 15").fetchall()
    today = [a for a in appts if parse_dt(a["starts_at"]).date() == current.date()
             and a["status"] in ("pending", "confirmed")]
    confirmed = [a for a in appts if a["status"] == "confirmed"]
    pending = [a for a in appts if a["status"] == "pending"]
    def actions(a):
        btns = ""
        for status, label in [("confirmed", "Confirmar"), ("completed", "Concluir"),
                              ("no_show", "Faltou"), ("cancelled", "Cancelar")]:
            if a["status"] != status:
                cls = "small danger" if status == "cancelled" else "small ghost"
                btns += (f"<form method='post' action='/admin/status' style='display:inline'>"
                         f"<input type='hidden' name='csrf' value='{csrf}'>"
                         f"<input type='hidden' name='id' value='{a['id']}'>"
                         f"<input type='hidden' name='status' value='{status}'>"
                         f"<button class='{cls}'>{label}</button></form>")
        return btns
    rows = "".join(
        f"<tr><td><b>{esc(fmt_dt(parse_dt(a['starts_at'])))}</b><br>"
        f"<span class='badge'>{STATUS_LABEL.get(a['status'], a['status'])}</span></td>"
        f"<td><b>{esc(a['customer_name'])}</b><br>{esc(a['service_name'])}<br>"
        f"<span class='muted'>{esc(a['phone'])}</span></td><td>{actions(a)}</td></tr>"
        for a in appts) or "<tr><td colspan='3' class='muted'>Nenhum agendamento ainda.</td></tr>"
    service_rows = "".join(
        f"<tr><td>{esc(s['name'])}</td><td>{s['duration_min']} min</td>"
        f"<td>{money(s['price_cents']) if s['price_cents'] else '—'}</td>"
        f"<td>{'ativo' if s['active'] else 'inativo'}</td>"
        f"<td><form method='post' action='/admin/service/toggle'>"
        f"<input type='hidden' name='csrf' value='{csrf}'>"
        f"<input type='hidden' name='id' value='{s['id']}'>"
        f"<button class='small ghost'>{'Desativar' if s['active'] else 'Ativar'}</button>"
        f"</form></td></tr>" for s in services)
    service_options = "".join(f"<option value='{s['id']}'>{esc(s['name'])}</option>"
                               for s in services if s["active"])
    log_rows = "".join(
        f"<tr><td>{esc(l['created_at'][:16].replace('T',' '))}</td><td>{esc(l['kind'])}</td>"
        f"<td>{esc(l['phone'])}</td><td>{esc(l['status'])}</td></tr>" for l in logs)
    evo_state = "configurada" if (EVO_URL and EVO_KEY and EVO_INSTANCE and not DRY_RUN) else "modo demonstração (não envia)"
    body = f"""
    <h1>Painel · {esc(BUSINESS_NAME)}</h1>
    <p class="muted">Evolution API: <b>{evo_state}</b> · lembretes automáticos 24h e 2h antes ·
    <a href="/">página de agendamento</a></p>
    {'<div class="ok">' + esc(message) + '</div>' if message else ''}
    <div class="stats">
      <div class="stat"><b>{len(today)}</b>hoje</div>
      <div class="stat"><b>{len(confirmed)}</b>confirmados</div>
      <div class="stat"><b>{len(pending)}</b>aguardando confirmação</div>
    </div>
    <section class="card"><h2>Agendamentos</h2>
      <div style="overflow-x:auto"><table>{rows}</table></div></section>
    <section class="card"><h2>Novo agendamento manual</h2>
      <form method="post" action="/admin/book">
        <input type="hidden" name="csrf" value="{csrf}">
        <label>Serviço</label><select name="service_id">{service_options}</select>
        <div class="row"><div><label>Data</label><input type="date" name="date" required></div>
        <div><label>Hora</label><input type="time" name="time" step="{SLOT_MINUTES*60}" required></div></div>
        <label>Nome do cliente</label><input name="customer_name" required>
        <label>WhatsApp (com DDD)</label><input name="phone" required>
        <button>Agendar e enviar confirmação</button>
      </form></section>
    <section class="card"><h2>Serviços</h2>
      <div style="overflow-x:auto"><table>{service_rows}</table></div>
      <form method="post" action="/admin/service">
        <input type="hidden" name="csrf" value="{csrf}">
        <div class="row"><div><label>Nome</label><input name="name" required></div>
        <div><label>Duração (min)</label><input name="duration_min" type="number" value="60" min="5" required></div>
        <div><label>Preço (R$)</label><input name="price" type="number" step="0.01" min="0" value="0"></div></div>
        <button>Adicionar serviço</button>
      </form></section>
    <section class="card"><h2>Testar WhatsApp</h2>
      <form method="post" action="/admin/test">
        <input type="hidden" name="csrf" value="{csrf}">
        <label>Seu número (com DDD)</label><input name="phone" required>
        <button>Enviar mensagem de teste</button>
      </form></section>
    <section class="card"><h2>Últimas mensagens</h2>
      <div style="overflow-x:auto"><table>{log_rows or "<tr><td class='muted'>Nada ainda.</td></tr>"}</table></div>
    </section>"""
    return page("Painel", body)

def login_page(error=""):
    body = f"""<h1>Painel</h1>
    {'<div class="erro">' + esc(error) + '</div>' if error else ''}
    <form class="card" method="post" action="/admin/login">
      <label>Senha do administrador</label>
      <input type="password" name="password" required autofocus>
      <button>Entrar</button>
    </form>"""
    return page("Entrar", body)

# ---------------------------------------------------------------- sessão
def sign(value):
    return hmac.new(SECRET_KEY.encode(), value.encode(), hashlib.sha256).hexdigest()

def make_session():
    expiry = str(int(time.time()) + 7 * 24 * 3600)
    return f"{expiry}.{sign(expiry)}"

def valid_session(value):
    if not value or "." not in value:
        return False
    expiry, signature = value.rsplit(".", 1)
    return expiry.isdigit() and int(expiry) > time.time() and hmac.compare_digest(signature, sign(expiry))

def csrf_token(session):
    return sign("csrf:" + session)


# ---------------------------------------------------------------- webhook
def extract_webhook_message(payload):
    """Extrai (telefone, texto) dos formatos comuns de webhook da Evolution."""
    data = payload.get("data") or payload
    if isinstance(data, list):
        data = data[0] if data else {}
    key = data.get("key") or {}
    if key.get("fromMe"):
        return None, None
    jid = key.get("remoteJid") or data.get("remoteJid") or ""
    if jid.endswith("@g.us") or not jid:
        return None, None
    phone = normalize_phone(jid.split("@")[0])
    message = data.get("message") or {}
    text = (message.get("conversation")
            or (message.get("extendedTextMessage") or {}).get("text")
            or data.get("text") or "")
    return phone, text.strip()

def handle_whatsapp_reply(phone, text):
    normalized = re.sub(r"[^a-z0-9 ]", "", text.lower()).strip()
    if normalized in ("sair", "parar", "stop"):
        with DB_LOCK, db() as conn:
            conn.execute("INSERT OR REPLACE INTO opt_outs(phone,created_at) VALUES(?,?)",
                         (phone, now().isoformat()))
        return  # não responde: respeita o opt-out
    if normalized in ("1", "confirmar", "confirmo", "sim"):
        new_status, reply = "confirmed", "Perfeito, horário confirmado! Até lá ✅"
    elif normalized in ("2", "cancelar", "cancelo", "nao", "não"):
        new_status, reply = "cancelled", "Horário cancelado. Quando quiser, é só agendar de novo pelo link."
    else:
        return  # mensagem comum: deixa para o atendimento humano
    with DB_LOCK, db() as conn:
        appt = conn.execute(
            "SELECT * FROM appointments WHERE phone=? AND status IN ('pending','confirmed')"
            " AND starts_at>? ORDER BY starts_at LIMIT 1",
            (phone, now().isoformat())).fetchone()
        if appt:
            conn.execute("UPDATE appointments SET status=? WHERE id=?", (new_status, appt["id"]))
    if appt:
        send_whatsapp(phone, reply, "reply", appt["id"])

# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "AgendaWhatsApp/1.0"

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

    def session(self):
        jar = cookies.SimpleCookie(self.headers.get("Cookie", ""))
        morsel = jar.get("session")
        value = morsel.value if morsel else ""
        return value if valid_session(value) else ""

    def rate_limited(self, limit=20, window=600):
        current = time.time()
        hits = [t for t in RATE.get(self.client_address[0], []) if current - t < window]
        hits.append(current)
        RATE[self.client_address[0]] = hits
        return len(hits) > limit

    def require_admin(self, form=None):
        session = self.session()
        if not session:
            self.redirect("/admin/login")
            return None
        if form is not None and not hmac.compare_digest(form.get("csrf", ""), csrf_token(session)):
            self.send_html(page("Erro", "<div class='erro'>Sessão expirada. Recarregue a página.</div>"), 403)
            return None
        return session

    # -- GET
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
            slots = [s.strftime("%H:%M") for s in available_slots(query.get("date", ""), service)] if service else []
            return self.send_json({"slots": slots})
        if parsed.path == "/admin/login":
            return self.send_html(login_page())
        if parsed.path == "/admin":
            session = self.require_admin()
            if session:
                return self.send_html(admin_page(csrf_token(session), query.get("msg", "")))
            return
        return self.send_html(page("Não encontrado", "<h1>Página não encontrada</h1>"), 404)

    # -- POST
    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}

        if parsed.path == "/webhook/evolution":
            if WEBHOOK_SECRET and not hmac.compare_digest(
                    query.get("secret", "") or self.headers.get("x-webhook-secret", ""), WEBHOOK_SECRET):
                return self.send_json({"ok": False}, 403)
            length = int(self.headers.get("Content-Length") or 0)
            try:
                payload = json.loads(self.rfile.read(min(length, 500_000)) or b"{}")
            except json.JSONDecodeError:
                return self.send_json({"ok": False}, 400)
            phone, text = extract_webhook_message(payload)
            if phone and text:
                threading.Thread(target=handle_whatsapp_reply, args=(phone, text), daemon=True).start()
            return self.send_json({"ok": True})

        form = self.form()

        if parsed.path == "/book":
            if self.rate_limited():
                return self.send_html(booking_page("Muitas tentativas. Aguarde alguns minutos.", form), 429)
            appt, error = create_appointment(
                form.get("service_id"), form.get("customer_name", ""), form.get("phone", ""),
                form.get("date", ""), form.get("time", ""), form.get("consent") == "1")
            if error:
                return self.send_html(booking_page(error, form), 400)
            threading.Thread(target=send_whatsapp,
                             args=(appt["phone"], msg_confirmation(appt), "confirmation", appt["id"]),
                             daemon=True).start()
            body = f"""<div class="card ok"><h1>Horário reservado ✅</h1>
              <p><b>{esc(appt['service_name'])}</b><br>{esc(fmt_dt(parse_dt(appt['starts_at'])))}<br>
              {esc(BUSINESS_NAME)}</p>
              <p>Enviamos a confirmação para o seu WhatsApp. Responda <b>1</b> por lá para confirmar.</p>
              <p><a href="/">Fazer outro agendamento</a></p></div>"""
            return self.send_html(page("Reservado", body))

        if parsed.path == "/admin/login":
            if self.rate_limited(limit=10):
                return self.send_html(login_page("Muitas tentativas. Aguarde alguns minutos."), 429)
            if hmac.compare_digest(form.get("password", ""), ADMIN_PASSWORD):
                cookie = f"session={make_session()}; Path=/; HttpOnly; SameSite=Lax; Max-Age={7*24*3600}"
                return self.redirect("/admin", {"Set-Cookie": cookie})
            return self.send_html(login_page("Senha incorreta."), 401)

        if parsed.path.startswith("/admin/"):
            if not self.require_admin(form):
                return
            if parsed.path == "/admin/status":
                status = form.get("status")
                if status in STATUS_LABEL:
                    with DB_LOCK, db() as conn:
                        conn.execute("UPDATE appointments SET status=? WHERE id=?",
                                     (status, form.get("id")))
                    if status == "completed":
                        threading.Thread(target=run_reminders, daemon=True).start()
                return self.redirect("/admin?msg=Agendamento+atualizado.")
            if parsed.path == "/admin/book":
                appt, error = create_appointment(
                    form.get("service_id"), form.get("customer_name", ""), form.get("phone", ""),
                    form.get("date", ""), form.get("time", ""), True)
                if error:
                    return self.redirect("/admin?msg=" + urllib.parse.quote(error))
                threading.Thread(target=send_whatsapp,
                                 args=(appt["phone"], msg_confirmation(appt), "confirmation", appt["id"]),
                                 daemon=True).start()
                return self.redirect("/admin?msg=Agendamento+criado+e+confirmação+enviada.")
            if parsed.path == "/admin/service":
                try:
                    duration = max(5, int(form.get("duration_min", "60")))
                    price_cents = int(round(float(form.get("price", "0").replace(",", ".")) * 100))
                except ValueError:
                    return self.redirect("/admin?msg=Dados+do+serviço+inválidos.")
                if form.get("name", "").strip():
                    with DB_LOCK, db() as conn:
                        conn.execute("INSERT INTO services(name,duration_min,price_cents) VALUES(?,?,?)",
                                     (form["name"].strip(), duration, price_cents))
                return self.redirect("/admin?msg=Serviço+adicionado.")
            if parsed.path == "/admin/service/toggle":
                with DB_LOCK, db() as conn:
                    conn.execute("UPDATE services SET active=1-active WHERE id=?", (form.get("id"),))
                return self.redirect("/admin?msg=Serviço+atualizado.")
            if parsed.path == "/admin/test":
                phone = normalize_phone(form.get("phone", ""))
                if not phone:
                    return self.redirect("/admin?msg=Número+inválido.")
                ok = send_whatsapp(phone, f"Teste da {BUSINESS_NAME} ✅ Se chegou, a Evolution API está funcionando.", "test")
                msg = "Mensagem de teste enviada." if ok else "Falha no envio. Veja o log de mensagens abaixo."
                return self.redirect("/admin?msg=" + urllib.parse.quote(msg))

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
