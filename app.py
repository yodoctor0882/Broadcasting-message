"""YoDoctor broadcast: send personalised WhatsApp (Cloud API) and email messages
to a contact list uploaded as Excel/CSV, with live progress and delivery status.

Run:  pip install -r requirements.txt  ->  copy .env.example to .env and fill it  ->  python app.py
"""
import csv
import io
import json
import os
import re
import smtplib
import sqlite3
import threading
import time
from email.message import EmailMessage

import requests
from dotenv import load_dotenv
from flask import Flask, Response, jsonify, render_template, request
from openpyxl import load_workbook

load_dotenv()

WA_TOKEN = os.getenv("WA_TOKEN", "")
WA_PHONE_ID = os.getenv("WA_PHONE_ID", "")
WA_VERIFY_TOKEN = os.getenv("WA_VERIFY_TOKEN", "yodoctor-verify")
WA_API_VERSION = os.getenv("WA_API_VERSION", "v23.0")
SMTP_HOST = os.getenv("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
EMAIL_FROM = os.getenv("EMAIL_FROM") or SMTP_USER
DEFAULT_CC = os.getenv("DEFAULT_COUNTRY_CODE", "91")
SEND_DELAY = float(os.getenv("SEND_DELAY_SECONDS", "2"))
DB = os.getenv("DB_PATH", "broadcast.db")


def mode(channel):
    """wa: 'api' (automatic, Cloud API) or 'app' (opens your own WhatsApp per contact).
    em: 'smtp' (automatic) or 'mailto' (opens your mail app per contact)."""
    if channel == "wa":
        return "api" if (WA_TOKEN and WA_PHONE_ID) else "app"
    return "smtp" if (SMTP_USER and SMTP_PASSWORD) else "mailto"


app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024
_lock = threading.Lock()
_job = {"running": False, "stop": False}


# ---------- database ----------
def db():
    con = sqlite3.connect(DB, timeout=30)
    con.row_factory = sqlite3.Row
    return con


def init_db():
    with db() as con:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS contacts(
              id INTEGER PRIMARY KEY, data TEXT, name TEXT, phone TEXT, email TEXT);
            CREATE TABLE IF NOT EXISTS sends(
              id INTEGER PRIMARY KEY, contact_id INTEGER, channel TEXT,
              status TEXT, msg_id TEXT, error TEXT, updated REAL,
              UNIQUE(contact_id, channel));
            CREATE TABLE IF NOT EXISTS optouts(phone TEXT PRIMARY KEY, at REAL);
            CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
            """
        )


# ---------- helpers ----------
def norm_phone(v, cc=DEFAULT_CC):
    p = re.sub(r"\D", "", str(v or ""))
    if len(p) == 11 and p.startswith("0"):
        p = p[1:]
    if len(p) == 10 and cc:
        p = cc + p
    return p if 11 <= len(p) <= 15 else ""


def norm_email(v):
    m = str(v or "").strip()
    return m if re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", m) else ""


def read_sheet(file):
    name = file.filename.lower()
    raw = file.read()
    if name.endswith(".csv"):
        text = raw.decode("utf-8-sig", errors="replace")
        rows = list(csv.DictReader(io.StringIO(text)))
    else:
        ws = load_workbook(io.BytesIO(raw), read_only=True, data_only=True).active
        it = ws.iter_rows(values_only=True)
        head = [str(h).strip() if h is not None else f"Column {i+1}" for i, h in enumerate(next(it, []))]
        rows = [{h: ("" if v is None else str(v).strip()) for h, v in zip(head, r)} for r in it]
    return [r for r in rows if any(str(v).strip() for v in r.values())]


def guess(cols, pattern):
    return next((c for c in cols if re.search(pattern, c, re.I)), "")


def fill(text, row):
    return re.sub(r"\{([^}]+)\}", lambda m: str(row.get(m.group(1), m.group(0))).strip(), text or "")


def set_meta(k, v):
    with db() as con:
        con.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (k, v))


def get_meta(k, default=""):
    with db() as con:
        r = con.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return r["v"] if r else default


def record(contact_id, channel, status, msg_id="", error=""):
    with _lock, db() as con:
        con.execute(
            """INSERT INTO sends(contact_id,channel,status,msg_id,error,updated) VALUES(?,?,?,?,?,?)
               ON CONFLICT(contact_id,channel) DO UPDATE SET status=excluded.status,
               msg_id=COALESCE(NULLIF(excluded.msg_id,''),msg_id), error=excluded.error, updated=excluded.updated""",
            (contact_id, channel, status, msg_id, error, time.time()),
        )


# ---------- senders ----------
def send_whatsapp(phone, template, lang, params):
    url = f"https://graph.facebook.com/{WA_API_VERSION}/{WA_PHONE_ID}/messages"
    tpl = {"name": template, "language": {"code": lang}}
    if params:
        tpl["components"] = [{"type": "body", "parameters": [{"type": "text", "text": p or "-"} for p in params]}]
    body = {"messaging_product": "whatsapp", "to": phone, "type": "template", "template": tpl}
    r = requests.post(url, json=body, headers={"Authorization": f"Bearer {WA_TOKEN}"}, timeout=30)
    data = r.json() if r.content else {}
    if r.ok and data.get("messages"):
        return data["messages"][0]["id"], ""
    err = data.get("error", {})
    return "", f"{err.get('code', r.status_code)}: {err.get('message', r.text[:200])}"


def send_email(to, subject, text):
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = EMAIL_FROM, to, subject
    msg.set_content(text)
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=30) as s:
        s.starttls()
        s.login(SMTP_USER, SMTP_PASSWORD)
        s.send_message(msg)


AUTO = ("api", "smtp")


def send_to(c, row, ch, cfg, opted=()):
    """Send one contact on one channel (automatic modes only). Returns True if it tried."""
    if ch == "wa":
        if not c["phone"]:
            return False
        if c["phone"] in opted:
            record(c["id"], ch, "opted out")
            return False
        params = [row.get(col, "") if col else "" for col in cfg.get("params", [])]
        mid, err = send_whatsapp(c["phone"], cfg["template"], cfg["lang"], params)
        record(c["id"], ch, "sent" if mid else "failed", mid, err)
        return True
    if not c["email"]:
        return False
    try:
        send_email(c["email"], fill(cfg["subject"], row), fill(cfg["body"], row))
        record(c["id"], ch, "sent")
    except Exception as e:
        record(c["id"], ch, "failed", error=str(e)[:300])
    return True


def run_campaign(cfg):
    chans = ["wa", "em"] if cfg["channel"] == "both" else [cfg["channel"]]
    chans = [ch for ch in chans if mode(ch) in AUTO]
    try:
        with db() as con:
            rows = con.execute("SELECT * FROM contacts ORDER BY id").fetchall()
            done = {ch: {r["contact_id"] for r in con.execute(
                "SELECT contact_id FROM sends WHERE channel=?", (ch,))} for ch in chans}  # failed wait for Retry
            opted = {r["phone"] for r in con.execute("SELECT phone FROM optouts")}
        limit = int(cfg.get("limit") or 0)
        count = 0
        for c in rows:
            if _job["stop"] or (limit and count >= limit):
                break
            row = json.loads(c["data"])
            tried = False
            for ch in chans:
                if c["id"] in done[ch]:
                    continue
                try:
                    tried = send_to(c, row, ch, cfg, opted) or tried
                except Exception as e:  # keep going on one bad contact
                    record(c["id"], ch, "failed", error=str(e)[:300])
                    tried = True
            if tried:
                count += 1
                time.sleep(SEND_DELAY)
    finally:
        _job.update(running=False, stop=False)


# ---------- routes ----------
@app.get("/")
def index():
    return render_template(
        "index.html",
        wa_ready=bool(WA_TOKEN and WA_PHONE_ID),
        email_ready=bool(SMTP_USER and SMTP_PASSWORD),
        wa_mode=mode("wa"), em_mode=mode("em"),
        cc=DEFAULT_CC,
    )


@app.post("/api/upload")
def upload():
    f = request.files.get("file")
    if not f:
        return jsonify(error="No file"), 400
    try:
        rows = read_sheet(f)
    except Exception as e:
        return jsonify(error=f"Could not read file: {e}"), 400
    if not rows:
        return jsonify(error="No rows found"), 400
    cols = list(dict.fromkeys(k for r in rows for k in r))
    set_meta("cols", "\t".join(cols))
    set_meta("file", f.filename)
    with db() as con:
        con.execute("DELETE FROM contacts")
        con.execute("DELETE FROM sends")
        con.executemany("INSERT INTO contacts(data) VALUES(?)", [(json.dumps(r),) for r in rows])
    m = {"name": guess(cols, r"name|naam|doctor"), "phone": guess(cols, r"phone|mobile|whats|contact|number"),
         "email": guess(cols, r"mail")}
    apply_mapping(m, DEFAULT_CC)
    return jsonify(cols=cols, mapping=m, file=f.filename)


def apply_mapping(m, cc):
    with db() as con:
        for c in con.execute("SELECT id,data FROM contacts").fetchall():
            r = json.loads(c["data"])
            con.execute("UPDATE contacts SET name=?,phone=?,email=? WHERE id=?",
                        (r.get(m.get("name"), ""), norm_phone(r.get(m.get("phone")), cc),
                         norm_email(r.get(m.get("email"))), c["id"]))
    set_meta("mapping", json.dumps(m))


@app.post("/api/mapping")
def mapping():
    d = request.get_json()
    apply_mapping(d["mapping"], re.sub(r"\D", "", d.get("cc", DEFAULT_CC)))
    return jsonify(ok=True)


@app.get("/api/state")
def state():
    ch = request.args.get("channel", "wa")
    with db() as con:
        rows = con.execute(
            """SELECT c.id,c.name,c.phone,c.email,c.data,
               w.status wa_status, w.error wa_error, e.status em_status, e.error em_error FROM contacts c
               LEFT JOIN sends w ON w.contact_id=c.id AND w.channel='wa'
               LEFT JOIN sends e ON e.contact_id=c.id AND e.channel='em' ORDER BY c.id""").fetchall()
    items = [dict(r, data=json.loads(r["data"] or "{}")) for r in rows]
    counts = {}
    for i in items:
        if ch == "both":
            parts = [i["wa_status"] for _ in [0] if i["phone"]] + [i["em_status"] for _ in [0] if i["email"]]
            if not parts:
                st = None
            elif any(p == "failed" for p in parts):
                st = "failed"
            elif all(parts):
                st = "sent"
            elif any(parts):
                st = "partly sent"
            else:
                st = None
            i["status"], i["error"] = st, "; ".join(x for x in (i["wa_error"], i["em_error"]) if x)
        else:
            i["status"], i["error"] = i[ch + "_status"], i[ch + "_error"]
        counts[i["status"] or "pending"] = counts.get(i["status"] or "pending", 0) + 1
    return jsonify(
        items=items, counts=counts, running=_job["running"], modes={"wa": mode("wa"), "em": mode("em")},
        cols=[c for c in get_meta("cols").split("\t") if c], file=get_meta("file"),
        mapping=json.loads(get_meta("mapping", "{}")),
        totals={"rows": len(items), "wa": sum(1 for i in items if i["phone"]),
                "email": sum(1 for i in items if i["email"]),
                "both": sum(1 for i in items if i["phone"] or i["email"])},
    )


@app.post("/api/send")
def send():
    if _job["running"]:
        return jsonify(error="A broadcast is already running"), 409
    cfg = request.get_json()
    if cfg["channel"] == "both":
        if not any(mode(c) in AUTO for c in ("wa", "em")):
            return jsonify(error="Both channels send from your own apps: use Open next unsent"), 400
        if mode("wa") == "api" and not cfg.get("template"):
            return jsonify(error="Enter the approved template name"), 400
        _job.update(running=True, stop=False)
        threading.Thread(target=run_campaign, args=(cfg,), daemon=True).start()
        return jsonify(ok=True)
    if mode(cfg["channel"]) in ("app", "mailto"):
        return jsonify(error="This channel sends from your own app: use Open next unsent"), 400
    if cfg["channel"] == "wa" and not (WA_TOKEN and WA_PHONE_ID):
        return jsonify(error="WhatsApp is not set up: add WA_TOKEN and WA_PHONE_ID to .env"), 400
    if cfg["channel"] == "wa" and not cfg.get("template"):
        return jsonify(error="Enter the approved template name"), 400
    if cfg["channel"] == "em" and not (SMTP_USER and SMTP_PASSWORD):
        return jsonify(error="Email is not set up: add SMTP_USER and SMTP_PASSWORD to .env"), 400
    _job.update(running=True, stop=False)
    threading.Thread(target=run_campaign, args=(cfg,), daemon=True).start()
    return jsonify(ok=True)


@app.post("/api/test")
def test():
    cfg = request.get_json()
    with db() as con:
        c = con.execute("SELECT data FROM contacts ORDER BY id LIMIT 1").fetchone()
    row = json.loads(c["data"]) if c else {}
    if mode(cfg["channel"]) in ("app", "mailto"):
        return jsonify(error="Use the Open button: this channel sends from your own app"), 400
    try:
        if cfg["channel"] == "wa":
            phone = norm_phone(cfg.get("to"))
            if not phone:
                return jsonify(error="Enter a valid test number"), 400
            params = [row.get(col, "") if col else "" for col in cfg.get("params", [])]
            mid, err = send_whatsapp(phone, cfg["template"], cfg["lang"], params)
            return (jsonify(ok=True, id=mid) if mid else (jsonify(error=err), 400))
        to = norm_email(cfg.get("to"))
        if not to:
            return jsonify(error="Enter a valid test email"), 400
        send_email(to, "[TEST] " + fill(cfg["subject"], row), fill(cfg["body"], row))
        return jsonify(ok=True)
    except Exception as e:
        return jsonify(error=str(e)), 400


@app.post("/api/mark")
def mark():
    d = request.get_json()
    for ch in (("wa", "em") if d["channel"] == "both" else (d["channel"],)):
        if d.get("sent"):
            record(int(d["id"]), ch, "sent")
        else:
            with db() as con:
                con.execute("DELETE FROM sends WHERE contact_id=? AND channel=?", (int(d["id"]), ch))
    return jsonify(ok=True)


@app.post("/api/send_one")
def send_one():
    """Send one contact on the automatic channel(s) right away (used by the Both tab's per-row button)."""
    d = request.get_json()
    with db() as con:
        c = con.execute("SELECT * FROM contacts WHERE id=?", (int(d["id"]),)).fetchone()
    if not c:
        return jsonify(error="Contact not found"), 404
    row = json.loads(c["data"])
    done = []
    for ch in d.get("channels", []):
        if mode(ch) in AUTO and send_to(c, row, ch, d):
            done.append(ch)
    return jsonify(ok=True, sent=done)


@app.get("/api/contacts.vcf")
def vcard():
    """All contacts with a mobile number as one .vcf file, to import into your phone for a WhatsApp broadcast list."""
    with db() as con:
        rows = con.execute("SELECT name,phone,email,data FROM contacts WHERE phone<>'' ORDER BY id").fetchall()
    esc = lambda v: str(v or "").replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;").replace("\n", " ")
    out = []
    for r in rows:
        data = json.loads(r["data"] or "{}")
        name = (r["name"] or "").strip() or "+" + r["phone"]
        if not re.match(r"(?i)dr\.?\s", name):
            name = "Dr. " + name
        clinic = next((v for k, v in data.items() if re.search(r"clinic|hospital", k, re.I) and v), "")
        card = ["BEGIN:VCARD", "VERSION:3.0", f"FN:{esc(name)}", f"N:{esc(name)};;;;", f"TEL;TYPE=CELL:+{r['phone']}"]
        if r["email"]:
            card.append(f"EMAIL:{esc(r['email'])}")
        if clinic:
            card.append(f"ORG:{esc(clinic)}")
        card += ["NOTE:YoDoctor outreach", "END:VCARD"]
        out.append("\r\n".join(card))
    return Response("\r\n".join(out) + "\r\n", mimetype="text/vcard",
                    headers={"Content-Disposition": "attachment; filename=yodoctor-doctors.vcf"})


@app.post("/api/stop")
def stop():
    _job["stop"] = True
    return jsonify(ok=True)


@app.post("/api/retry")
def retry():
    ch = request.get_json().get("channel", "wa")
    with db() as con:
        for c in (("wa", "em") if ch == "both" else (ch,)):
            con.execute("DELETE FROM sends WHERE channel=? AND status='failed'", (c,))
    return jsonify(ok=True)


@app.get("/api/export")
def export():
    with db() as con:
        rows = con.execute(
            """SELECT c.name,c.phone,c.email,
               (SELECT status FROM sends WHERE contact_id=c.id AND channel='wa') wa,
               (SELECT error FROM sends WHERE contact_id=c.id AND channel='wa') wa_error,
               (SELECT status FROM sends WHERE contact_id=c.id AND channel='em') em
               FROM contacts c ORDER BY c.id""").fetchall()
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Name", "Phone", "Email", "WhatsApp status", "WhatsApp error", "Email status"])
    for r in rows:
        w.writerow([r["name"], r["phone"], r["email"], r["wa"] or "pending", r["wa_error"] or "", r["em"] or "pending"])
    return Response(out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=broadcast-status.csv"})


# ---------- WhatsApp webhook (delivery status + STOP replies) ----------
@app.get("/webhook")
def verify():
    if request.args.get("hub.verify_token") == WA_VERIFY_TOKEN:
        return request.args.get("hub.challenge", "")
    return "Forbidden", 403


@app.post("/webhook")
def hook():
    data = request.get_json(silent=True) or {}
    for entry in data.get("entry", []):
        for change in entry.get("changes", []):
            v = change.get("value", {})
            for s in v.get("statuses", []):
                with _lock, db() as con:
                    err = "; ".join(e.get("title", "") for e in s.get("errors", []))
                    con.execute("UPDATE sends SET status=?, error=COALESCE(NULLIF(?,''),error), updated=? WHERE msg_id=?",
                                (s.get("status"), err, time.time(), s.get("id")))
            for m in v.get("messages", []):
                text = (m.get("text", {}).get("body") or m.get("button", {}).get("text") or "").strip().lower()
                if text in {"stop", "unsubscribe", "band karo", "mat bhejo"}:
                    with db() as con:
                        con.execute("INSERT OR REPLACE INTO optouts VALUES(?,?)", (m.get("from"), time.time()))
    return "ok"


init_db()

if __name__ == "__main__":
    print("\n  YoDoctor broadcast is running: open http://localhost:%s" % os.getenv("PORT", "5000"))
    print("  WhatsApp: %s | Email: %s\n" % (
        "automatic (Cloud API)" if mode("wa") == "api" else "your own WhatsApp, one tap per contact",
        "automatic (SMTP)" if mode("em") == "smtp" else "your mail app, one click per contact"))
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "5000")), debug=False)
