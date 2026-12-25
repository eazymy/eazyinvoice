#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Eazy Invoice - a single-file, local invoicing app for small businesses.
Open source (MIT). https://github.com/eazymy/eazyinvoice

  Run:   python eazy_invoice.py        (or double-click; rename to .pyw to hide the console)
  Data:  eazy_invoice.db (SQLite) in %APPDATA%\\EazyInvoice (Windows) or ~/.eazy-invoice
  Needs: Python 3.8+ (standard library). PDFs are drawn with fpdf2 (pip install fpdf2 pillow);
         without it, invoices fall back to Microsoft Edge / Chrome in headless mode.
"""
import contextlib
import csv
import datetime
import hashlib
import html
import http.server
import io
import json
import os
import re
import secrets
import shutil
import smtplib
import sqlite3
import ssl
import string
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse
import urllib.request
import webbrowser
from email.message import EmailMessage

APP_NAME = "Eazy Invoice"
APP_VERSION = "2.7.0"
APP_ID = "eazy-invoice-1"
DEFAULT_PORT = 8765

# Remote updates: the app reads latest.json from the newest GitHub release of this repository.
# Forks: change UPDATE_REPO, or set EAZY_UPDATE_URL to your own latest.json (an empty value turns updates off).
UPDATE_REPO = "eazymy/eazyinvoice"
UPDATE_URL = os.environ.get("EAZY_UPDATE_URL",
                            f"https://github.com/{UPDATE_REPO}/releases/latest/download/latest.json")
RELEASES_PAGE = f"https://github.com/{UPDATE_REPO}/releases/latest"

FROZEN = bool(getattr(sys, "frozen", False))
# Folder the app runs from (a packaged .exe unpacks to a temp folder, so use the .exe's own folder).
APP_DIR = os.path.dirname(os.path.abspath(sys.executable if FROZEN else __file__))


def _arg(name):
    if name in sys.argv:
        i = sys.argv.index(name)
        if i + 1 < len(sys.argv):
            return sys.argv[i + 1]
    return None


def _user_dir(win_name, unix_name):
    if os.name == "nt":
        return os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), win_name)
    return os.path.join(os.path.expanduser("~"), unix_name)


def _data_dir():
    """Data lives in one fixed per-user folder, so moving or replacing the .exe never loses it.
    --data-dir <folder> (or EAZY_DATA_DIR) overrides it, e.g. for testing or a USB-stick setup."""
    custom = _arg("--data-dir") or os.environ.get("EAZY_DATA_DIR") or os.environ.get("TOMMY_DATA_DIR")
    d = os.path.abspath(custom) if custom else _user_dir("EazyInvoice", ".eazy-invoice")
    os.makedirs(d, exist_ok=True)
    return d, bool(custom)


DATA_DIR, CUSTOM_DATA_DIR = _data_dir()
DB_PATH = os.path.join(DATA_DIR, "eazy_invoice.db")
BACKUP_DIR = os.path.join(DATA_DIR, "backups")
# Older copies of this app (it was called Tommy Invoice before 2.0) kept their data in these places.
# On first start the newest set-up one is copied in, so nobody has to set up again.
LEGACY_DBS = [
    os.path.join(_user_dir("TommyInvoice", ".tommy-invoice"), "tommy_invoice.db"),  # Tommy Invoice 1.2+
    os.path.join(APP_DIR, "eazy_invoice.db"),
    os.path.join(APP_DIR, "tommy_invoice.db"),  # Tommy Invoice before 1.2 kept data next to the app
]

SESSIONS = {}  # company id -> unlock tokens (each company has its own password)
PRINT_TOKENS = {}
STATE = {"server": None, "port": DEFAULT_PORT, "last_ping": 0.0}

# --------------------------------------------------------------------------- database

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS customers (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL, company TEXT DEFAULT '', email TEXT DEFAULT '', phone TEXT DEFAULT '',
  address TEXT DEFAULT '', tax_id TEXT DEFAULT '', notes TEXT DEFAULT '',
  id_type TEXT DEFAULT '', id_no TEXT DEFAULT '', sst_no TEXT DEFAULT '',
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS products (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL, description TEXT DEFAULT '', unit TEXT DEFAULT '', price INTEGER DEFAULT 0,
  class_code TEXT DEFAULT '',
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS invoices (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  number TEXT NOT NULL UNIQUE,
  customer_id INTEGER REFERENCES customers(id),
  customer_snapshot TEXT DEFAULT '{}',
  issue_date TEXT, due_date TEXT,
  status TEXT DEFAULT 'draft',
  discount_type TEXT DEFAULT 'percent', discount_value REAL DEFAULT 0,
  tax_label TEXT DEFAULT 'Tax', tax_rate REAL DEFAULT 0,
  notes TEXT DEFAULT '', terms TEXT DEFAULT '',
  subtotal INTEGER DEFAULT 0, discount_total INTEGER DEFAULT 0, tax_total INTEGER DEFAULT 0,
  total INTEGER DEFAULT 0, paid_total INTEGER DEFAULT 0,
  payment_info TEXT, do_number TEXT DEFAULT '', sent_at TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
  token TEXT DEFAULT '', viewed_at TEXT, no_reminders INTEGER DEFAULT 0, recurring_id INTEGER
);
CREATE TABLE IF NOT EXISTS invoice_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  invoice_id INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
  position INTEGER DEFAULT 0, description TEXT DEFAULT '', details TEXT DEFAULT '',
  qty REAL DEFAULT 1, unit_price INTEGER DEFAULT 0, amount INTEGER DEFAULT 0,
  class_code TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS payments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  invoice_id INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
  date TEXT, amount INTEGER DEFAULT 0, method TEXT DEFAULT '', note TEXT DEFAULT '',
  receipt_no TEXT DEFAULT '',
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS quotes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  number TEXT NOT NULL UNIQUE,
  customer_id INTEGER REFERENCES customers(id),
  customer_snapshot TEXT DEFAULT '{}',
  issue_date TEXT, valid_until TEXT,
  status TEXT DEFAULT 'draft',
  discount_type TEXT DEFAULT 'percent', discount_value REAL DEFAULT 0,
  tax_label TEXT DEFAULT 'Tax', tax_rate REAL DEFAULT 0,
  notes TEXT DEFAULT '', terms TEXT DEFAULT '',
  subtotal INTEGER DEFAULT 0, discount_total INTEGER DEFAULT 0, tax_total INTEGER DEFAULT 0, total INTEGER DEFAULT 0,
  invoice_id INTEGER, sent_at TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS quote_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  quote_id INTEGER NOT NULL REFERENCES quotes(id) ON DELETE CASCADE,
  position INTEGER DEFAULT 0, description TEXT DEFAULT '', details TEXT DEFAULT '',
  qty REAL DEFAULT 1, unit_price INTEGER DEFAULT 0, amount INTEGER DEFAULT 0,
  class_code TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS recurring (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  customer_id INTEGER REFERENCES customers(id),
  data TEXT DEFAULT '{}', total INTEGER DEFAULT 0,
  every TEXT DEFAULT 'm1', start_date TEXT, made INTEGER DEFAULT 0, next_date TEXT, end_date TEXT,
  due_days INTEGER DEFAULT 14, auto_send INTEGER DEFAULT 0, active INTEGER DEFAULT 1,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS mails (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  invoice_id INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
  stage TEXT DEFAULT '', status TEXT DEFAULT 'queued', email TEXT DEFAULT '', note TEXT DEFAULT '', tries INTEGER DEFAULT 0,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""

DEFAULT_SETTINGS = {
    "onboarded": "0",
    "company_name": "", "company_reg": "", "company_tax_id": "", "company_email": "",
    "company_phone": "", "company_address": "", "company_website": "", "logo": "",
    "currency": "MYR", "currency_symbol": "RM",
    "invoice_prefix": "INV-", "next_number": "1", "number_padding": "4",
    "default_due_days": "14", "tax_label": "SST", "default_tax_rate": "0",
    "default_notes": "Thank you for your business!", "default_terms": "", "payment_info": "",
    "accent": "#035e57", "doc_style": "classic",  # doc_style: classic / minimal / bold
    # receipts & delivery orders
    "receipt_prefix": "RCT-", "next_receipt": "1", "do_prefix": "DO-", "next_do": "1",
    # quotations
    "quote_prefix": "QT-", "next_quote": "1", "quote_valid_days": "30",
    # LHDN e-Invoice preparation (fields stay hidden until einvoice_enabled = 1)
    "einvoice_enabled": "0", "company_sst_no": "", "company_msic": "", "company_activity": "",
    "default_class_code": "022",
    # sending by e-mail (optional; without it the e-mail app opens instead)
    "smtp_host": "", "smtp_port": "587", "smtp_user": "", "smtp_pass": "", "smtp_from_name": "",
    # automatic reminders (see "automatic tasks"): days before the due date (0 = off), on the due date, then every x days late, at most n times
    "remind_on": "0", "remind_before": "3", "remind_due": "1", "remind_every": "7", "remind_max": "3", "remind_hour": "9",
    "online_link": "1",  # web version: messages to customers have a link to the invoice
    # app behaviour
    "update_check": "1", "guide_dismissed": "0",
    # native window: the close button hides the window to the system tray (right-click the tray icon to quit)
    "close_to_tray": "1", "tray_tip_shown": "0",
    # languages: lang = the app screens, doc_lang = invoices, receipts, delivery orders and messages to customers
    "lang": "en", "doc_lang": "en",
    "password_hash": "", "password_salt": "",
    # the installation that does the automatic tasks: a copy of the data somewhere else must not e-mail customers a second time
    "auto_home": "", "remind_since": "",
}
SECRET_SETTING_KEYS = ("password_hash", "password_salt", "smtp_pass")
HIDDEN_SETTING_KEYS = ("onboarded", "auto_home", "remind_since")
PUBLIC_SETTING_KEYS = [k for k in DEFAULT_SETTINGS if k not in SECRET_SETTING_KEYS + HIDDEN_SETTING_KEYS]


class DB:
    def __enter__(self):
        self.c = sqlite3.connect(DB_PATH, timeout=10)
        self.c.row_factory = sqlite3.Row
        self.c.execute("PRAGMA foreign_keys=ON")
        return self.c

    def __exit__(self, et, ev, tb):
        if et is None:
            self.c.commit()
        else:
            self.c.rollback()
        self.c.close()


# Columns added after the first release: (table, column, definition). Older databases get them on start-up.
ADDED_COLUMNS = [
    ("invoices", "payment_info", "TEXT"),  # 1.1; NULL = use the payment details from Settings
    ("invoices", "do_number", "TEXT DEFAULT ''"),  # 2.0
    ("invoices", "sent_at", "TEXT"),
    ("customers", "id_type", "TEXT DEFAULT ''"),
    ("customers", "id_no", "TEXT DEFAULT ''"),
    ("customers", "sst_no", "TEXT DEFAULT ''"),
    ("products", "class_code", "TEXT DEFAULT ''"),
    ("invoice_items", "class_code", "TEXT DEFAULT ''"),
    ("payments", "receipt_no", "TEXT DEFAULT ''"),
    ("invoices", "token", "TEXT DEFAULT ''"),  # 2.7: page for the customer (web version)
    ("invoices", "viewed_at", "TEXT"),
    ("invoices", "no_reminders", "INTEGER DEFAULT 0"),
    ("invoices", "recurring_id", "INTEGER"),
]


def init_db():
    with DB() as c:
        c.executescript(SCHEMA)
        for table, col, ddl in ADDED_COLUMNS:
            if col not in {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
        for k, v in DEFAULT_SETTINGS.items():
            c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, v))
        # Payments recorded before receipts existed get receipt numbers, oldest first.
        for r in c.execute("SELECT id FROM payments WHERE COALESCE(receipt_no,'')='' ORDER BY date, id").fetchall():
            c.execute("UPDATE payments SET receipt_no=? WHERE id=?", (take_number(c, "receipt"), r["id"]))


def copy_db(src_path, dst_path):
    """Copy one SQLite database into another with SQLite's own backup API (safe even while in use)."""
    src = sqlite3.connect(src_path)
    dst = sqlite3.connect(dst_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def db_is_ours(path):
    """True if the file is a Tommy Invoice database. Returns (ok, onboarded)."""
    try:
        with open(path, "rb") as f:
            if f.read(16) != b"SQLite format 3\x00":
                return False, False
        c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"settings", "invoices", "customers", "invoice_items"} <= tables:
                return False, False
            r = c.execute("SELECT value FROM settings WHERE key='onboarded'").fetchone()
            return True, bool(r and r[0] == "1")
        finally:
            c.close()
    except (OSError, sqlite3.Error):
        return False, False


def migrate_legacy_db():
    """Copy data from an older install (Tommy Invoice, or a copy kept next to the app) into the data folder once.
    The data folder is never overwritten once it holds a set-up business. The old file is left untouched
    (a note is written beside it), so going back to the old app version still works."""
    if CUSTOM_DATA_DIR or os.path.isfile(COMPANIES_FILE) or (os.path.isfile(DB_PATH) and db_is_ours(DB_PATH)[1]):
        return None  # companies.json exists once more than one company was used: never bring old data back
    for old in LEGACY_DBS:
        if os.path.abspath(old) == os.path.abspath(DB_PATH) or not os.path.isfile(old):
            continue
        ok, onboarded = db_is_ours(old)
        if not (ok and onboarded):
            continue
        copy_db(old, DB_PATH)
        old_backups = os.path.join(os.path.dirname(old), "backups")
        if os.path.isdir(old_backups) and old_backups != BACKUP_DIR:  # bring the daily backups along too
            os.makedirs(BACKUP_DIR, exist_ok=True)
            for f in os.listdir(old_backups):
                src, dst = os.path.join(old_backups, f), os.path.join(BACKUP_DIR, f)
                if f.endswith(".db") and not os.path.exists(dst):
                    try:
                        shutil.copy2(src, dst)
                    except OSError:
                        pass
        try:
            with open(old + ".MOVED-TO-EAZY-INVOICE.txt", "w", encoding="utf-8") as f:
                f.write(f"This data was copied to {DB_PATH} on {datetime.datetime.now():%Y-%m-%d %H:%M}.\n"
                        "Eazy Invoice uses that copy now; this old file is no longer updated.\n")
        except OSError:
            pass
        return old
    return None


def auto_backup(keep=14, db_path=None, backup_dir=None):
    """Once per day on start-up, keep a dated copy in backups/ (last `keep` days)."""
    db_path, backup_dir = db_path or DB_PATH, backup_dir or BACKUP_DIR
    if not os.path.isfile(db_path) or not db_is_ours(db_path)[1]:
        return
    os.makedirs(backup_dir, exist_ok=True)
    target = os.path.join(backup_dir, f"auto-{datetime.date.today():%Y-%m-%d}.db")
    if not os.path.exists(target):
        copy_db(db_path, target)
    autos = sorted(f for f in os.listdir(backup_dir) if f.startswith("auto-") and f.endswith(".db"))
    for old in autos[:-keep]:
        try:
            os.remove(os.path.join(backup_dir, old))
        except OSError:
            pass


def get_settings():
    with DB() as c:
        return {r["key"]: r["value"] for r in c.execute("SELECT key,value FROM settings")}


def put_settings(values):
    with DB() as c:
        for k, v in values.items():
            c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (k, "" if v is None else str(v)))
    shared = {k: values[k] for k in APP_WIDE_KEYS if k in values}
    if shared:  # app preferences (language, tray, updates) are the same in every company
        for cid in load_registry()["order"]:
            path = company_paths(cid)[0]
            if path != DB_PATH:
                try:
                    c = sqlite3.connect(path, timeout=10)
                    with c:
                        for k, v in shared.items():
                            c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (k, "" if v is None else str(v)))
                    c.close()
                except sqlite3.Error:
                    pass


def password_set():
    return bool(get_settings().get("password_hash"))


def hash_pw(pw, salt):
    return hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), bytes.fromhex(salt), 200000).hex()


def set_password(pw):
    if pw:
        salt = secrets.token_hex(16)
        put_settings({"password_salt": salt, "password_hash": hash_pw(pw, salt)})
    else:
        put_settings({"password_salt": "", "password_hash": ""})


def check_password(pw):
    s = get_settings()
    if not s.get("password_hash"):
        return True
    return secrets.compare_digest(hash_pw(pw or "", s["password_salt"]), s["password_hash"])


# --------------------------------------------------------------------------- companies
# One data file per company, so invoices, customers, numbering, settings and passwords never mix.
# The first company keeps the original place (eazy_invoice.db and backups/ in the data folder), so data from
# before multi-company support is untouched. Companies added later live in companies/<id>/. Deleting a company
# moves its folder to deleted-companies/ (nothing is erased). companies.json remembers the order and the open one.

MAIN_DB, MAIN_BACKUPS = DB_PATH, BACKUP_DIR
COMPANIES_DIR = os.path.join(DATA_DIR, "companies")
DELETED_DIR = os.path.join(DATA_DIR, "deleted-companies")
COMPANIES_FILE = os.path.join(DATA_DIR, "companies.json")
APP_WIDE_KEYS = ("lang", "close_to_tray", "tray_tip_shown", "update_check")
COMPANY_LOCK = threading.RLock()
STATE["company"] = "main"


def sessions():
    return SESSIONS.setdefault(STATE["company"], set())


def session_cookie(tok):
    return f"ez_session_{STATE['company']}={tok}; HttpOnly; SameSite=Strict; Path=/"


def valid_cid(cid):
    return cid == "main" or bool(re.fullmatch(r"c[0-9a-f]{8}", str(cid or "")))


def company_paths(cid):
    if cid == "main":
        return MAIN_DB, MAIN_BACKUPS
    return os.path.join(COMPANIES_DIR, cid, "eazy_invoice.db"), os.path.join(COMPANIES_DIR, cid, "backups")


def load_registry():
    try:
        with open(COMPANIES_FILE, encoding="utf-8") as f:
            r = json.load(f)
        if not isinstance(r, dict):
            r = {}
    except (OSError, ValueError):
        r = {}
    main_deleted = bool(r.get("main_deleted"))
    order = []
    for cid in r.get("order") or []:
        if valid_cid(cid) and cid not in order and os.path.isfile(company_paths(cid)[0]) and not (cid == "main" and main_deleted):
            order.append(cid)
    if "main" not in order and not main_deleted:
        order.insert(0, "main")  # the original data file (created on first start)
    if os.path.isdir(COMPANIES_DIR):  # a company folder that is missing from the list (e.g. copied in by hand)
        for d in sorted(os.listdir(COMPANIES_DIR)):
            if valid_cid(d) and d != "main" and d not in order and os.path.isfile(company_paths(d)[0]):
                order.append(d)
    if not order:
        order, main_deleted = ["main"], False
    active = r.get("active") if r.get("active") in order else order[0]
    return {"order": order, "active": active, "main_deleted": main_deleted}


def save_registry(reg):
    tmp = COMPANIES_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(reg, f, indent=2)
    os.replace(tmp, COMPANIES_FILE)


def use_company(cid):
    """Point the app at company `cid` (creates / upgrades its data file)."""
    global DB_PATH, BACKUP_DIR
    with COMPANY_LOCK:
        db_path, backup_dir = company_paths(cid)
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        DB_PATH, BACKUP_DIR = db_path, backup_dir
        STATE["company"] = cid
        init_db()


def company_info(cid):
    """Name, logo, currency and state of one company, read straight from its data file."""
    path = company_paths(cid)[0]
    out = {"id": cid, "name": "", "logo": "", "currency": "", "onboarded": False, "has_password": False,
           "active": cid == STATE["company"]}
    try:
        c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            s = {k: v for k, v in c.execute("SELECT key,value FROM settings WHERE key IN "
                                             "('company_name','logo','currency','onboarded','password_hash')")}
            out.update(name=s.get("company_name") or "", logo=s.get("logo") or "", currency=s.get("currency") or "",
                       onboarded=s.get("onboarded") == "1", has_password=bool(s.get("password_hash")))
            if out["active"] or not out["onboarded"]:
                out["empty"] = not c.execute("SELECT 1 FROM invoices UNION ALL SELECT 1 FROM customers LIMIT 1").fetchone()
        finally:
            c.close()
    except sqlite3.Error:
        pass
    return out


def drop_unfinished_company(cid):
    """A company added but never set up (and holding nothing) is removed when you leave it."""
    if cid == "main" or not valid_cid(cid):
        return
    info = company_info(cid)
    if info["onboarded"] or not info.get("empty", False):
        return
    shutil.rmtree(os.path.join(COMPANIES_DIR, cid), ignore_errors=True)
    reg = load_registry()
    if cid in reg["order"]:
        reg["order"].remove(cid)
        save_registry(reg)


def api_companies_list(h, q):
    reg = load_registry()
    return {"active": STATE["company"], "companies": [company_info(cid) for cid in reg["order"]]}


def switch_to(cid):
    with COMPANY_LOCK:
        reg = load_registry()
        if cid not in reg["order"]:
            raise ApiError("That company was not found.", 404)
        prev = STATE["company"]
        reg["active"] = cid
        save_registry(reg)
        use_company(cid)
        if prev != cid:
            drop_unfinished_company(prev)


def api_company_switch(h, q):
    switch_to(str(h.body().get("id") or ""))
    return {"ok": True, "active": STATE["company"]}


def api_company_create(h, q):
    """Add an empty company and open it: the app then shows the set-up screen for it."""
    with COMPANY_LOCK:
        shared = {k: v for k, v in get_settings().items() if k in APP_WIDE_KEYS}
        reg = load_registry()
        cid = "c" + secrets.token_hex(4)
        while os.path.exists(os.path.join(COMPANIES_DIR, cid)):
            cid = "c" + secrets.token_hex(4)
        os.makedirs(os.path.join(COMPANIES_DIR, cid), exist_ok=True)
        prev = STATE["company"]
        use_company(cid)
        put_settings(shared)
        reg["order"].append(cid)
        reg["active"] = cid
        save_registry(reg)
        drop_unfinished_company(prev)
    return {"ok": True, "id": cid, "previous": prev}


def _check_company_password(cid, password):
    db_path = company_paths(cid)[0]
    c = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        st = dict(c.execute("SELECT key,value FROM settings WHERE key IN ('password_hash','password_salt')").fetchall())
    finally:
        c.close()
    if not st.get("password_hash"):
        return True
    time.sleep(0.4)
    return secrets.compare_digest(hash_pw(str(password or ""), st.get("password_salt") or "00"), st["password_hash"])


def archive_company(cid, reg):
    """Move a company's files to deleted-companies/<name> <date time>/ (nothing is erased). Updates reg."""
    db_path, backup_dir = company_paths(cid)
    name = company_info(cid)["name"].strip()
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "", name).strip(" .")[:60] or cid
    dest = os.path.join(DELETED_DIR, f"{safe} {datetime.datetime.now():%Y-%m-%d %H%M%S}")
    n = 2
    while os.path.exists(dest):
        dest = os.path.join(DELETED_DIR, f"{safe} {datetime.datetime.now():%Y-%m-%d %H%M%S} ({n})")
        n += 1
    os.makedirs(DELETED_DIR, exist_ok=True)
    try:
        if cid == "main":  # the original files sit directly in the data folder
            os.makedirs(dest)
            for f in (db_path, db_path + "-journal", db_path + "-wal", db_path + "-shm"):
                if os.path.exists(f):
                    shutil.move(f, os.path.join(dest, os.path.basename(f)))
            if os.path.isdir(backup_dir):
                shutil.move(backup_dir, os.path.join(dest, "backups"))
            reg["main_deleted"] = True
        else:
            shutil.move(os.path.dirname(db_path), dest)
    except OSError as e:
        raise ApiError(f"Could not move the company's files ({e.__class__.__name__}). Close any program using them and try again.")
    if cid in reg["order"]:
        reg["order"].remove(cid)
    SESSIONS.pop(cid, None)
    return dest


def new_company_slot():
    cid = "c" + secrets.token_hex(4)
    while os.path.exists(os.path.join(COMPANIES_DIR, cid)):
        cid = "c" + secrets.token_hex(4)
    os.makedirs(os.path.join(COMPANIES_DIR, cid), exist_ok=True)
    return cid


def api_company_delete(h, q, cid):
    """Two checks on screen (confirm, then type the company name) plus its password if it has one.
    The open company can be deleted too: the app first opens another one (or a new, empty one if it was the only
    company, so the set-up screen shows). The data is moved to deleted-companies/, not erased."""
    b = h.body()
    with COMPANY_LOCK:
        reg = load_registry()
        if cid not in reg["order"]:
            raise ApiError("That company was not found.", 404)
        info = company_info(cid)
        if info["onboarded"] and str(b.get("name") or "").strip() != info["name"].strip():
            raise ApiError("The company name does not match. Type it exactly as shown.")
        if info["has_password"] and not _check_company_password(cid, b.get("password")):
            raise ApiError("Wrong password for that company.", 400)
        was_open = cid == STATE["company"]
        if was_open:
            shared = {k: v for k, v in get_settings().items() if k in APP_WIDE_KEYS}
            others = [o for o in reg["order"] if o != cid and company_info(o)["onboarded"]]
            if others:
                use_company(others[0])
            else:  # it was the only company: start a fresh, empty one
                new = new_company_slot()
                use_company(new)
                put_settings(shared)
                reg["order"].append(new)
            reg["active"] = STATE["company"]
        dest = archive_company(cid, reg)
        save_registry(reg)
    return {"ok": True, "moved_to": dest, "was_open": was_open, "active": STATE["company"]}


def api_reset(h, q):
    """Settings > Reset: every company is moved to deleted-companies/ and the app starts like new.
    On the set-up screen the app then offers to bring any of that data back (found_data)."""
    if str(h.body().get("confirm") or "").strip().upper() != "RESET":
        raise ApiError("Type RESET to confirm.")
    with COMPANY_LOCK:
        lang = get_settings().get("lang") or "en"
        reg = load_registry()
        use_company_none()
        moved = [archive_company(cid, reg) for cid in list(reg["order"])]
        reg = {"order": ["main"], "active": "main", "main_deleted": False}
        save_registry(reg)
        SESSIONS.clear()
        use_company("main")
        put_settings({"lang": lang})
    return {"ok": True, "moved": len(moved)}


def use_company_none():
    """Point the app away from every company file (so they can be moved)."""
    global DB_PATH, BACKUP_DIR
    DB_PATH, BACKUP_DIR = os.path.join(DATA_DIR, "reset-in-progress.db"), os.path.join(DATA_DIR, "backups-reset")
    STATE["company"] = "none"


def found_data():
    """Company data kept in deleted-companies/ (after a delete or a reset) that could be brought back."""
    out = []
    if not os.path.isdir(DELETED_DIR):
        return out
    for d in sorted(os.listdir(DELETED_DIR), key=lambda x: os.path.getmtime(os.path.join(DELETED_DIR, x)), reverse=True):
        path = os.path.join(DELETED_DIR, d, "eazy_invoice.db")
        if not os.path.isfile(path):
            continue
        ok, onboarded = db_is_ours(path)
        if not (ok and onboarded):
            continue
        item = {"folder": d, "name": "", "currency": "", "invoices": 0, "customers": 0, "has_password": False,
                "date": datetime.datetime.fromtimestamp(os.path.getmtime(os.path.join(DELETED_DIR, d))).strftime("%Y-%m-%d")}
        try:
            c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            try:
                st = dict(c.execute("SELECT key,value FROM settings WHERE key IN ('company_name','currency','password_hash')").fetchall())
                item.update(name=st.get("company_name") or d, currency=st.get("currency") or "", has_password=bool(st.get("password_hash")),
                            invoices=c.execute("SELECT COUNT(*) FROM invoices").fetchone()[0],
                            customers=c.execute("SELECT COUNT(*) FROM customers").fetchone()[0])
            finally:
                c.close()
        except sqlite3.Error:
            continue
        out.append(item)
    return out


def api_found_data(h, q):
    return {"found": found_data()}


def api_found_import(h, q):
    """Bring a kept company back into the company being set up (which must still be new and empty)."""
    folder = str(h.body().get("folder") or "")
    with COMPANY_LOCK:
        if folder not in {f["folder"] for f in found_data()}:
            raise ApiError("That data was not found.", 404)
        info = company_info(STATE["company"])
        if info["onboarded"] or not info.get("empty", True):
            raise ApiError("Data can only be brought back into a new, empty company.")
        src_dir = os.path.join(DELETED_DIR, folder)
        copy_db(os.path.join(src_dir, "eazy_invoice.db"), DB_PATH)
        init_db()
        old_backups = os.path.join(src_dir, "backups")
        if os.path.isdir(old_backups):
            os.makedirs(BACKUP_DIR, exist_ok=True)
            for f in os.listdir(old_backups):
                if not os.path.exists(os.path.join(BACKUP_DIR, f)):
                    try:
                        shutil.move(os.path.join(old_backups, f), os.path.join(BACKUP_DIR, f))
                    except OSError:
                        pass
        shutil.rmtree(src_dir, ignore_errors=True)  # its data is the open company again
        sessions().clear()
    s_ = get_settings()
    return {"ok": True, "company_name": s_.get("company_name"), "locked": bool(s_.get("password_hash"))}


# --------------------------------------------------------------------------- desktop shortcut & restart

def can_make_shortcut():
    return FROZEN and os.name == "nt"


def api_shortcut(h, q):
    """Put a shortcut on the Windows desktop. For a company other than the first one it opens that company."""
    if not can_make_shortcut():
        raise ApiError("Desktop shortcuts can be made by the Windows app only.")
    cid = str(h.body().get("company") or STATE["company"])
    reg = load_registry()
    if cid not in reg["order"]:
        raise ApiError("That company was not found.", 404)
    name = company_info(cid)["name"].strip()
    single = len(reg["order"]) == 1
    label = APP_NAME if single else f"{APP_NAME} - {name}"
    label = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "", label).strip(" .")[:80] or APP_NAME
    exe = os.path.abspath(sys.executable)
    env = dict(os.environ, EZ_NAME=label, EZ_EXE=exe, EZ_DIR=os.path.dirname(exe), EZ_ARGS="" if single else f"--company {cid}")
    script = ("$d=[Environment]::GetFolderPath('Desktop');$p=Join-Path $d ($env:EZ_NAME+'.lnk');"
              "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($p);$s.TargetPath=$env:EZ_EXE;$s.Arguments=$env:EZ_ARGS;"
              "$s.WorkingDirectory=$env:EZ_DIR;$s.IconLocation=$env:EZ_EXE+',0';$s.Description='Eazy Invoice';$s.Save();Write-Output $p")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
                           env=env, capture_output=True, text=True, timeout=30, creationflags=0x08000000)  # CREATE_NO_WINDOW
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ApiError(f"Could not make the shortcut ({e.__class__.__name__}).")
    path = (r.stdout or "").strip().splitlines()[-1:] or [""]
    if r.returncode != 0 or not path[0] or not os.path.isfile(path[0]):
        raise ApiError("Could not make the shortcut on the desktop.")
    return {"ok": True, "path": path[0], "label": label}


def spawn_new_copy(args):
    """Start this .exe again as a separate program (used to restart after an update).
    It must unpack into its own temp folder: without a fresh PyInstaller environment it would reuse this copy's
    folder, and Windows then shows "Failed to remove temporary directory" when this copy exits."""
    exe = os.path.abspath(sys.executable)
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("_PYI_", "_MEI"))}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    subprocess.Popen([exe] + list(args), close_fds=True, creationflags=flags, env=env, cwd=os.path.dirname(exe))


def restart_app(args):
    """Stop this copy (server, tray, window) and start a fresh one with `args`."""
    srv = STATE["server"]
    srv.shutdown()
    srv.server_close()
    stop_tray()
    spawn_new_copy(args)
    win = STATE.get("window")
    if win:  # close the window normally so WebView2 lets go of its files, then leave
        try:
            STATE["quitting"] = True
            win.destroy()
        except Exception:  # noqa
            pass
        time.sleep(1.0)
    os._exit(0)


# --------------------------------------------------------------------------- helpers

class ApiError(Exception):
    def __init__(self, msg, code=400):
        super().__init__(msg)
        self.code = code


def today():
    return datetime.date.today().isoformat()


def to_int(v, default=0):
    try:
        return int(round(float(v)))
    except (TypeError, ValueError):
        return default


def to_float(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def valid_date(s):
    try:
        datetime.date.fromisoformat(s)
        return s
    except (TypeError, ValueError):
        return None


def compute_totals(items, discount_type, discount_value, tax_rate):
    sub = sum(it["amount"] for it in items)
    if discount_type == "fixed":
        disc = min(max(to_int(discount_value), 0), sub)
    else:
        disc = int(round(sub * min(max(to_float(discount_value), 0), 100) / 100))
    taxable = sub - disc
    tax = int(round(taxable * max(to_float(tax_rate), 0) / 100))
    return {"subtotal": sub, "discount_total": disc, "tax_total": tax, "total": taxable + tax}


def display_status(d):
    if d["status"] == "void":
        return "void"
    if d["status"] == "draft":
        return "draft"
    if d["paid_total"] >= d["total"]:
        return "paid"
    if d["paid_total"] > 0:
        return "partial"
    if d.get("due_date") and d["due_date"] < today():
        return "overdue"
    return "sent"


def inv_dict(r):
    d = dict(r)
    try:
        snap = json.loads(d.get("customer_snapshot") or "{}")
    except ValueError:
        snap = {}
    d["customer"] = snap
    d["customer_name"] = snap.get("name") or "—"
    d["display_status"] = display_status(d)
    d["balance"] = max(d["total"] - d["paid_total"], 0) if d["status"] != "void" else 0
    d.pop("customer_snapshot", None)
    return d


def next_number(c=None):
    s = get_settings()
    prefix = s.get("invoice_prefix", "")
    pad = max(min(to_int(s.get("number_padding"), 4), 10), 1)
    n = max(to_int(s.get("next_number"), 1), 1)
    own = c is None
    if own:
        conn = sqlite3.connect(DB_PATH)
    else:
        conn = c
    try:
        while True:
            num = f"{prefix}{str(n).zfill(pad)}"
            if not conn.execute("SELECT 1 FROM invoices WHERE number=? COLLATE NOCASE", (num,)).fetchone():
                return num
            n += 1
    finally:
        if own:
            conn.close()


NUMBER_SERIES = {  # kind: (prefix setting, next setting, table, column)
    "receipt": ("receipt_prefix", "next_receipt", "payments", "receipt_no"),
    "do": ("do_prefix", "next_do", "invoices", "do_number"),
    "quote": ("quote_prefix", "next_quote", "quotes", "number"),
}


def peek_number(c, kind):
    """The number take_number would give, without using it up (shown in the editor for a new quotation)."""
    pkey, nkey, table, col = NUMBER_SERIES[kind]
    st = {r[0]: r[1] for r in c.execute("SELECT key,value FROM settings WHERE key IN (?,?,?)", (pkey, nkey, "number_padding"))}
    prefix = st.get(pkey) if st.get(pkey) is not None else DEFAULT_SETTINGS[pkey]
    pad = max(min(to_int(st.get("number_padding"), 4), 10), 1)
    n = max(to_int(st.get(nkey), 1), 1)
    while c.execute(f"SELECT 1 FROM {table} WHERE {col}=? COLLATE NOCASE", (f"{prefix}{str(n).zfill(pad)}",)).fetchone():
        n += 1
    return f"{prefix}{str(n).zfill(pad)}"


def number_taken(c, table, number, own_id):
    """INV-1 and inv-1 count as the same number. A document that keeps the number it already has can always be saved
    (older data may hold two that differ only in capitals)."""
    return bool(c.execute(f"SELECT 1 FROM {table} WHERE number=? COLLATE NOCASE AND id<>? "
                          f"AND NOT EXISTS (SELECT 1 FROM {table} me WHERE me.id=? AND me.number=?)", (number, own_id, own_id, number)).fetchone())


def bump_series(c, kind, number):
    """After saving `number`, move the series on past it (same idea as bump_number for invoices)."""
    pkey, nkey, _t, _c = NUMBER_SERIES[kind]
    st = {r[0]: r[1] for r in c.execute("SELECT key,value FROM settings WHERE key IN (?,?)", (pkey, nkey))}
    prefix = st.get(pkey) if st.get(pkey) is not None else DEFAULT_SETTINGS[pkey]
    rest = number[len(prefix):] if number.startswith(prefix) else ""
    if rest.isdigit() and int(rest) + 1 > to_int(st.get(nkey), 1):
        c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (nkey, str(int(rest) + 1)))


def take_number(c, kind):
    """Next free receipt / delivery-order number, using connection `c` (so it works inside a transaction)."""
    pkey, nkey, table, col = NUMBER_SERIES[kind]
    st = {r[0]: r[1] for r in c.execute("SELECT key,value FROM settings WHERE key IN (?,?,?)", (pkey, nkey, "number_padding"))}
    prefix = st.get(pkey) if st.get(pkey) is not None else DEFAULT_SETTINGS[pkey]
    pad = max(min(to_int(st.get("number_padding"), 4), 10), 1)
    n = max(to_int(st.get(nkey), 1), 1)
    while c.execute(f"SELECT 1 FROM {table} WHERE {col}=? COLLATE NOCASE", (f"{prefix}{str(n).zfill(pad)}",)).fetchone():
        n += 1
    c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (nkey, str(n + 1)))
    return f"{prefix}{str(n).zfill(pad)}"


def bump_number(number):
    s = get_settings()
    prefix = s.get("invoice_prefix", "")
    if number.startswith(prefix):
        rest = number[len(prefix):]
        if rest.isdigit():
            n = int(rest) + 1
            if n > to_int(s.get("next_number"), 1):
                put_settings({"next_number": n})


def money(cents, sym):
    v = cents / 100
    return f"{'-' if v < 0 else ''}{sym} {abs(v):,.2f}"


def nice_date(s):
    try:
        d = datetime.date.fromisoformat(s)
        return f"{d.day} {d.strftime('%b %Y')}"
    except (TypeError, ValueError):
        return "—"


def fmt_qty(q):
    return f"{q:g}" if abs(q - round(q)) > 1e-9 else str(int(round(q)))


# --------------------------------------------------------------------------- API handlers

def recalc_paid(c, inv_id):
    paid = c.execute("SELECT COALESCE(SUM(amount),0) FROM payments WHERE invoice_id=?", (inv_id,)).fetchone()[0]
    c.execute("UPDATE invoices SET paid_total=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", (paid, inv_id))


def load_invoice(c, inv_id):
    r = c.execute("SELECT * FROM invoices WHERE id=?", (inv_id,)).fetchone()
    if not r:
        raise ApiError("Invoice not found.", 404)
    d = inv_dict(r)
    if d["customer_id"]:  # contact details may have been added after the invoice was made
        cu = c.execute("SELECT phone, email FROM customers WHERE id=?", (d["customer_id"],)).fetchone()
        if cu:
            d["contact"] = {"phone": cu["phone"] or d["customer"].get("phone") or "", "email": cu["email"] or d["customer"].get("email") or ""}
    d.setdefault("contact", {"phone": d["customer"].get("phone") or "", "email": d["customer"].get("email") or ""})
    d["items"] = [dict(x) for x in c.execute("SELECT * FROM invoice_items WHERE invoice_id=? ORDER BY position,id", (inv_id,))]
    d["payments"] = [dict(x) for x in c.execute("SELECT * FROM payments WHERE invoice_id=? ORDER BY date DESC,id DESC", (inv_id,))]
    qr = c.execute("SELECT id, number FROM quotes WHERE invoice_id=? ORDER BY id LIMIT 1", (inv_id,)).fetchone()
    d["quote"] = dict(qr) if qr else None
    d["mails"] = [dict(x) for x in c.execute("SELECT * FROM mails WHERE invoice_id=? ORDER BY id", (inv_id,))]
    return d


def api_dashboard(h, q):
    t = datetime.date.today()
    with DB() as c:
        rows = [inv_dict(r) for r in c.execute("SELECT * FROM invoices ORDER BY issue_date DESC, id DESC")]
        pays = [dict(r) for r in c.execute("SELECT date, amount FROM payments")]
        customers = c.execute("SELECT COUNT(*) FROM customers").fetchone()[0]
        mail_failed = [dict(r) for r in c.execute("SELECT i.id, i.number, m.note FROM mails m JOIN invoices i ON i.id=m.invoice_id "
                                                  "WHERE m.status='failed' AND m.updated_at>=? ORDER BY m.id DESC",
                                                  ((t - datetime.timedelta(days=7)).isoformat(),))]
        quotes = [quote_dict(r) for r in c.execute("SELECT * FROM quotes WHERE status='sent' AND invoice_id IS NULL")]
    active = [r for r in rows if r["status"] not in ("draft", "void")]
    outstanding = sum(r["balance"] for r in active)
    overdue = [r for r in active if r["display_status"] == "overdue"]
    month_key = t.strftime("%Y-%m")
    received_month = sum(p["amount"] for p in pays if (p["date"] or "").startswith(month_key))
    invoiced_year = sum(r["total"] for r in active if (r["issue_date"] or "").startswith(str(t.year)))
    monthly = []
    y, m = t.year, t.month
    keys = []
    for _ in range(6):
        keys.append((y, m))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    for y, m in reversed(keys):
        k = f"{y:04d}-{m:02d}"
        monthly.append({
            "label": datetime.date(y, m, 1).strftime("%b"),
            "received": sum(p["amount"] for p in pays if (p["date"] or "").startswith(k)),
            "invoiced": sum(r["total"] for r in active if (r["issue_date"] or "").startswith(k)),
        })
    return {
        "stats": {
            "outstanding": outstanding, "overdue": sum(r["balance"] for r in overdue), "overdue_count": len(overdue),
            "received_month": received_month, "invoiced_year": invoiced_year,
            "invoice_count": len(rows), "customer_count": customers,
            "unpaid_count": len([r for r in active if r["balance"] > 0]),
        },
        "monthly": monthly,
        "recent": rows[:6],
        "attention": sorted(overdue, key=lambda r: r["due_date"] or "")[:5],
        "todo": todo_list(rows, quotes),
        "mail_failed": mail_failed,
        "guide": guide_state(rows, customers, len(pays)),
    }


def todo_list(rows, quotes):
    """Dashboard "To do today": overdue invoices, invoices due within 3 days, unsent drafts, quotations about to expire."""
    t = datetime.date.today()

    def days(iso):
        try:
            return (datetime.date.fromisoformat(iso) - t).days
        except (TypeError, ValueError):
            return None
    out = []
    for r in rows:
        if r["status"] in ("draft", "void"):
            continue
        d = days(r["due_date"])
        if r["balance"] > 0 and d is not None and d <= 3:
            out.append({"kind": "invoice", "id": r["id"], "number": r["number"], "customer_name": r["customer_name"],
                        "amount": r["balance"], "reason": "overdue" if d < 0 else "due", "days": abs(d), "order": (0 if d < 0 else 1, d)})
    for q in quotes:
        d = days(q["valid_until"])
        if d is not None and 0 <= d <= 3:
            out.append({"kind": "quote", "id": q["id"], "number": q["number"], "customer_name": q["customer_name"],
                        "amount": q["total"], "reason": "quote", "days": d, "order": (2, d)})
    for r in rows:
        if r["status"] == "draft":
            out.append({"kind": "invoice", "id": r["id"], "number": r["number"], "customer_name": r["customer_name"],
                        "amount": r["total"], "reason": "draft", "days": 0, "order": (3, 0)})
    out.sort(key=lambda x: x.pop("order"))
    return {"items": out[:8], "count": len(out)}


def guide_state(rows, customers, payments):
    """Progress of the "Get started" checklist on the dashboard."""
    s = get_settings()
    unpaid = [r for r in rows if r["status"] not in ("draft", "void") and r["balance"] > 0]
    drafts = [r for r in rows if r["status"] == "draft"]
    return {
        "dismissed": s.get("guide_dismissed") == "1",
        "profile": bool((s.get("company_address") or "").strip() and (s.get("company_phone") or s.get("company_email"))),
        "payment": bool((s.get("payment_info") or "").strip()),
        "customer": customers > 0,
        "invoice": bool(rows),
        "sent": any(r["status"] != "draft" for r in rows),
        "paid": payments > 0,
        "draft_id": drafts[0]["id"] if drafts else None,
        "unpaid_id": unpaid[0]["id"] if unpaid else None,
    }


def api_customers_list(h, q):
    with DB() as c:
        rows = c.execute("""
          SELECT cu.*, COUNT(i.id) AS invoice_count,
            COALESCE(SUM(CASE WHEN i.status NOT IN ('draft','void') AND i.total > i.paid_total
                         THEN i.total - i.paid_total ELSE 0 END),0) AS outstanding
          FROM customers cu LEFT JOIN invoices i ON i.customer_id = cu.id
          GROUP BY cu.id ORDER BY cu.name COLLATE NOCASE""").fetchall()
    return [dict(r) for r in rows]


CUSTOMER_FIELDS = ["name", "company", "email", "phone", "address", "tax_id", "notes", "id_type", "id_no", "sst_no"]
SNAPSHOT_FIELDS = ("name", "company", "email", "phone", "address", "tax_id", "id_type", "id_no", "sst_no")


def _customer_values(b):
    vals = {k: str(b.get(k) or "").strip() for k in CUSTOMER_FIELDS}
    if not vals["name"]:
        raise ApiError("Customer name is required.")
    return vals


def api_customer_create(h, q):
    v = _customer_values(h.body())
    with DB() as c:
        cur = c.execute(f"INSERT INTO customers({','.join(CUSTOMER_FIELDS)}) VALUES({','.join('?' * len(CUSTOMER_FIELDS))})",
                        [v[k] for k in CUSTOMER_FIELDS])
        return dict(c.execute("SELECT * FROM customers WHERE id=?", (cur.lastrowid,)).fetchone())


def api_customer_update(h, q, cid):
    v = _customer_values(h.body())
    with DB() as c:
        c.execute(f"UPDATE customers SET {','.join(k + '=?' for k in CUSTOMER_FIELDS)} WHERE id=?",
                  [v[k] for k in CUSTOMER_FIELDS] + [int(cid)])
        r = c.execute("SELECT * FROM customers WHERE id=?", (int(cid),)).fetchone()
        if not r:
            raise ApiError("Customer not found.", 404)
        return dict(r)


def api_customer_delete(h, q, cid):
    with DB() as c:
        n = c.execute("SELECT COUNT(*) FROM invoices WHERE customer_id=?", (int(cid),)).fetchone()[0]
        if n:
            raise ApiError(f"This customer has {n} invoice(s). Delete those invoices first.")
        n = c.execute("SELECT COUNT(*) FROM quotes WHERE customer_id=?", (int(cid),)).fetchone()[0]
        if n:
            raise ApiError(f"This customer has {n} quotation(s). Delete those quotations first.")
        if c.execute("SELECT 1 FROM recurring WHERE customer_id=?", (int(cid),)).fetchone():
            raise ApiError("This customer has a recurring invoice. Delete that first.")
        c.execute("DELETE FROM customers WHERE id=?", (int(cid),))
    return {"ok": True}


def api_products_list(h, q):
    with DB() as c:
        return [dict(r) for r in c.execute("SELECT * FROM products ORDER BY name COLLATE NOCASE")]


def _product_values(b):
    name = str(b.get("name") or "").strip()
    if not name:
        raise ApiError("Item name is required.")
    return [name, str(b.get("description") or "").strip(), str(b.get("unit") or "").strip(), max(to_int(b.get("price")), 0),
            str(b.get("class_code") or "").strip()[:10]]


def api_product_create(h, q):
    v = _product_values(h.body())
    with DB() as c:
        cur = c.execute("INSERT INTO products(name,description,unit,price,class_code) VALUES(?,?,?,?,?)", v)
        return dict(c.execute("SELECT * FROM products WHERE id=?", (cur.lastrowid,)).fetchone())


def api_product_update(h, q, pid):
    v = _product_values(h.body())
    with DB() as c:
        c.execute("UPDATE products SET name=?,description=?,unit=?,price=?,class_code=? WHERE id=?", v + [int(pid)])
    return {"ok": True}


def api_product_delete(h, q, pid):
    with DB() as c:
        c.execute("DELETE FROM products WHERE id=?", (int(pid),))
    return {"ok": True}


def api_invoices_list(h, q):
    with DB() as c:
        rows = [inv_dict(r) for r in c.execute("SELECT * FROM invoices ORDER BY issue_date DESC, id DESC")]
    cid = q.get("customer", [""])[0]
    if cid:
        rows = [r for r in rows if str(r["customer_id"]) == cid]
    return rows


def parse_items(b):
    items = []
    for it in b.get("items") or []:
        desc = str(it.get("description") or "").strip()
        details = str(it.get("details") or "").strip()
        qty = to_float(it.get("qty"), 0)
        price = to_int(it.get("unit_price"))
        if not desc and not details and not price:
            continue
        if not desc:
            raise ApiError("Every line item needs a description.")
        items.append({"description": desc, "details": details, "qty": qty, "unit_price": price,
                      "amount": int(round(qty * price)), "class_code": str(it.get("class_code") or "").strip()[:10]})
    if not items:
        raise ApiError("Add at least one line item.")
    return items


def _save_invoice(h, inv_id=None):
    b = h.body()
    with DB() as c:
        cust = c.execute("SELECT * FROM customers WHERE id=?", (to_int(b.get("customer_id")),)).fetchone()
        if not cust:
            raise ApiError("Please choose a customer.")
        number = str(b.get("number") or "").strip()
        if not number:
            raise ApiError("Invoice number is required.")
        if number_taken(c, "invoices", number, inv_id or 0):
            raise ApiError(f"Invoice number {number} is already used.")
        issue = valid_date(b.get("issue_date")) or today()
        due = valid_date(b.get("due_date")) or issue
        items = parse_items(b)
        dtype = "fixed" if b.get("discount_type") == "fixed" else "percent"
        dval = to_float(b.get("discount_value"))
        rate = to_float(b.get("tax_rate"))
        tot = compute_totals(items, dtype, dval, rate)
        snap = json.dumps({k: cust[k] for k in SNAPSHOT_FIELDS})
        status = b.get("status")
        fields = dict(number=number, customer_id=cust["id"], customer_snapshot=snap, issue_date=issue, due_date=due,
                      discount_type=dtype, discount_value=dval, tax_label=str(b.get("tax_label") or "Tax").strip() or "Tax",
                      tax_rate=rate, notes=str(b.get("notes") or ""), terms=str(b.get("terms") or ""), **tot)
        if status in ("draft", "sent"):
            fields["status"] = status
        if "payment_info" in b:
            fields["payment_info"] = str(b.get("payment_info") or "")
        if inv_id:
            if not c.execute("SELECT 1 FROM invoices WHERE id=?", (inv_id,)).fetchone():
                raise ApiError("Invoice not found.", 404)
            c.execute(f"UPDATE invoices SET {','.join(k + '=?' for k in fields)}, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                      list(fields.values()) + [inv_id])
            c.execute("DELETE FROM invoice_items WHERE invoice_id=?", (inv_id,))
        else:
            fields.setdefault("status", "draft")
            cur = c.execute(f"INSERT INTO invoices({','.join(fields)}) VALUES({','.join('?' * len(fields))})", list(fields.values()))
            inv_id = cur.lastrowid
        for i, it in enumerate(items):
            c.execute("INSERT INTO invoice_items(invoice_id,position,description,details,qty,unit_price,amount,class_code) VALUES(?,?,?,?,?,?,?,?)",
                      (inv_id, i, it["description"], it["details"], it["qty"], it["unit_price"], it["amount"], it["class_code"]))
    bump_number(number)
    with DB() as c:
        return load_invoice(c, inv_id)


def api_invoice_create(h, q):
    return _save_invoice(h)


def api_invoice_update(h, q, iid):
    return _save_invoice(h, int(iid))


def api_invoice_get(h, q, iid):
    with DB() as c:
        inv = load_invoice(c, int(iid))
    s = get_settings()
    if s.get("einvoice_enabled") == "1":
        inv["einvoice_issues"] = einvoice_issues(inv, s)
    return inv


def api_invoice_delete(h, q, iid):
    with DB() as c:
        c.execute("DELETE FROM invoices WHERE id=?", (int(iid),))
        c.execute("UPDATE quotes SET invoice_id=NULL WHERE invoice_id=?", (int(iid),))  # the quotation can be converted again
    return {"ok": True}


def api_invoice_status(h, q, iid):
    st = h.body().get("status")
    if st not in ("draft", "sent", "void"):
        raise ApiError("Unknown status.")
    with DB() as c:
        c.execute("UPDATE invoices SET status=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", (st, int(iid)))
        return load_invoice(c, int(iid))


def api_invoice_duplicate(h, q, iid):
    with DB() as c:
        src = c.execute("SELECT * FROM invoices WHERE id=?", (int(iid),)).fetchone()
        if not src:
            raise ApiError("Invoice not found.", 404)
        num = next_number(c)
        s = get_settings()
        issue = today()
        due = (datetime.date.today() + datetime.timedelta(days=to_int(s.get("default_due_days"), 14))).isoformat()
        cols = ["customer_id", "customer_snapshot", "discount_type", "discount_value", "tax_label", "tax_rate",
                "notes", "terms", "payment_info", "subtotal", "discount_total", "tax_total", "total"]
        cur = c.execute(f"INSERT INTO invoices(number,issue_date,due_date,status,{','.join(cols)}) VALUES(?,?,?,'draft',{','.join('?' * len(cols))})",
                        [num, issue, due] + [src[k] for k in cols])
        new_id = cur.lastrowid
        c.execute("""INSERT INTO invoice_items(invoice_id,position,description,details,qty,unit_price,amount,class_code)
                     SELECT ?,position,description,details,qty,unit_price,amount,class_code FROM invoice_items WHERE invoice_id=?""",
                  (new_id, int(iid)))
    bump_number(num)
    return {"id": new_id}


# --------------------------------------------------------------------------- quotations
# A quotation has the same lines and totals as an invoice but no payments. "Convert to invoice" copies it into a new draft invoice.

def quote_dict(r):
    d = dict(r)
    try:
        snap = json.loads(d.get("customer_snapshot") or "{}")
    except ValueError:
        snap = {}
    d["customer"] = snap
    d["customer_name"] = snap.get("name") or "—"
    st = d["status"]
    if d.get("invoice_id"):
        st = "invoiced"
    elif st == "sent" and d.get("valid_until") and d["valid_until"] < today():
        st = "expired"
    d["display_status"] = st
    d.pop("customer_snapshot", None)
    return d


def load_quote(c, qid):
    r = c.execute("SELECT * FROM quotes WHERE id=?", (qid,)).fetchone()
    if not r:
        raise ApiError("Quotation not found.", 404)
    d = quote_dict(r)
    d["contact"] = {"phone": d["customer"].get("phone") or "", "email": d["customer"].get("email") or ""}
    if d["customer_id"]:
        cu = c.execute("SELECT phone, email FROM customers WHERE id=?", (d["customer_id"],)).fetchone()
        if cu:
            d["contact"] = {"phone": cu["phone"] or d["contact"]["phone"], "email": cu["email"] or d["contact"]["email"]}
    d["items"] = [dict(x) for x in c.execute("SELECT * FROM quote_items WHERE quote_id=? ORDER BY position,id", (qid,))]
    d["invoice_number"] = None
    if d["invoice_id"]:
        ir = c.execute("SELECT number FROM invoices WHERE id=?", (d["invoice_id"],)).fetchone()
        d["invoice_number"] = ir["number"] if ir else None
    return d


def api_quotes_list(h, q):
    with DB() as c:
        rows = [quote_dict(r) for r in c.execute("SELECT * FROM quotes ORDER BY issue_date DESC, id DESC")]
    cid = q.get("customer", [""])[0]
    if cid:
        rows = [r for r in rows if str(r["customer_id"]) == cid]
    return rows


def _save_quote(h, qid=None):
    b = h.body()
    with DB() as c:
        cust = c.execute("SELECT * FROM customers WHERE id=?", (to_int(b.get("customer_id")),)).fetchone()
        if not cust:
            raise ApiError("Please choose a customer.")
        number = str(b.get("number") or "").strip()
        if not number:
            raise ApiError("Quotation number is required.")
        if number_taken(c, "quotes", number, qid or 0):
            raise ApiError(f"Quotation number {number} is already used.")
        issue = valid_date(b.get("issue_date")) or today()
        valid = valid_date(b.get("valid_until")) or issue
        items = parse_items(b)
        dtype = "fixed" if b.get("discount_type") == "fixed" else "percent"
        dval = to_float(b.get("discount_value"))
        rate = to_float(b.get("tax_rate"))
        fields = dict(number=number, customer_id=cust["id"], customer_snapshot=json.dumps({k: cust[k] for k in SNAPSHOT_FIELDS}),
                      issue_date=issue, valid_until=valid, discount_type=dtype, discount_value=dval,
                      tax_label=str(b.get("tax_label") or "Tax").strip() or "Tax", tax_rate=rate,
                      notes=str(b.get("notes") or ""), terms=str(b.get("terms") or ""), **compute_totals(items, dtype, dval, rate))
        if b.get("status") in ("draft", "sent"):
            fields["status"] = b["status"]
            if b["status"] == "sent":
                fields["sent_at"] = datetime.datetime.now().isoformat(" ", "seconds")
        if qid:
            old = c.execute("SELECT status, sent_at FROM quotes WHERE id=?", (qid,)).fetchone()
            if not old:
                raise ApiError("Quotation not found.", 404)
            if old["sent_at"]:
                fields.pop("sent_at", None)
            c.execute(f"UPDATE quotes SET {','.join(k + '=?' for k in fields)}, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                      list(fields.values()) + [qid])
            c.execute("DELETE FROM quote_items WHERE quote_id=?", (qid,))
        else:
            fields.setdefault("status", "draft")
            qid = c.execute(f"INSERT INTO quotes({','.join(fields)}) VALUES({','.join('?' * len(fields))})", list(fields.values())).lastrowid
        for i, it in enumerate(items):
            c.execute("INSERT INTO quote_items(quote_id,position,description,details,qty,unit_price,amount,class_code) VALUES(?,?,?,?,?,?,?,?)",
                      (qid, i, it["description"], it["details"], it["qty"], it["unit_price"], it["amount"], it["class_code"]))
        bump_series(c, "quote", number)
        return load_quote(c, qid)


def api_quote_create(h, q):
    return _save_quote(h)


def api_quote_update(h, q, qid):
    return _save_quote(h, int(qid))


def api_quote_get(h, q, qid):
    with DB() as c:
        return load_quote(c, int(qid))


def api_quote_delete(h, q, qid):
    with DB() as c:
        c.execute("DELETE FROM quotes WHERE id=?", (int(qid),))
    return {"ok": True}


def api_quote_status(h, q, qid):
    st = h.body().get("status")
    if st not in ("draft", "sent", "accepted", "declined"):
        raise ApiError("Unknown status.")
    with DB() as c:
        load_quote(c, int(qid))
        c.execute("UPDATE quotes SET status=?, sent_at=CASE WHEN ?<>'draft' THEN COALESCE(sent_at, CURRENT_TIMESTAMP) ELSE sent_at END, "
                  "updated_at=CURRENT_TIMESTAMP WHERE id=?", (st, st, int(qid)))
        return load_quote(c, int(qid))


def api_quote_duplicate(h, q, qid):
    with DB() as c:
        src = c.execute("SELECT * FROM quotes WHERE id=?", (int(qid),)).fetchone()
        if not src:
            raise ApiError("Quotation not found.", 404)
        num = take_number(c, "quote")
        days = to_int(get_settings().get("quote_valid_days"), 30)
        cols = ["customer_id", "customer_snapshot", "discount_type", "discount_value", "tax_label", "tax_rate",
                "notes", "terms", "subtotal", "discount_total", "tax_total", "total"]
        new_id = c.execute(f"INSERT INTO quotes(number,issue_date,valid_until,status,{','.join(cols)}) VALUES(?,?,?,'draft',{','.join('?' * len(cols))})",
                           [num, today(), (datetime.date.today() + datetime.timedelta(days=days)).isoformat()] + [src[k] for k in cols]).lastrowid
        c.execute("""INSERT INTO quote_items(quote_id,position,description,details,qty,unit_price,amount,class_code)
                     SELECT ?,position,description,details,qty,unit_price,amount,class_code FROM quote_items WHERE quote_id=?""",
                  (new_id, int(qid)))
    return {"id": new_id}


def api_quote_convert(h, q, qid):
    """Copy the quotation into a new draft invoice (today's date, normal due date) and mark the quotation accepted."""
    with DB() as c:
        src = c.execute("SELECT * FROM quotes WHERE id=?", (int(qid),)).fetchone()
        if not src:
            raise ApiError("Quotation not found.", 404)
        if src["invoice_id"] and c.execute("SELECT 1 FROM invoices WHERE id=?", (src["invoice_id"],)).fetchone():
            return {"id": src["invoice_id"], "existing": True}
        num = next_number(c)
        s = get_settings()
        due = (datetime.date.today() + datetime.timedelta(days=to_int(s.get("default_due_days"), 14))).isoformat()
        cols = ["customer_id", "customer_snapshot", "discount_type", "discount_value", "tax_label", "tax_rate",
                "notes", "terms", "subtotal", "discount_total", "tax_total", "total"]
        inv_id = c.execute(f"INSERT INTO invoices(number,issue_date,due_date,status,{','.join(cols)}) VALUES(?,?,?,'draft',{','.join('?' * len(cols))})",
                           [num, today(), due] + [src[k] for k in cols]).lastrowid
        c.execute("""INSERT INTO invoice_items(invoice_id,position,description,details,qty,unit_price,amount,class_code)
                     SELECT ?,position,description,details,qty,unit_price,amount,class_code FROM quote_items WHERE quote_id=?""",
                  (inv_id, int(qid)))
        c.execute("UPDATE quotes SET invoice_id=?, status='accepted', updated_at=CURRENT_TIMESTAMP WHERE id=?", (inv_id, int(qid)))
    bump_number(num)
    return {"id": inv_id, "existing": False}


def quote_pdf_bytes(qid):
    with DB() as c:
        qt = load_quote(c, int(qid))
    s = get_settings()
    return qt, need_fpdf(render_doc_pdf, quote_spec(qt, s), s)


def api_quote_pdf(h, q, qid):
    qt, data = quote_pdf_bytes(qid)
    send_file(h, data, pdf_name(qt["number"]), inline=q.get("inline", [""])[0] == "1")


def api_quote_share(h, q, qid):
    with DB() as c:
        qt = load_quote(c, int(qid))
    s = get_settings()
    L = SHARE_TEXT[doc_lang(s)]
    company = s.get("company_name") or ""
    name = (qt["customer"].get("name") or "").strip()
    v = {"company": company, "no": qt["number"], "total": money(qt["total"], s.get("currency_symbol") or s.get("currency") or ""),
         "valid": doc_date(s, qt["valid_until"]), "hi": L["hi"].format(name=name) if name else L["hi0"],
         "bye": L["bye"].format(company=company)}
    subject, body = (t.format(**v) for t in L["quote_follow" if q.get("remind", [""])[0] == "1" and qt["status"] != "draft" else "quote"])
    return {"kind": "quote", "subject": subject, "message": body, "email": qt["contact"]["email"],
            "smtp_ready": smtp_ready(s), "pdf_name": pdf_name(qt["number"])}


def quote_mark_sent(qid):
    with DB() as c:
        c.execute("UPDATE quotes SET status=CASE WHEN status='draft' THEN 'sent' ELSE status END, "
                  "sent_at=COALESCE(sent_at, CURRENT_TIMESTAMP), updated_at=CURRENT_TIMESTAMP WHERE id=?", (int(qid),))


def api_quote_mark_shared(h, q, qid):
    quote_mark_sent(qid)
    with DB() as c:
        return load_quote(c, int(qid))


def api_quote_email(h, q, qid):
    b = h.body()
    qt, data = quote_pdf_bytes(qid)
    send_email(get_settings(), b.get("to"), b.get("subject"), b.get("body"), (pdf_name(qt["number"]), data))
    quote_mark_sent(qid)
    return {"ok": True}


# --------------------------------------------------------------------------- statement of account
# One customer's unpaid invoices (sent, part-paid, overdue) on one page, with the total still owed.

def load_statement(c, cid):
    cu = c.execute("SELECT * FROM customers WHERE id=?", (int(cid),)).fetchone()
    if not cu:
        raise ApiError("Customer not found.", 404)
    rows = [inv_dict(r) for r in c.execute("SELECT * FROM invoices WHERE customer_id=? AND status NOT IN ('draft','void') "
                                            "ORDER BY issue_date, id", (int(cid),))]
    rows = [r for r in rows if r["balance"] > 0]
    if not rows:
        raise ApiError("This customer has no unpaid invoices.")
    return dict(cu), rows


def statement_spec(cu, rows, s):
    sym = s.get("currency_symbol") or s.get("currency") or ""
    t = datetime.date.today()
    total = sum(r["balance"] for r in rows)
    overdue = sum(r["balance"] for r in rows if r["display_status"] == "overdue")
    number = f"SOA-{t:%Y%m%d}-{cu['id']}"
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "-", cu.get("name") or "").strip(" .")
    out = []
    for i, r in enumerate(rows, 1):
        det = f"{T(s, 'Issue date')} {doc_date(s, r['issue_date'])}"
        if r["display_status"] == "overdue":
            det += f" · {T(s, 'Overdue')}"
        out.append({"no": str(i), "description": r["number"], "details": det, "due": doc_date(s, r["due_date"]),
                    "total": money(r["total"], sym), "paid": money(r["paid_total"], sym), "bal": money(r["balance"], sym)})
    totals = []
    if overdue:
        totals.append((T(s, "Overdue"), money(overdue, sym), "n"))
    totals.append((T(s, "Total outstanding"), money(total, sym), "b"))
    info = (s.get("payment_info") or "").strip()
    return {
        "title": T(s, "STATEMENT"), "number": number, "file_title": f"{T(s, 'Statement')} - {name or cu['id']} - {t.isoformat()}",
        "badge": None, "stamp": None, "stamp_kind": None,
        "party_label": T(s, "Statement for"), "party": {k: cu.get(k) or "" for k in SNAPSHOT_FIELDS},
        "facts": [(T(s, "Date"), doc_date(s, t.isoformat())), (T(s, "Unpaid invoices"), str(len(rows)))],
        "big": (T(s, "Total outstanding"), money(total, sym)),
        "columns": [("#", 8.0, "L", "no"), (T(s, "Invoice"), None, "L", "description"), (T(s, "Due date"), 28.0, "R", "due"),
                    (T(s, "Total"), 29.0, "R", "total"), (T(s, "Paid"), 27.0, "R", "paid"), (T(s, "Balance"), 30.0, "R", "bal")],
        "rows": out, "totals": totals,
        "blocks": [(T(s, t_), v) for t_, v in (("Payment details", info), ("Notes", T(s, "soa_note"))) if v],
        "signatures": None,
    }


def statement_pdf(cid):
    with DB() as c:
        cu, rows = load_statement(c, cid)
    s = get_settings()
    spec = statement_spec(cu, rows, s)
    return cu, rows, spec["file_title"] + ".pdf", need_fpdf(render_doc_pdf, spec, s)


def api_statement_pdf(h, q, cid):
    _cu, _rows, fname, data = statement_pdf(cid)
    send_file(h, data, fname, inline=q.get("inline", [""])[0] == "1")


def api_statement_share(h, q, cid):
    with DB() as c:
        cu, rows = load_statement(c, cid)
    s = get_settings()
    L = SHARE_TEXT[doc_lang(s)]
    company = s.get("company_name") or ""
    name = (cu.get("name") or "").strip()
    info = (s.get("payment_info") or "").strip()
    v = {"company": company, "date": doc_date(s, today()), "n": len(rows),
         "bal": money(sum(r["balance"] for r in rows), s.get("currency_symbol") or s.get("currency") or ""),
         "hi": L["hi"].format(name=name) if name else L["hi0"], "bye": L["bye"].format(company=company),
         "how": L["how"].format(info=info) if info else ""}
    subject, body = (t.format(**v) for t in L["statement"])
    return {"kind": "statement", "subject": subject, "message": body, "email": cu.get("email") or "",
            "smtp_ready": smtp_ready(s), "pdf_name": statement_spec(cu, rows, s)["file_title"] + ".pdf"}


def api_statement_email(h, q, cid):
    b = h.body()
    _cu, _rows, fname, data = statement_pdf(cid)
    send_email(get_settings(), b.get("to"), b.get("subject"), b.get("body"), (fname, data))
    return {"ok": True}


def api_payment_create(h, q, iid):
    b = h.body()
    amt = to_int(b.get("amount"))
    if amt <= 0:
        raise ApiError("Payment amount must be more than zero.")
    with DB() as c:
        inv = c.execute("SELECT * FROM invoices WHERE id=?", (int(iid),)).fetchone()
        if not inv:
            raise ApiError("Invoice not found.", 404)
        if inv["status"] == "void":
            raise ApiError("This invoice is void.")
        c.execute("INSERT INTO payments(invoice_id,date,amount,method,note,receipt_no) VALUES(?,?,?,?,?,?)",
                  (int(iid), valid_date(b.get("date")) or today(), amt, str(b.get("method") or ""), str(b.get("note") or ""),
                   take_number(c, "receipt")))
        if inv["status"] == "draft":
            c.execute("UPDATE invoices SET status='sent' WHERE id=?", (int(iid),))
        recalc_paid(c, int(iid))
        return load_invoice(c, int(iid))


def api_payment_delete(h, q, pid):
    with DB() as c:
        r = c.execute("SELECT invoice_id FROM payments WHERE id=?", (int(pid),)).fetchone()
        if not r:
            raise ApiError("Payment not found.", 404)
        c.execute("DELETE FROM payments WHERE id=?", (int(pid),))
        recalc_paid(c, r["invoice_id"])
        return load_invoice(c, r["invoice_id"])


def api_settings_get(h, q):
    s = get_settings()
    out = {k: s.get(k, "") for k in PUBLIC_SETTING_KEYS}
    out["has_password"] = bool(s.get("password_hash"))
    out["has_smtp_pass"] = bool(s.get("smtp_pass"))
    out["db_path"] = DB_PATH
    out["version"] = APP_VERSION
    out["can_self_update"] = FROZEN and os.name == "nt"
    out["can_shortcut"] = can_make_shortcut()
    out["releases_page"] = RELEASES_PAGE
    out["native"] = bool(STATE.get("window"))
    out["tray"] = bool(STATE.get("tray"))
    return out


def api_settings_put(h, q):
    b = h.body()
    vals = {k: b[k] for k in PUBLIC_SETTING_KEYS if k in b}
    if b.get("smtp_pass"):  # blank = keep the saved password; "clear_smtp_pass" removes it
        vals["smtp_pass"] = b["smtp_pass"]
    if b.get("clear_smtp_pass"):
        vals["smtp_pass"] = ""
    old = get_settings()
    if vals.get("remind_on") == "1" and old.get("remind_on") != "1":  # from now on: nothing is sent for days that have passed
        vals.update(remind_since=today(), auto_home=home_id())
    put_settings(vals)
    return api_settings_get(h, q)


def api_password(h, q):
    b = h.body()
    if password_set() and not check_password(b.get("current") or ""):
        raise ApiError("Current password is incorrect.")
    new = b.get("new") or ""
    if new and len(new) < 4:
        raise ApiError("Use at least 4 characters.")
    set_password(new)
    sessions().clear()
    headers = {}
    if new:
        tok = secrets.token_urlsafe(32)
        sessions().add(tok)
        headers["Set-Cookie"] = session_cookie(tok)
    h.send_json({"ok": True, "has_password": bool(new)}, headers=headers)


# Feedback: where "Feedback" in the app sends people. GitHub works for everyone; fill this in to also offer e-mail.
FEEDBACK_EMAIL = "support@eazy.my"


def api_feedback(h, q):
    import platform
    return {"github": f"https://github.com/{UPDATE_REPO}/issues/new", "email": FEEDBACK_EMAIL,
            "version": APP_VERSION, "os": f"{platform.system()} {platform.release()}".strip()}


def api_next_number(h, q):
    if q.get("kind", [""])[0] == "quote":
        with DB() as c:
            return {"number": peek_number(c, "quote")}
    return {"number": next_number()}


def api_backup(h, q):
    tmp = tempfile.mktemp(suffix=".db")
    try:
        src = sqlite3.connect(DB_PATH)
        dst = sqlite3.connect(tmp)
        src.backup(dst)
        dst.close()
        src.close()
        with open(tmp, "rb") as f:
            data = f.read()
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    name = f"eazy-invoice-backup-{datetime.datetime.now():%Y%m%d-%H%M}.db"
    h.send_bytes(data, "application/octet-stream", headers={"Content-Disposition": f'attachment; filename="{name}"'})


def api_restore(h, q):
    """Replace all data with an uploaded backup file. The current data is saved in backups/ first."""
    n = int(h.headers.get("Content-Length") or 0)
    if n <= 0:
        raise ApiError("Choose a backup file.")
    if n > 500 * 1024 * 1024:
        raise ApiError("That file is too large.", 413)
    data = h.rfile.read(n)
    fd, tmp = tempfile.mkstemp(suffix=".db", dir=DATA_DIR)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        ok, _ = db_is_ours(tmp)
        if not ok:
            raise ApiError("This is not an Eazy Invoice data file. Choose a backup (.db) made by Eazy Invoice (or Tommy Invoice).")
        safety = None
        if os.path.isfile(DB_PATH) and db_is_ours(DB_PATH)[1]:
            os.makedirs(BACKUP_DIR, exist_ok=True)
            safety = os.path.join(BACKUP_DIR, f"before-restore-{datetime.datetime.now():%Y%m%d-%H%M%S}.db")
            copy_db(DB_PATH, safety)
        copy_db(tmp, DB_PATH)
        init_db()  # bring older backups up to the current table layout
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    s = get_settings()
    return {"ok": True, "company_name": s.get("company_name"), "safety_copy": safety}


def api_open_data_folder(h, q):
    if os.name == "nt":
        os.startfile(DATA_DIR)  # noqa
    else:
        webbrowser.open("file://" + DATA_DIR)
    return {"ok": True}


def find_browser():
    cands = [
        os.environ.get("EAZY_BROWSER") or os.environ.get("TOMMY_BROWSER"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    ]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    for n in ("msedge", "microsoft-edge", "google-chrome", "chrome", "chromium", "chromium-browser"):
        p = shutil.which(n)
        if p:
            return p
    return None


def send_file(h, data, fname, ctype="application/pdf", inline=False):
    ascii_name = re.sub(r"[^A-Za-z0-9._ -]+", "_", fname)
    h.send_bytes(data, ctype, headers={
        "Content-Disposition": f"{'inline' if inline else 'attachment'}; filename=\"{ascii_name}\"; filename*=UTF-8''{urllib.parse.quote(fname)}"})


def invoice_pdf_bytes(iid):
    """PDF bytes for an invoice (fpdf2, or headless Edge/Chrome when fpdf2 is missing)."""
    with DB() as c:
        inv = load_invoice(c, int(iid))
    try:
        return inv, render_invoice_pdf(inv, get_settings())
    except ImportError:
        return inv, browser_pdf(int(iid))  # running the .py without fpdf2 installed


def api_invoice_pdf(h, q, iid):
    inv, data = invoice_pdf_bytes(iid)
    send_file(h, data, pdf_name(inv["number"]), inline=q.get("inline", [""])[0] == "1")


def need_fpdf(fn, *a):
    try:
        return fn(*a)
    except ImportError:
        raise ApiError("Receipts and delivery orders need the fpdf2 package: run  pip install fpdf2 pillow", 500)


def load_payment(c, pid):
    p = c.execute("SELECT * FROM payments WHERE id=?", (int(pid),)).fetchone()
    if not p:
        raise ApiError("Payment not found.", 404)
    return dict(p), load_invoice(c, p["invoice_id"])


def api_receipt_pdf(h, q, pid):
    with DB() as c:
        pay, inv = load_payment(c, pid)
    s = get_settings()
    spec = receipt_spec(inv, pay, s)
    send_file(h, need_fpdf(render_doc_pdf, spec, s), spec["file_title"] + ".pdf", inline=q.get("inline", [""])[0] == "1")


def ensure_do_number(iid):
    with DB() as c:
        r = c.execute("SELECT do_number FROM invoices WHERE id=?", (int(iid),)).fetchone()
        if not r:
            raise ApiError("Invoice not found.", 404)
        if not r["do_number"]:
            c.execute("UPDATE invoices SET do_number=? WHERE id=?", (take_number(c, "do"), int(iid)))
        return load_invoice(c, int(iid))


def api_do_pdf(h, q, iid):
    inv = ensure_do_number(iid)
    s = get_settings()
    spec = do_spec(inv, s)
    send_file(h, need_fpdf(render_doc_pdf, spec, s), spec["file_title"] + ".pdf", inline=q.get("inline", [""])[0] == "1")


def browser_pdf(iid):
    browser = find_browser()
    if not browser:
        raise ApiError("PDF export needs Microsoft Edge or Google Chrome. Use Print → Save as PDF instead.", 500)
    tok = secrets.token_urlsafe(24)
    PRINT_TOKENS[tok] = time.time()
    work = tempfile.mkdtemp(prefix="eazy_pdf_")
    out = os.path.join(work, "invoice.pdf")
    url = f"http://127.0.0.1:{STATE['port']}/doc/invoice/{iid}?pt={tok}"
    cmd = [browser, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
           "--disable-extensions", f"--user-data-dir={os.path.join(work, 'profile')}",
           "--no-pdf-header-footer", "--print-to-pdf-no-header", f"--print-to-pdf={out}", url]
    flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60, creationflags=flags)
        if not os.path.isfile(out) or os.path.getsize(out) == 0:
            raise ApiError("The browser could not create the PDF. Use Print → Save as PDF instead.", 500)
        with open(out, "rb") as f:
            data = f.read()
    except subprocess.TimeoutExpired:
        raise ApiError("PDF export timed out. Use Print → Save as PDF instead.", 500)
    finally:
        PRINT_TOKENS.pop(tok, None)
        shutil.rmtree(work, ignore_errors=True)
    return data


def pdf_name(number):
    """File name = the invoice number, only removing characters Windows does not allow."""
    return (re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "-", number or "").strip(" .") or "invoice") + ".pdf"


def api_reports(h, q):
    f = valid_date(q.get("from", [""])[0])
    t = valid_date(q.get("to", [""])[0])
    if not f or not t:
        raise ApiError("Choose a date range.")
    if f > t:
        f, t = t, f
    d0, d1 = datetime.date.fromisoformat(f), datetime.date.fromisoformat(t)
    days = (d1 - d0).days + 1
    gran = "day" if days <= 62 else "month"
    pf, pt = (d0 - datetime.timedelta(days=days)).isoformat(), (d0 - datetime.timedelta(days=1)).isoformat()
    with DB() as c:
        rows = [inv_dict(r) for r in c.execute(
            "SELECT * FROM invoices WHERE status NOT IN ('draft','void') AND issue_date BETWEEN ? AND ? ORDER BY issue_date, id", (f, t))]
        pays = [dict(r) for r in c.execute(
            "SELECT p.date, p.amount, p.method, i.customer_snapshot FROM payments p JOIN invoices i ON i.id = p.invoice_id "
            "WHERE p.date BETWEEN ? AND ?", (f, t))]
        items = []
        if rows:
            ids = [r["id"] for r in rows]
            items = [dict(r) for r in c.execute(
                f"SELECT MIN(description) AS description, SUM(qty) AS qty, SUM(amount) AS amount, COUNT(DISTINCT invoice_id) AS invoices "
                f"FROM invoice_items WHERE invoice_id IN ({','.join('?' * len(ids))}) "
                f"GROUP BY invoice_items.description COLLATE NOCASE ORDER BY amount DESC LIMIT 8", ids)]
        prev_inv = c.execute("SELECT COALESCE(SUM(total),0) FROM invoices WHERE status NOT IN ('draft','void') "
                             "AND issue_date BETWEEN ? AND ?", (pf, pt)).fetchone()[0]
        prev_rec = c.execute("SELECT COALESCE(SUM(amount),0) FROM payments WHERE date BETWEEN ? AND ?", (pf, pt)).fetchone()[0]

    # time buckets
    keys = []
    if gran == "day":
        for i in range(days):
            d = d0 + datetime.timedelta(days=i)
            keys.append((d.isoformat(), str(d.day), f"{d.day} {d.strftime('%b %Y')}"))
    else:
        y, m = d0.year, d0.month
        multi_year = d0.year != d1.year
        while (y, m) <= (d1.year, d1.month):
            d = datetime.date(y, m, 1)
            keys.append((f"{y:04d}-{m:02d}", d.strftime("%b") + (d.strftime(" %y") if multi_year else ""), d.strftime("%B %Y")))
            m += 1
            if m == 13:
                y, m = y + 1, 1
    klen = 10 if gran == "day" else 7
    series = {k: {"key": k, "label": lab, "title": title, "invoiced": 0, "received": 0} for k, lab, title in keys}
    for r in rows:
        b = series.get((r["issue_date"] or "")[:klen])
        if b:
            b["invoiced"] += r["total"]
    for p in pays:
        b = series.get((p["date"] or "")[:klen])
        if b:
            b["received"] += p["amount"]

    status = {}
    for r in rows:
        s = status.setdefault(r["display_status"], {"status": r["display_status"], "amount": 0, "count": 0})
        s["amount"] += r["total"]
        s["count"] += 1
    customers = {}
    for r in rows:
        cu = customers.setdefault(r["customer_name"], {"name": r["customer_name"], "invoiced": 0, "balance": 0, "count": 0})
        cu["invoiced"] += r["total"]
        cu["balance"] += r["balance"]
        cu["count"] += 1
    methods = {}
    for p in pays:
        k = p["method"] or "Other"
        mm = methods.setdefault(k, {"method": k, "amount": 0, "count": 0})
        mm["amount"] += p["amount"]
        mm["count"] += 1

    invoiced = sum(r["total"] for r in rows)
    received = sum(p["amount"] for p in pays)
    return {
        "range": {"from": f, "to": t, "days": days, "granularity": gran, "prev_from": pf, "prev_to": pt},
        "totals": {
            "invoiced": invoiced, "received": received,
            "outstanding": sum(r["balance"] for r in rows),
            "tax": sum(r["tax_total"] for r in rows), "discount": sum(r["discount_total"] for r in rows),
            "count": len(rows), "avg": int(round(invoiced / len(rows))) if rows else 0,
            "customers": len(customers), "prev_invoiced": prev_inv, "prev_received": prev_rec,
        },
        "series": list(series.values()),
        "status": sorted(status.values(), key=lambda s: -s["amount"]),
        "customers": sorted(customers.values(), key=lambda c: -c["invoiced"])[:8],
        "items": items,
        "methods": sorted(methods.values(), key=lambda m: -m["amount"]),
        "invoices": rows,
    }


# --------------------------------------------------------------------------- sending (e-mail)

# Messages to customers (e-mail), in the document language. {how} = the payment details block.
SHARE_TEXT = {
    "en": {
        "hi": "Hi {name},", "hi0": "Hi,", "link": "\n\nView and download it online:\n{url}", "how": "\n\nPayment details:\n{info}", "bye": "\n\nThank you,\n{company}",
        "invoice": ("Invoice {no} from {company}", "{hi}\n\nPlease find attached invoice {no} for {total}, due {due}.{link}{how}{bye}"),
        "due_soon": ("Reminder: invoice {no} is due {due}", "{hi}\n\nA friendly reminder that invoice {no} for {bal} is due on {due}. "
                     "If you have already paid, thank you, and please send us the payment slip.{link}{how}{bye}"),
        "quote_follow": ("Quotation {no} - following up", "{hi}\n\nJust following up on quotation {no} for {total}. It is valid until {valid}.\n\n"
                         "Let us know if you would like to go ahead, or if you have any questions.{bye}"),
        "statement": ("Statement of account from {company}", "{hi}\n\nAttached is your statement of account as of {date}. "
                      "Total outstanding: {bal} ({n} invoice(s)).{how}{bye}"),
        "overdue": ("Reminder: invoice {no} is overdue", "{hi}\n\nA friendly reminder that invoice {no} for {bal} was due on {due}. "
                    "If you have already paid, please ignore this message and send us the payment slip.{link}{how}{bye}"),
        "partial": ("Invoice {no} - balance {bal}", "{hi}\n\nThank you for your payment so far. The balance for invoice {no} is {bal}, due {due}.{link}{how}{bye}"),
        "receipt": ("Receipt {rno} from {company}", "{hi}\n\nThank you! We have received your payment of {amt} for invoice {no} on {date}.\n\n"
                    "Receipt {rno} is attached for your records.{bye}"),
        "quote": ("Quotation {no} from {company}", "{hi}\n\nPlease find attached quotation {no} for {total}, valid until {valid}.\n\n"
                  "Just reply to this message if you would like to go ahead.{bye}"),
    },
    "ms": {
        "hi": "Hai {name},", "hi0": "Hai,", "link": "\n\nLihat dan muat turun dalam talian:\n{url}", "how": "\n\nButiran pembayaran:\n{info}", "bye": "\n\nTerima kasih,\n{company}",
        "invoice": ("Invois {no} daripada {company}", "{hi}\n\nBersama ini dilampirkan invois {no} berjumlah {total}, perlu dibayar sebelum {due}.{link}{how}{bye}"),
        "due_soon": ("Peringatan: invois {no} perlu dibayar pada {due}", "{hi}\n\nIni peringatan mesra bahawa invois {no} berjumlah {bal} perlu dibayar pada {due}. "
                     "Jika anda sudah membuat bayaran, terima kasih, dan sila kongsikan slip bayaran dengan kami.{link}{how}{bye}"),
        "quote_follow": ("Sebut harga {no} - susulan", "{hi}\n\nSaya ingin bertanya tentang sebut harga {no} berjumlah {total}. Ia sah sehingga {valid}.\n\n"
                         "Beritahu kami jika anda ingin teruskan, atau jika ada sebarang soalan.{bye}"),
        "statement": ("Penyata akaun daripada {company}", "{hi}\n\nBersama ini dilampirkan penyata akaun anda setakat {date}. "
                      "Jumlah tertunggak: {bal} ({n} invois).{how}{bye}"),
        "overdue": ("Peringatan: invois {no} telah lewat", "{hi}\n\nIni peringatan mesra bahawa invois {no} berjumlah {bal} telah tamat tempoh pada {due}. "
                    "Jika anda sudah membuat bayaran, sila abaikan mesej ini dan kongsikan slip bayaran dengan kami.{link}{how}{bye}"),
        "partial": ("Invois {no} - baki {bal}", "{hi}\n\nTerima kasih atas bayaran anda setakat ini. Baki untuk invois {no} ialah {bal}, perlu dibayar sebelum {due}.{link}{how}{bye}"),
        "receipt": ("Resit {rno} daripada {company}", "{hi}\n\nTerima kasih! Kami telah menerima bayaran anda sebanyak {amt} untuk invois {no} pada {date}.\n\n"
                    "Resit {rno} dilampirkan untuk rekod anda.{bye}"),
        "quote": ("Sebut harga {no} daripada {company}", "{hi}\n\nBersama ini dilampirkan sebut harga {no} berjumlah {total}, sah sehingga {valid}.\n\n"
                  "Balas sahaja mesej ini jika anda ingin teruskan.{bye}"),
    },
    "zh": {
        "hi": "{name} 您好，", "hi0": "您好，", "link": "\n\n在线查看和下载：\n{url}", "how": "\n\n付款方式：\n{info}", "bye": "\n\n谢谢！\n{company}",
        "invoice": ("{company} 发票 {no}", "{hi}\n\n附上发票 {no}，金额 {total}，请于 {due} 前付款。{link}{how}{bye}"),
        "due_soon": ("提醒：发票 {no} 将于 {due} 到期", "{hi}\n\n温馨提醒：发票 {no}（{bal}）将于 {due} 到期。如您已付款，谢谢，请将付款凭证发给我们。{link}{how}{bye}"),
        "quote_follow": ("报价单 {no} 跟进", "{hi}\n\n想跟进一下报价单 {no}（{total}），有效期至 {valid}。\n\n如果没问题可以开始，或有任何疑问，随时告诉我们。{bye}"),
        "statement": ("{company} 对账单", "{hi}\n\n附上截至 {date} 的对账单，未付总额 {bal}（共 {n} 张发票）。{how}{bye}"),
        "overdue": ("提醒：发票 {no} 已逾期", "{hi}\n\n温馨提醒：发票 {no}（{bal}）已于 {due} 到期。如您已付款，请忽略此信息，并将付款凭证发给我们。{link}{how}{bye}"),
        "partial": ("发票 {no} 余额 {bal}", "{hi}\n\n感谢您的付款。发票 {no} 尚余 {bal}，请于 {due} 前付清。{link}{how}{bye}"),
        "receipt": ("{company} 收据 {rno}", "{hi}\n\n谢谢！我们已于 {date} 收到您为发票 {no} 支付的 {amt}。\n\n附上收据 {rno}，请妥善保存。{bye}"),
        "quote": ("{company} 报价单 {no}", "{hi}\n\n附上报价单 {no}，金额 {total}，有效期至 {valid}。\n\n如果没问题，直接回复这条信息就可以了。{bye}"),
    },
}


def share_texts(inv, s, pay=None, remind=False):
    sym = s.get("currency_symbol") or s.get("currency") or ""
    L = SHARE_TEXT[doc_lang(s)]
    company = s.get("company_name") or ""
    name = (inv["customer"].get("name") or "").strip()
    v = {"company": company, "no": inv["number"], "total": money(inv["total"], sym), "bal": money(inv["balance"], sym),
         "due": doc_date(s, inv["due_date"])}
    v["hi"] = L["hi"].format(name=name) if name else L["hi0"]
    v["bye"] = L["bye"].format(company=company)
    v["link"] = ""  # only the web version has a page for the customer
    if pay:
        kind = "receipt"
        v.update(rno=pay["receipt_no"], amt=money(pay["amount"], sym), date=doc_date(s, pay["date"]), how="")
        key = "receipt"
    else:
        st = inv["display_status"]
        info = (invoice_payment_info(inv, s) or "").strip()
        v["how"] = L["how"].format(info=info) if info else ""
        key = {"overdue": "overdue", "partial": "partial"}.get(st, "invoice")
        if remind and key == "invoice" and st == "sent":
            key = "due_soon"
        kind = "invoice" if key == "invoice" else "reminder"
    subject, body = L[key]
    return kind, subject.format(**v), body.format(**v)


def share_payload(inv, s, pay=None, remind=False):
    kind, subject, body = share_texts(inv, s, pay, remind)
    return {
        "kind": kind, "subject": subject, "message": body, "email": inv["contact"]["email"],
        "smtp_ready": smtp_ready(s),
        "pdf_name": (receipt_spec(inv, pay, s)["file_title"] + ".pdf") if pay else pdf_name(inv["number"]),
    }


def api_invoice_share(h, q, iid):
    with DB() as c:
        inv = load_invoice(c, int(iid))
    return share_payload(inv, get_settings(), remind=q.get("remind", [""])[0] == "1")


def api_receipt_share(h, q, pid):
    with DB() as c:
        pay, inv = load_payment(c, pid)
    return share_payload(inv, get_settings(), pay)


def mark_sent(iid):
    with DB() as c:
        c.execute("UPDATE invoices SET status=CASE WHEN status='draft' THEN 'sent' ELSE status END, "
                  "sent_at=COALESCE(sent_at, CURRENT_TIMESTAMP), updated_at=CURRENT_TIMESTAMP WHERE id=?", (int(iid),))


def api_invoice_mark_shared(h, q, iid):
    mark_sent(iid)
    with DB() as c:
        return load_invoice(c, int(iid))


# Settings -> Connect e-mail: the servers to try for each provider (also used by the web version).
# {domain} is the part after the @. Zoho keeps every account in one region and has other servers for addresses on an own domain.
MAIL_SERVERS = {
    "zoho": {"hosts": [f"{h}.zoho.{r}" for r in ("com", "eu", "in", "com.au", "jp", "sa") for h in ("smtppro", "smtp")], "ports": [465, 587]},
    "gmail": {"hosts": ["smtp.gmail.com"], "ports": [465, 587]},
    "microsoft": {"hosts": ["smtp.office365.com"], "ports": [587]},
    "yahoo": {"hosts": ["smtp.mail.yahoo.com"], "ports": [465, 587]},
    "icloud": {"hosts": ["smtp.mail.me.com"], "ports": [587]},
    "hostinger": {"hosts": ["smtp.hostinger.com"], "ports": [465, 587]},
    "titan": {"hosts": ["smtp.titan.email"], "ports": [465, 587]},
    "own": {"hosts": ["mail.{domain}", "smtp.{domain}", "{domain}"], "ports": [465, 587]},
}


def smtp_ready(s):
    return bool(s.get("smtp_host") and s.get("smtp_user") and s.get("smtp_pass"))


EMAIL_RX = re.compile(r"^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$")


def smtp_connect(host, port, timeout):
    ctx = ssl.create_default_context()
    if port == 465:
        return smtplib.SMTP_SSL(host, port, timeout=timeout, context=ctx)
    srv = smtplib.SMTP(host, port, timeout=timeout)
    try:
        srv.starttls(context=ctx)
    except Exception:
        srv.close()
        raise
    return srv


@contextlib.contextmanager
def smtp_open(host, port, timeout):
    srv = smtp_connect(host, port, timeout)
    try:
        yield srv
    finally:
        with contextlib.suppress(OSError, smtplib.SMTPException):  # an odd goodbye does not undo a sent e-mail
            srv.quit()
        srv.close()


def find_mail_server(provider, email, password):
    """Log in at the provider's servers one after the other. Returns (host, port) of the first that accepts the password."""
    p = MAIL_SERVERS[provider]
    ports, refused, cert, reached = list(p["ports"]), "", "", False
    stop = time.time() + 40  # the browser is waiting
    for host in p["hosts"]:
        host = host.replace("{domain}", email.split("@")[1].lower())
        for port in list(ports):
            if time.time() > stop:
                break
            try:
                with smtp_open(host, port, 8) as srv:
                    reached = True
                    ports = [port]  # this port is not blocked: no need to try the other one again
                    srv.login(email, password)
                    return host, port
            except smtplib.SMTPAuthenticationError as e:
                refused = refused or str(e)
                break
            except ssl.SSLCertVerificationError:
                cert = cert or host
            except (OSError, smtplib.SMTPException):
                pass
        if refused and provider != "zoho":
            break  # one server per account: more wrong logins could get this address blocked
        if not reached and provider != "own":
            break  # nothing gets through to the first server: the others would not answer either
    if "5.7.139" in refused or "SmtpClientAuthentication" in refused:
        raise ApiError("Microsoft has sending by password switched off for this mailbox. Ask your Microsoft 365 admin to turn on Authenticated SMTP for it.")
    if refused and provider in MAIL_HELP_PAGES:
        raise ApiError("The password was not accepted. Use an app password made for Eazy Invoice, not the password you sign in with.")
    if refused:
        raise ApiError("The password was not accepted. Check the e-mail address and the password.")
    if cert:
        raise ApiError(f"The security certificate of {cert} does not match its name. Ask your hosting company for the right mail server name and fill it in under Manual settings.")
    if provider == "own":
        raise ApiError("No mail server found for this address. Ask your hosting company for the mail server name and fill it in under Manual settings.")
    raise ApiError("The mail server could not be reached. Sending ports 465 and 587 may be blocked here: ask your hosting or internet company to open them.")


def api_email_connect(h, q):
    """One step: find the server, send a test e-mail to the address itself, then save. Nothing is saved unless it works."""
    b = h.body()
    s = get_settings()
    provider, email = str(b.get("provider") or ""), str(b.get("email") or "").strip()
    if provider not in MAIL_SERVERS:
        raise ApiError("Choose your e-mail provider.")
    if not EMAIL_RX.match(email):
        raise ApiError("Enter a valid e-mail address.")
    if provider == "microsoft" and re.search(r"@(outlook|hotmail|live|msn)\.", email, re.I):
        raise ApiError("Microsoft no longer lets apps send from personal Outlook and Hotmail addresses with a password. Use another address, such as Gmail or Zoho.")
    password = str(b.get("password") or "")
    if provider in MAIL_HELP_PAGES:
        password = re.sub(r"\s+", "", password)  # app passwords are shown in groups with spaces
    if not password and email.lower() == str(s.get("smtp_user", "")).lower():
        password = s.get("smtp_pass") or ""
    if not password:
        raise ApiError("Enter the password.")
    host, port = find_mail_server(provider, email, password)
    new = {"smtp_host": host, "smtp_port": str(port), "smtp_user": email, "smtp_pass": password, "smtp_from_name": str(b.get("from_name") or "").strip()}
    send_email({**s, **new}, email, f"{APP_NAME} test e-mail", "It works! Eazy Invoice can now send invoices and receipts by e-mail.")
    put_settings(new)
    return api_settings_get(h, q)


def send_email(s, to, subject, body, attachment=None):
    """Send with the SMTP account from Settings. attachment = (file name, bytes)."""
    if not smtp_ready(s):
        raise ApiError("Set up e-mail sending in Settings first.")
    rcpts = [x.strip() for x in re.split(r"[,;]", to or "") if x.strip()]
    if not rcpts or not all(EMAIL_RX.match(x) for x in rcpts):
        raise ApiError("Enter a valid e-mail address.")
    msg = EmailMessage()
    from_name = s.get("smtp_from_name") or s.get("company_name") or APP_NAME
    msg["From"] = f'"{from_name}" <{s["smtp_user"]}>' if "@" in s["smtp_user"] else s["smtp_user"]
    msg["To"] = ", ".join(rcpts)
    msg["Subject"] = subject or APP_NAME
    if s.get("company_email") and s["company_email"] != s["smtp_user"]:
        msg["Reply-To"] = s["company_email"]
    msg.set_content(body or "")
    if attachment:
        msg.add_attachment(attachment[1], maintype="application", subtype="pdf", filename=attachment[0])
    port = to_int(s.get("smtp_port"), 587)
    try:
        with smtp_open(s["smtp_host"], port, 25) as srv:
            srv.login(s["smtp_user"], s["smtp_pass"])
            srv.send_message(msg)
    except smtplib.SMTPAuthenticationError:
        raise ApiError("E-mail login failed. Check the e-mail address and password in Settings "
                       "(Gmail and Outlook need an App Password, not your normal password).")
    except (OSError, smtplib.SMTPException) as e:
        raise ApiError(f"Could not send the e-mail: {e}")


def api_invoice_email(h, q, iid):
    b = h.body()
    inv, data = invoice_pdf_bytes(iid)
    send_email(get_settings(), b.get("to"), b.get("subject"), b.get("body"), (pdf_name(inv["number"]), data))
    mark_sent(iid)
    return {"ok": True}


def api_receipt_email(h, q, pid):
    b = h.body()
    with DB() as c:
        pay, inv = load_payment(c, pid)
    s = get_settings()
    spec = receipt_spec(inv, pay, s)
    send_email(s, b.get("to"), b.get("subject"), b.get("body"), (spec["file_title"] + ".pdf", need_fpdf(render_doc_pdf, spec, s)))
    return {"ok": True}


def api_email_test(h, q):
    b = h.body()
    s = get_settings()
    send_email(s, b.get("to") or s.get("smtp_user"), f"{APP_NAME} test e-mail",
               "It works! Eazy Invoice can now send invoices and receipts by e-mail.")
    return {"ok": True}


MAIL_HELP_PAGES = {
    "zoho": "https://accounts.zoho.com/home#security/app_password",
    "gmail": "https://myaccount.google.com/apppasswords",
    "yahoo": "https://login.yahoo.com/account/security",
    "icloud": "https://account.apple.com/account/manage",
}


def api_open_url(h, q):
    """Open a mailto link (or the releases / feedback / app password page) with the system's default handler."""
    url = str(h.body().get("url") or "")
    if not (url.startswith("mailto:") or url == RELEASES_PAGE or url in MAIL_HELP_PAGES.values()
            or url.startswith(f"https://github.com/{UPDATE_REPO}/issues/new")):
        raise ApiError("This link cannot be opened.")
    if os.name == "nt":
        os.startfile(url)  # noqa
    else:
        webbrowser.open(url)
    return {"ok": True}


# --------------------------------------------------------------------------- LHDN e-Invoice preparation

def einvoice_issues(inv, s):
    """Details LHDN MyInvois needs that are still missing. This only checks; nothing is submitted."""
    out = []
    need = [("company_tax_id", "your TIN (Settings → Business profile)"), ("company_reg", "your registration no. (BRN)"),
            ("company_msic", "your MSIC code"), ("company_activity", "your business activity description"),
            ("company_address", "your business address"), ("company_phone", "your phone number")]
    out += [f"Add {label}" for key, label in need if not (s.get(key) or "").strip()]
    cu = inv["customer"]
    nm = cu.get("name") or "the customer"
    if not cu.get("tax_id"):
        out.append(f"Add the TIN of {nm}")
    if not cu.get("id_no"):
        out.append(f"Add the BRN / NRIC / passport no. of {nm}")
    if not cu.get("address"):
        out.append(f"Add the address of {nm}")
    if not (cu.get("phone") or inv["contact"]["phone"]):
        out.append(f"Add the phone number of {nm}")
    return out


# --------------------------------------------------------------------------- export (CSV opens in Excel)

def api_export(h, q, kind):
    s = get_settings()
    with DB() as c:
        if kind == "invoices":
            head = ["Invoice no.", "Status", "Issue date", "Due date", "Customer", "Company", "Customer TIN", "Customer ID no.",
                    "Subtotal", "Discount", "Tax", "Total", "Paid", "Balance", "Currency", "Delivery order"]
            rows = []
            for r in c.execute("SELECT * FROM invoices ORDER BY issue_date, id"):
                d = inv_dict(r)
                cu = d["customer"]
                rows.append([d["number"], d["display_status"], d["issue_date"], d["due_date"], cu.get("name"), cu.get("company"),
                             cu.get("tax_id"), cu.get("id_no"), d["subtotal"] / 100, d["discount_total"] / 100, d["tax_total"] / 100,
                             d["total"] / 100, d["paid_total"] / 100, d["balance"] / 100, s.get("currency"), d["do_number"]])
        elif kind == "items":
            head = ["Invoice no.", "Issue date", "Customer", "Line", "Description", "Details", "Qty", "Unit price", "Amount", "Classification"]
            rows = []
            for r in c.execute("SELECT i.number, i.issue_date, i.customer_snapshot, i.status, it.* FROM invoice_items it "
                               "JOIN invoices i ON i.id = it.invoice_id ORDER BY i.issue_date, i.id, it.position"):
                cu = json.loads(r["customer_snapshot"] or "{}")
                rows.append([r["number"], r["issue_date"], cu.get("name"), r["position"] + 1, r["description"], r["details"],
                             r["qty"], r["unit_price"] / 100, r["amount"] / 100, r["class_code"] or s.get("default_class_code")])
        elif kind == "payments":
            head = ["Receipt no.", "Date", "Invoice no.", "Customer", "Method", "Reference", "Amount"]
            rows = [[r["receipt_no"], r["date"], r["number"], json.loads(r["customer_snapshot"] or "{}").get("name"),
                     r["method"], r["note"], r["amount"] / 100]
                    for r in c.execute("SELECT p.*, i.number, i.customer_snapshot FROM payments p JOIN invoices i ON i.id = p.invoice_id "
                                       "ORDER BY p.date, p.id")]
        elif kind == "customers":
            head = ["Name", "Company", "Email", "Phone", "Address", "TIN", "ID type", "ID no.", "SST no.", "Notes"]
            rows = [[r["name"], r["company"], r["email"], r["phone"], r["address"], r["tax_id"], r["id_type"], r["id_no"], r["sst_no"], r["notes"]]
                    for r in c.execute("SELECT * FROM customers ORDER BY name COLLATE NOCASE")]
        else:
            raise ApiError("Unknown export.", 404)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(head)
    w.writerows([["" if v is None else v for v in row] for row in rows])
    data = ("﻿" + buf.getvalue()).encode("utf-8")  # BOM so Excel reads Chinese / accents correctly
    send_file(h, data, f"eazy-invoice-{kind}-{datetime.date.today():%Y%m%d}.csv", "text/csv; charset=utf-8")


# --------------------------------------------------------------------------- updates (GitHub Releases)

# --------------------------------------------------------------------------- automatic tasks: recurring invoices and reminders
# The desktop app does them while it is open; the web version when the hosting calls ?cron=..., or when somebody opens the site.

JOB_LOCK = threading.Lock()
EVERY = ("w1", "w2", "m1", "m2", "m3", "m6", "m12")
LATE_DAYS = 2  # a task that was missed (computer off) is still done this many days later; after that it is skipped
MAX_TRIES = 5
RETRY_AFTER = 3600  # seconds


def shift_days(iso, n):
    return (datetime.date.fromisoformat(iso) + datetime.timedelta(days=n)).isoformat()


def occurrence(start, every, n):
    """The n-th date of a schedule, counted from the start so that the 31st stays the last day of the month."""
    k = int(every[1:]) * n
    if every[0] == "w":
        return shift_days(start, 7 * k)
    d = datetime.date.fromisoformat(start)
    y, m = divmod(d.year * 12 + d.month - 1 + k, 12)
    last = (datetime.date(y + (m == 11), (m + 1) % 12 + 1, 1) - datetime.timedelta(days=1)).day
    return datetime.date(y, m + 1, min(d.day, last)).isoformat()


def home_id():
    """This installation and company."""
    path = os.path.join(DATA_DIR, "install-id")
    try:
        with open(path, encoding="utf-8") as f:
            key = f.read().strip()
    except OSError:
        key = ""
    if not key:
        key = secrets.token_hex(16)
        with open(path, "w", encoding="utf-8") as f:
            f.write(key)
    return hashlib.sha256(f"{key}|{STATE['company']}".encode()).hexdigest()[:24]


def recurring_dict(c, r):
    d = dict(r)
    d.update(json.loads(d.pop("data") or "{}"))
    cu = c.execute("SELECT name, email FROM customers WHERE id=?", (d["customer_id"],)).fetchone()
    d["customer_name"], d["email"] = (cu["name"], cu["email"] or "") if cu else ("—", "")
    d["ended"] = bool(d["end_date"] and d["next_date"] > d["end_date"])
    d["invoices"] = c.execute("SELECT COUNT(*) FROM invoices WHERE recurring_id=?", (d["id"],)).fetchone()[0]
    return d


def load_recurring(c, rid):
    r = c.execute("SELECT * FROM recurring WHERE id=?", (int(rid),)).fetchone()
    if not r:
        raise ApiError("Recurring invoice not found.", 404)
    return recurring_dict(c, r)


def api_recurring_list(h, q):
    s = get_settings()
    with DB() as c:
        rows = [recurring_dict(c, r) for r in c.execute("SELECT * FROM recurring ORDER BY active DESC, next_date, id")]
    return {"here": s.get("auto_home") in ("", home_id()), "smtp_ready": smtp_ready(s), "rows": rows}


def api_recurring_get(h, q, rid):
    with DB() as c:
        return load_recurring(c, rid)


def api_recurring_save(h, q, rid=0):
    b = h.body()
    rid = int(rid)
    s = get_settings()
    with DB() as c:
        cust = c.execute("SELECT id FROM customers WHERE id=?", (to_int(b.get("customer_id")),)).fetchone()
        if not cust:
            raise ApiError("Please choose a customer.")
        every = b.get("every")
        if every not in EVERY:
            raise ApiError("Choose how often the invoice repeats.")
        nxt = valid_date(b.get("next_date"))
        if not nxt:
            raise ApiError("Choose the date of the next invoice.")
        end = valid_date(b.get("end_date")) or None
        if nxt < today() and not (rid and load_recurring(c, rid)["next_date"] == nxt):
            raise ApiError("The next invoice date cannot be in the past.")
        if end and end < nxt:
            raise ApiError("The last date must be after the next invoice date.")
        items = parse_items(b)
        data = {"discount_type": "fixed" if b.get("discount_type") == "fixed" else "percent", "discount_value": to_float(b.get("discount_value")),
                "tax_label": str(b.get("tax_label") or "Tax").strip() or "Tax", "tax_rate": to_float(b.get("tax_rate")),
                "notes": str(b.get("notes") or ""), "terms": str(b.get("terms") or ""), "payment_info": str(b.get("payment_info") or ""), "items": items}
        if data["payment_info"].strip() == (s.get("payment_info") or "").strip():
            data["payment_info"] = None  # follow the payment details in Settings
        f = {"customer_id": cust["id"], "data": json.dumps(data), "total": compute_totals(items, data["discount_type"], data["discount_value"], data["tax_rate"])["total"],
             "every": every, "next_date": nxt, "end_date": end, "due_days": min(max(to_int(b.get("due_days"), 14), 0), 365), "auto_send": 1 if b.get("auto_send") else 0}
        if rid:
            old = load_recurring(c, rid)
            if old["next_date"] != nxt or old["every"] != every:
                f.update(start_date=nxt, made=0)
            c.execute(f"UPDATE recurring SET {','.join(k + '=?' for k in f)}, updated_at=CURRENT_TIMESTAMP WHERE id=?", [*f.values(), rid])
        else:
            f["start_date"] = nxt
            rid = c.execute(f"INSERT INTO recurring({','.join(f)}) VALUES({','.join('?' * len(f))})", list(f.values())).lastrowid
    if not s.get("auto_home"):
        put_settings({"auto_home": home_id()})
    with DB() as c:
        return load_recurring(c, rid)


def api_recurring_delete(h, q, rid):
    with DB() as c:
        c.execute("DELETE FROM recurring WHERE id=?", (int(rid),))
        c.execute("UPDATE invoices SET recurring_id=NULL WHERE recurring_id=?", (int(rid),))
    return {"ok": True}


def api_recurring_active(h, q, rid):
    """Pause or go on. Dates that passed during the pause are skipped."""
    on = bool(h.body().get("active"))
    with DB() as c:
        r = load_recurring(c, rid)
        n, nxt = r["made"], r["next_date"]
        while on and not r["active"] and nxt < today():
            n += 1
            nxt = occurrence(r["start_date"], r["every"], n)
        c.execute("UPDATE recurring SET active=?, made=?, next_date=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", (int(on), n, nxt, int(rid)))
        return load_recurring(c, rid)


MONTH_NAMES = {"en": "January February March April May June July August September October November December".split(),
               "ms": "Januari Februari Mac April Mei Jun Julai Ogos September Oktober November Disember".split()}


def fill_period(txt, s, iso):
    """{month} and {year} in the lines of a recurring invoice."""
    y, m = iso[:4], int(iso[5:7])
    lang = doc_lang(s)
    return str(txt or "").replace("{month}", f"{y}年{m}月" if lang == "zh" else f"{MONTH_NAMES[lang][m - 1]} {y}").replace("{year}", y)


def make_recurring(c, s, r):
    """The next invoice of one schedule. Returns its number."""
    d, iso = json.loads(r["data"]), r["next_date"]
    cust = c.execute("SELECT * FROM customers WHERE id=?", (r["customer_id"],)).fetchone()
    num = next_number(c)
    f = {"number": num, "customer_id": cust["id"], "customer_snapshot": json.dumps({k: cust[k] for k in SNAPSHOT_FIELDS}), "issue_date": iso,
         "due_date": shift_days(iso, r["due_days"]), "status": "draft", "payment_info": d["payment_info"], "recurring_id": r["id"],
         **{k: d[k] for k in ("discount_type", "discount_value", "tax_label", "tax_rate")},
         "notes": fill_period(d["notes"], s, iso), "terms": fill_period(d["terms"], s, iso),
         **compute_totals(d["items"], d["discount_type"], d["discount_value"], d["tax_rate"])}
    iid = c.execute(f"INSERT INTO invoices({','.join(f)}) VALUES({','.join('?' * len(f))})", list(f.values())).lastrowid
    for i, it in enumerate(d["items"]):
        c.execute("INSERT INTO invoice_items(invoice_id,position,description,details,qty,unit_price,amount,class_code) VALUES(?,?,?,?,?,?,?,?)",
                  (iid, i, fill_period(it["description"], s, iso), fill_period(it["details"], s, iso), it["qty"], it["unit_price"], it["amount"], it["class_code"]))
    c.execute("UPDATE recurring SET made=made+1, next_date=? WHERE id=?", (occurrence(r["start_date"], r["every"], r["made"] + 1), r["id"]))
    # an old one (computer was off for weeks) stays a draft, so that the customer does not get a pile of late invoices
    if r["auto_send"] and iso >= shift_days(today(), -LATE_DAYS):
        c.execute("INSERT INTO mails(invoice_id,stage) VALUES(?,'invoice')", (iid,))
    rest = num[len(s.get("invoice_prefix") or ""):]
    if rest.isdigit() and int(rest) + 1 > to_int(s.get("next_number"), 1):
        c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('next_number',?)", (str(int(rest) + 1),))
    return num


def reminder_stages(inv, s):
    """[(stage, date)] for one invoice, in order of date."""
    due, every = inv["due_date"], to_int(s.get("remind_every"))
    out = []
    if to_int(s.get("remind_before")) > 0:
        out.append(("before", shift_days(due, -to_int(s["remind_before"]))))
    if s.get("remind_due") == "1":
        out.append(("due", due))
    if every > 0:
        out += [(f"late{k}", shift_days(due, every * k)) for k in range(1, min(max(to_int(s.get("remind_max")), 0), 10) + 1)]
    return [x for x in out if x[1] > (inv["issue_date"] or "") and x[1] >= (s.get("remind_since") or "9999")]


def reminder_rows(c, s):
    """Open invoices that can still get a reminder."""
    if s.get("remind_on") != "1" or not s.get("remind_since"):
        return []
    span = max(to_int(s.get("remind_every")), 0) * min(max(to_int(s.get("remind_max")), 0), 10) + LATE_DAYS
    return [inv_dict(r) for r in c.execute("SELECT * FROM invoices WHERE status='sent' AND paid_total<total AND COALESCE(no_reminders,0)=0 AND due_date>=? "
                                           "ORDER BY due_date, id", (shift_days(today(), -span),)) if valid_date(r["due_date"])]


def due_reminder(inv, s):
    """The stage to send today, or None. When two fall together only the last one counts."""
    t = today()
    now = [x for x, d in reminder_stages(inv, s) if d <= t <= shift_days(d, LATE_DAYS) and not (x == "before" and t >= inv["due_date"])]
    return now[-1] if now else None


def contact_email(c, inv):
    cu = c.execute("SELECT email FROM customers WHERE id=?", (inv["customer_id"],)).fetchone()
    return (cu["email"] if cu else "") or inv["customer"].get("email") or ""


def may_retry(m):
    ago = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=RETRY_AFTER)
    return m["status"] == "failed" and m["tries"] < MAX_TRIES and m["updated_at"] <= f"{ago:%Y-%m-%d %H:%M:%S}"


def next_mail(cid, skip):
    """Take one e-mail that has to go out now. It is marked first, so that it can never be sent twice."""
    with COMPANY_LOCK:
        if STATE["company"] != cid:
            return None
        s = get_settings()
        with DB() as c:
            for m in c.execute("SELECT m.*, i.status AS inv_status FROM mails m JOIN invoices i ON i.id=m.invoice_id WHERE m.stage='invoice' "
                               "AND m.status IN ('queued','failed') ORDER BY m.id").fetchall():
                if m["inv_status"] != "draft":  # sent by hand, or void
                    c.execute("DELETE FROM mails WHERE id=?", (m["id"],))
                elif m["id"] not in skip and (m["status"] == "queued" or may_retry(m)):
                    c.execute("UPDATE mails SET status='sending', tries=tries+1, updated_at=CURRENT_TIMESTAMP WHERE id=?", (m["id"],))
                    return m["id"], m["invoice_id"], "invoice"
            for inv in reminder_rows(c, s):
                stage = due_reminder(inv, s)
                if not stage or not contact_email(c, inv):
                    continue
                m = c.execute("SELECT * FROM mails WHERE invoice_id=? AND stage=?", (inv["id"], stage)).fetchone()
                if not m:
                    mid = c.execute("INSERT INTO mails(invoice_id,stage,status,tries) VALUES(?,?,'sending',1)", (inv["id"], stage)).lastrowid
                elif m["id"] not in skip and may_retry(m):
                    mid = m["id"]
                    c.execute("UPDATE mails SET status='sending', tries=tries+1, updated_at=CURRENT_TIMESTAMP WHERE id=?", (mid,))
                else:
                    continue
                return mid, inv["id"], stage
    return None


def send_mail_job(cid, mid, iid, stage):
    """Returns the error text, or an empty string."""
    with COMPANY_LOCK:
        if STATE["company"] != cid:
            return "stopped"
        s = get_settings()
        to, note = "", ""
        try:
            inv, data = invoice_pdf_bytes(iid)
            to = inv["contact"]["email"]
            _kind, subject, body = share_texts(inv, s, remind=stage != "invoice")
            send_email(s, to, subject, body, (pdf_name(inv["number"]), data))
        except Exception as e:  # noqa - shown on the invoice
            if not isinstance(e, ApiError):
                traceback.print_exc()
            note = str(e) or "Something went wrong."
        with DB() as c:
            c.execute("UPDATE mails SET status=?, email=?, note=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", ("failed" if note else "sent", to, note, mid))
        if not note and stage == "invoice":
            mark_sent(iid)
        return note


def run_jobs(seconds=240):
    """Make the invoices that are due, then send. Safe to call at any time and as often as you like."""
    out = {"made": 0, "sent": 0, "failed": 0}
    if not JOB_LOCK.acquire(blocking=False):
        return out
    try:
        stop, cid = time.time() + seconds, STATE["company"]
        with COMPANY_LOCK:
            s = get_settings()
            if s.get("onboarded") != "1" or s.get("auto_home") != home_id():
                return out
            for _ in range(200):
                with DB() as c:
                    r = c.execute("SELECT * FROM recurring WHERE active=1 AND next_date<=? AND (end_date IS NULL OR next_date<=end_date) "
                                  "ORDER BY next_date, id LIMIT 1", (today(),)).fetchone()
                    if not r:
                        break
                    make_recurring(c, get_settings(), r)
                    out["made"] += 1
            if not smtp_ready(s) or datetime.datetime.now().hour < to_int(s.get("remind_hour"), 9):
                return out
        with COMPANY_LOCK, DB() as c:  # switched off in the middle of sending: say so, but do not risk sending it twice
            ago = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1)
            c.execute("UPDATE mails SET status='failed', tries=?, note='Sending was interrupted. Ask the customer whether it arrived.' WHERE status='sending' AND updated_at<?", (MAX_TRIES, f"{ago:%Y-%m-%d %H:%M:%S}"))
        skip, bad = set(), 0
        while time.time() < stop and bad < 2:  # two failures in a row: the mail server has a problem, try again later
            job = next_mail(cid, skip)
            if not job:
                break
            skip.add(job[0])
            err = send_mail_job(cid, *job)
            bad = bad + 1 if err else 0
            out["failed" if err else "sent"] += 1
        return out
    finally:
        JOB_LOCK.release()


def job_loop():
    time.sleep(20)
    while True:
        try:
            run_jobs()
        except Exception:  # noqa
            traceback.print_exc()
        time.sleep(600)


def api_jobs_run(h, q):
    return run_jobs()


def api_invoice_reminders(h, q, iid):
    with DB() as c:
        c.execute("UPDATE invoices SET no_reminders=? WHERE id=?", (0 if h.body().get("on") else 1, int(iid)))
        return load_invoice(c, int(iid))


def api_automation_here(h, q):
    """This copy of the data takes over. Reminders start again from today."""
    put_settings({"auto_home": home_id(), "remind_since": today()})
    return api_automation(h, q)


def api_automation(h, q):
    """What was sent and what comes next, for Settings."""
    s = get_settings()
    t = today()
    with DB() as c:
        log = [{**dict(m), "customer_name": json.loads(m["customer_snapshot"] or "{}").get("name") or "—"} for m in c.execute(
            "SELECT m.id, m.invoice_id, m.stage, m.status, m.email, m.note, m.updated_at, i.number, i.customer_snapshot FROM mails m "
            "JOIN invoices i ON i.id=m.invoice_id ORDER BY m.updated_at DESC, m.id DESC LIMIT 10")]
        nxt, no_email = [], 0
        for inv in reminder_rows(c, s):
            coming = [x for x in reminder_stages(inv, s) if t < x[1] <= shift_days(t, 14)]
            now = due_reminder(inv, s)
            if now and not c.execute("SELECT 1 FROM mails WHERE invoice_id=? AND stage=?", (inv["id"], now)).fetchone():
                coming.insert(0, (now, t))
            if not coming:
                continue
            if not contact_email(c, inv):
                no_email += 1
                continue
            nxt += [{"date": d, "stage": x, "invoice_id": inv["id"], "number": inv["number"], "customer_name": inv["customer_name"]} for x, d in coming]
    for m in log:
        m.pop("customer_snapshot")
    nxt.sort(key=lambda x: (x["date"], x["invoice_id"]))
    return {"here": s.get("auto_home") in ("", home_id()), "smtp_ready": smtp_ready(s), "log": log, "next": nxt[:8], "next_count": len(nxt), "no_email": no_email}


def version_tuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", str(v or ""))[:4]) or (0,)


def fetch_manifest():
    """latest.json = {"version": "2.0.1", "url": "https://…/Eazy-Invoice.exe", "sha256": "…", "notes": "…",
    "notes_i18n": {"zh": "…", "ms": "…"}}  (notes_i18n is optional; "notes" is English)"""
    if not UPDATE_URL:
        raise ApiError("Updates are turned off in this copy.")
    req = urllib.request.Request(UPDATE_URL, headers={"User-Agent": f"EazyInvoice/{APP_VERSION}", "Cache-Control": "no-cache"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            m = json.loads(r.read(200000).decode("utf-8"))
    except Exception as e:  # noqa - offline, GitHub down, no release yet…
        raise ApiError(f"Could not check for updates ({e.__class__.__name__}). Check your internet connection.")
    if not isinstance(m, dict) or not m.get("version") or not str(m.get("url", "")).startswith("https://") \
            or not re.fullmatch(r"[0-9a-fA-F]{64}", str(m.get("sha256", ""))):
        raise ApiError("The update information on the server is not valid.")
    return m


def check_update(force=False):
    cached = STATE.get("update")
    if cached and not force and time.time() - cached["at"] < 600:
        return cached["info"]
    m = fetch_manifest()
    i18n = m.get("notes_i18n") if isinstance(m.get("notes_i18n"), dict) else {}
    notes = i18n.get(get_settings().get("lang")) or m.get("notes") or ""  # user's language, else English
    info = {"current": APP_VERSION, "latest": m["version"], "notes": str(notes)[:4000],
            "available": version_tuple(m["version"]) > version_tuple(APP_VERSION),
            "can_install": FROZEN and os.name == "nt", "releases_page": RELEASES_PAGE}
    STATE["update"] = {"at": time.time(), "info": info, "manifest": m}
    return info


def api_update_check(h, q):
    if q.get("auto", [""])[0] == "1" and get_settings().get("update_check") == "0":
        return {"current": APP_VERSION, "available": False, "disabled": True}
    try:
        return check_update(force=q.get("force", [""])[0] == "1")
    except ApiError as e:
        if q.get("auto", [""])[0] == "1":
            return {"current": APP_VERSION, "available": False, "error": str(e)}  # silent background check
        raise


def api_update_install(h, q):
    """Download the new .exe, check its SHA-256, swap it in next to the running one and restart."""
    if not (FROZEN and os.name == "nt"):
        raise ApiError("Automatic install only works in the Windows app. Download the new version from GitHub.")
    check_update(force=True)
    m = STATE["update"]["manifest"]
    if version_tuple(m["version"]) <= version_tuple(APP_VERSION):
        raise ApiError("You already have the latest version.")
    exe = os.path.abspath(sys.executable)
    tmp, old = exe + ".download", exe + ".old"
    h_ = hashlib.sha256()
    size = 0
    try:
        req = urllib.request.Request(m["url"], headers={"User-Agent": f"EazyInvoice/{APP_VERSION}"})
        with urllib.request.urlopen(req, timeout=30) as r, open(tmp, "wb") as f:
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                size += len(chunk)
                if size > 400 * 1024 * 1024:
                    raise ApiError("The download is unexpectedly large. Update cancelled.")
                h_.update(chunk)
                f.write(chunk)
    except PermissionError:
        raise ApiError(f"Eazy Invoice cannot write to {os.path.dirname(exe)}. Move the app to a folder you own "
                       "(for example Desktop or Documents), or download the new version from GitHub.")
    except ApiError:
        _rm(tmp)
        raise
    except Exception as e:  # noqa
        _rm(tmp)
        raise ApiError(f"Download failed ({e.__class__.__name__}). Please try again.")
    with open(tmp, "rb") as f:
        is_exe = f.read(2) == b"MZ"
    if h_.hexdigest().lower() != m["sha256"].lower() or not is_exe:
        _rm(tmp)
        raise ApiError("The downloaded file failed the safety check (checksum mismatch). Update cancelled.")
    for cid in load_registry()["order"]:  # safety copy of every company's data first
        db_path, backup_dir = company_paths(cid)
        if os.path.isfile(db_path) and db_is_ours(db_path)[0]:
            os.makedirs(backup_dir, exist_ok=True)
            copy_db(db_path, os.path.join(backup_dir, f"before-update-{APP_VERSION}-{datetime.datetime.now():%Y%m%d-%H%M%S}.db"))
    _rm(old)
    os.replace(exe, old)  # Windows lets a running .exe be renamed (not deleted)
    try:
        os.replace(tmp, exe)
    except OSError:
        os.replace(old, exe)
        raise ApiError("Could not replace the app file. Update cancelled; nothing was changed.")
    h.send_json({"ok": True, "version": m["version"]})

    def restart():
        time.sleep(0.6)
        restart_app(["--port", str(STATE["port"]), "--after-update"])
    threading.Thread(target=restart, daemon=True).start()


def _rm(path):
    try:
        os.remove(path)
    except OSError:
        pass


def cleanup_old_exe():
    """Remove the previous version left behind by an update (it may still be closing for a moment)."""
    if not FROZEN:
        return
    old = os.path.abspath(sys.executable) + ".old"
    for _ in range(20):
        if not os.path.exists(old):
            return
        _rm(old)
        time.sleep(1.5)


def api_guide(h, q):
    put_settings({"guide_dismissed": "1" if h.body().get("dismissed") else "0"})
    return {"ok": True}


def api_shutdown(h, q):
    h.send_json({"ok": True, "native": bool(STATE.get("window"))})
    if STATE.get("window"):
        threading.Thread(target=quit_app, daemon=True).start()  # main() then stops the server
    else:
        threading.Thread(target=lambda: (time.sleep(0.3), STATE["server"].shutdown()), daemon=True).start()


ROUTES = [
    ("GET", r"/api/dashboard", api_dashboard),
    ("GET", r"/api/reports", api_reports),
    ("GET", r"/api/customers", api_customers_list),
    ("POST", r"/api/customers", api_customer_create),
    ("PUT", r"/api/customers/(\d+)", api_customer_update),
    ("DELETE", r"/api/customers/(\d+)", api_customer_delete),
    ("GET", r"/api/products", api_products_list),
    ("POST", r"/api/products", api_product_create),
    ("PUT", r"/api/products/(\d+)", api_product_update),
    ("DELETE", r"/api/products/(\d+)", api_product_delete),
    ("GET", r"/api/invoices", api_invoices_list),
    ("POST", r"/api/invoices", api_invoice_create),
    ("GET", r"/api/invoices/(\d+)", api_invoice_get),
    ("PUT", r"/api/invoices/(\d+)", api_invoice_update),
    ("DELETE", r"/api/invoices/(\d+)", api_invoice_delete),
    ("POST", r"/api/invoices/(\d+)/status", api_invoice_status),
    ("POST", r"/api/invoices/(\d+)/duplicate", api_invoice_duplicate),
    ("POST", r"/api/invoices/(\d+)/payments", api_payment_create),
    ("GET", r"/api/invoices/(\d+)/pdf", api_invoice_pdf),
    ("DELETE", r"/api/payments/(\d+)", api_payment_delete),
    ("GET", r"/api/settings", api_settings_get),
    ("PUT", r"/api/settings", api_settings_put),
    ("POST", r"/api/password", api_password),
    ("GET", r"/api/next-number", api_next_number),
    ("GET", r"/api/backup", api_backup),
    ("POST", r"/api/restore", api_restore),
    ("POST", r"/api/open-data-folder", api_open_data_folder),
    ("POST", r"/api/shutdown", api_shutdown),
    ("GET", r"/api/payments/(\d+)/receipt", api_receipt_pdf),
    ("GET", r"/api/payments/(\d+)/share", api_receipt_share),
    ("POST", r"/api/payments/(\d+)/email", api_receipt_email),
    ("GET", r"/api/invoices/(\d+)/do", api_do_pdf),
    ("GET", r"/api/invoices/(\d+)/share", api_invoice_share),
    ("POST", r"/api/invoices/(\d+)/shared", api_invoice_mark_shared),
    ("POST", r"/api/invoices/(\d+)/email", api_invoice_email),
    ("POST", r"/api/email/test", api_email_test),
    ("POST", r"/api/email/connect", api_email_connect),
    ("GET", r"/api/recurring", api_recurring_list),
    ("POST", r"/api/recurring", api_recurring_save),
    ("GET", r"/api/recurring/(\d+)", api_recurring_get),
    ("PUT", r"/api/recurring/(\d+)", api_recurring_save),
    ("DELETE", r"/api/recurring/(\d+)", api_recurring_delete),
    ("POST", r"/api/recurring/(\d+)/active", api_recurring_active),
    ("POST", r"/api/invoices/(\d+)/reminders", api_invoice_reminders),
    ("GET", r"/api/automation", api_automation),
    ("POST", r"/api/automation/here", api_automation_here),
    ("POST", r"/api/jobs/run", api_jobs_run),
    ("POST", r"/api/open-url", api_open_url),
    ("GET", r"/api/export/(invoices|items|payments|customers)", api_export),
    ("GET", r"/api/update/check", api_update_check),
    ("POST", r"/api/update/install", api_update_install),
    ("POST", r"/api/guide", api_guide),
    ("POST", r"/api/companies", api_company_create),
    ("POST", r"/api/reset", api_reset),
    ("GET", r"/api/found-data", api_found_data),
    ("POST", r"/api/found-data/import", api_found_import),
    ("POST", r"/api/shortcut", api_shortcut),
    ("POST", r"/api/companies/(main|c[0-9a-f]{8})/delete", api_company_delete),
    ("GET", r"/api/quotes", api_quotes_list),
    ("POST", r"/api/quotes", api_quote_create),
    ("GET", r"/api/quotes/(\d+)", api_quote_get),
    ("PUT", r"/api/quotes/(\d+)", api_quote_update),
    ("DELETE", r"/api/quotes/(\d+)", api_quote_delete),
    ("POST", r"/api/quotes/(\d+)/status", api_quote_status),
    ("POST", r"/api/quotes/(\d+)/duplicate", api_quote_duplicate),
    ("POST", r"/api/quotes/(\d+)/convert", api_quote_convert),
    ("GET", r"/api/quotes/(\d+)/pdf", api_quote_pdf),
    ("GET", r"/api/quotes/(\d+)/share", api_quote_share),
    ("POST", r"/api/quotes/(\d+)/shared", api_quote_mark_shared),
    ("POST", r"/api/quotes/(\d+)/email", api_quote_email),
    ("GET", r"/api/feedback", api_feedback),
    ("GET", r"/api/customers/(\d+)/statement", api_statement_pdf),
    ("GET", r"/api/customers/(\d+)/statement/share", api_statement_share),
    ("POST", r"/api/customers/(\d+)/statement/email", api_statement_email),
]


# --------------------------------------------------------------------------- invoice document (HTML used for preview, print & PDF)

DOC_TPL = string.Template(r"""<!doctype html>
<html><head><meta charset="utf-8"><title>$title</title>
<style>
@page{size:A4;margin:12mm 0}
*{box-sizing:border-box}
html,body{margin:0;padding:0;background:#fff}
body{font-family:"Segoe UI Variable Text","Segoe UI",Inter,"Helvetica Neue",Arial,"Microsoft YaHei","PingFang SC",sans-serif;
  color:#1e293b;font-size:12.5px;line-height:1.5;-webkit-print-color-adjust:exact;print-color-adjust:exact}
.page{width:210mm;min-height:297mm;padding:16mm 16mm 12mm;position:relative;display:flex;flex-direction:column;overflow:hidden}
@media print{.page{min-height:273mm;padding:2mm 16mm 0}}
.accent-bar{position:absolute;top:0;left:0;right:0;height:5px;background:$accent}
@media print{.accent-bar{display:none}}
.head{display:flex;justify-content:space-between;align-items:flex-start;gap:28px}
.brand img{max-height:60px;max-width:190px;object-fit:contain;display:block;margin-bottom:10px}
.brand .name{font-size:17px;font-weight:700;color:#0f172a;letter-spacing:-.01em}
.brand .meta{color:#64748b;font-size:11.5px;white-space:pre-line;margin-top:2px}
.title{text-align:right;flex-shrink:0}
.title h1{margin:0;font-size:30px;line-height:1;letter-spacing:.16em;font-weight:800;color:$accent}
.title .no{color:#334155;font-weight:600;margin-top:8px;font-size:13px}
.title .draft{display:inline-block;margin-top:6px;font-size:10px;font-weight:700;letter-spacing:.12em;color:#64748b;border:1px solid #cbd5e1;border-radius:99px;padding:1px 10px}
.panel{display:grid;grid-template-columns:1.25fr 1fr;gap:28px;margin-top:26px;padding:18px 20px;background:$soft;border-radius:12px}
.lbl{font-size:9.5px;text-transform:uppercase;letter-spacing:.13em;color:#64748b;font-weight:700;margin-bottom:5px}
.bill .n{font-weight:700;font-size:14px;color:#0f172a}
.bill .meta{color:#475569;white-space:pre-line}
.dates{display:grid;grid-template-columns:1fr 1fr;gap:12px 18px;align-content:start}
.dates .v{font-weight:600;color:#0f172a}
.dates .due{grid-column:1/-1}
.dates .due .v{font-size:20px;font-weight:800;color:$accent;letter-spacing:-.01em}
table.items{width:100%;border-collapse:collapse;margin-top:24px}
.items th{font-size:9.5px;text-transform:uppercase;letter-spacing:.11em;color:#64748b;text-align:left;padding:0 10px 9px;border-bottom:1.5px solid #0f172a;font-weight:700}
.items td{padding:11px 10px;border-bottom:1px solid #e2e8f0;vertical-align:top}
.items tr{page-break-inside:avoid}
.r{text-align:right;white-space:nowrap}
.items th.r{text-align:right}
.num{color:#94a3b8;width:26px}
.desc{font-weight:600;color:#0f172a}
.det{color:#64748b;font-size:11.5px;white-space:pre-line;margin-top:1px}
.sum{display:flex;justify-content:flex-end;margin-top:14px;page-break-inside:avoid}
.sum table{width:310px;border-collapse:collapse}
.sum td{padding:5px 10px}
.sum td:last-child{text-align:right;font-weight:600;color:#0f172a}
.sum .tot td{border-top:1.5px solid #0f172a;padding-top:10px;font-size:15px;font-weight:800;color:#0f172a}
.sum .bal td{background:$accent;color:#fff !important;font-weight:800;font-size:13.5px;padding:9px 10px}
.sum .bal td:first-child{border-radius:8px 0 0 8px}.sum .bal td:last-child{border-radius:0 8px 8px 0}
.foot{margin-top:30px;display:grid;grid-template-columns:1fr 1fr;gap:28px;page-break-inside:avoid}
.foot .txt{white-space:pre-line;color:#475569;font-size:11.5px}
.end{margin-top:auto;padding-top:26px;text-align:center;color:#94a3b8;font-size:10.5px}
.st-minimal .accent-bar,.st-bold .accent-bar{display:none}
.st-minimal .title h1{color:#0f172a}
.st-minimal .panel{background:none;border-radius:0;padding:16px 0;border-top:1px solid #e2e8f0;border-bottom:1px solid #e2e8f0}
.st-minimal .sum .bal td{background:none;color:$accent !important;border-top:2px solid $accent;border-radius:0 !important}
.st-bold .head{background:$accent;margin:-16mm -16mm 0;padding:12mm 16mm 9mm}
@media print{.st-bold .head{margin:-2mm -16mm 0}}
.st-bold .brand .name,.st-bold .title h1,.st-bold .title .no{color:#fff}
.st-bold .brand .meta{color:rgba(255,255,255,.85)}
.st-bold .brand img{background:#fff;padding:6px 8px;border-radius:8px}
.st-bold .title .draft{color:#fff;border-color:rgba(255,255,255,.6)}
.st-bold .items th{background:$accent;color:#fff;border-bottom:0;padding:8px 10px}
.stamp{position:absolute;top:118mm;left:50%;transform:translate(-50%,-50%) rotate(-16deg);font-size:92px;font-weight:900;
  letter-spacing:.12em;color:$stampc;opacity:.13;border:8px solid $stampc;padding:0 30px;border-radius:20px;pointer-events:none}
</style></head>
<body class="st-$style"><div class="page"><div class="accent-bar"></div>$stamp
<div class="head">
  <div class="brand">$logo<div class="name">$company</div><div class="meta">$company_meta</div></div>
  <div class="title"><h1>$doc_title</h1><div class="no"># $number</div>$draft</div>
</div>
<div class="panel">
  <div class="bill"><div class="lbl">$l_party</div><div class="n">$cust_name</div><div class="meta">$cust_meta</div></div>
  <div class="dates">
    <div><div class="lbl">$l_issue</div><div class="v">$issue</div></div>
    <div><div class="lbl">$l_due</div><div class="v">$due</div></div>
    <div class="due"><div class="lbl">$l_amount_due</div><div class="v">$amount_due</div></div>
  </div>
</div>
<table class="items"><thead><tr><th class="num">#</th><th>$l_desc</th><th class="r">$l_qty</th><th class="r">$l_price</th><th class="r">$l_amount</th></tr></thead>
<tbody>$rows</tbody></table>
<div class="sum"><table>$sum_rows</table></div>
$foot
<div class="end">$footer</div>
</div></body></html>""")


# --------------------------------------------------------------------------- PDF (drawn directly, no browser)

FONT_DIR = os.path.join(os.environ.get("WINDIR") or r"C:\Windows", "Fonts")


def _font_path(*names):
    for n in names:
        for d in (FONT_DIR, "/Library/Fonts", "/System/Library/Fonts", "/usr/share/fonts/truetype/dejavu"):
            p = os.path.join(d, n)
            if os.path.isfile(p):
                return p
    return None


def _rgb(hex_color, default=(3, 94, 87)):
    m = re.fullmatch(r"#?([0-9a-fA-F]{6})", hex_color or "")
    if not m:
        return default
    return tuple(int(m.group(1)[i:i + 2], 16) for i in (0, 2, 4))


# Words printed on documents, by document language (Settings → doc_lang). English is the key.
DOC_TEXT = {
    "ms": {
        "QUOTATION": "SEBUT HARGA", "Quote to": "Sebut harga kepada", "Valid until": "Sah sehingga",
        "STATEMENT": "PENYATA AKAUN", "Statement": "Penyata akaun", "Statement for": "Penyata untuk", "Unpaid invoices": "Invois belum dibayar",
        "Total outstanding": "Jumlah tertunggak", "Overdue": "Lewat bayar", "Balance": "Baki",
        "soa_note": "Sila jelaskan baki tertunggak. Jika anda sudah membuat bayaran, terima kasih, dan sila abaikan penyata ini.",
        "INVOICE": "INVOIS", "RECEIPT": "RESIT", "DELIVERY ORDER": "NOTA PENGHANTARAN", "DRAFT": "DRAF", "PAID": "DIBAYAR", "VOID": "BATAL",
        "Bill to": "Bil kepada", "Received from": "Diterima daripada", "Deliver to": "Hantar kepada",
        "Issue date": "Tarikh invois", "Due date": "Tarikh akhir", "Amount due": "Jumlah perlu dibayar", "Payment date": "Tarikh bayaran",
        "Invoice": "Invois", "Date": "Tarikh", "Amount received": "Jumlah diterima",
        "Description": "Perihal", "Qty": "Kuantiti", "Quantity": "Kuantiti", "Price": "Harga", "Amount": "Amaun",
        "Subtotal": "Jumlah kecil", "Discount": "Diskaun", "Total": "Jumlah", "Paid": "Dibayar", "Balance due": "Baki perlu dibayar",
        "Invoice total": "Jumlah invois", "Paid to date": "Dibayar setakat ini", "Balance remaining": "Baki",
        "Payment details": "Butiran pembayaran", "Notes": "Catatan", "Terms & conditions": "Terma & syarat", "Thank you": "Terima kasih",
        "receipt_thanks": "Kami telah menerima bayaran anda. Sila simpan resit ini untuk rekod anda.",
        "do_note": "Sila semak barang semasa penghantaran. Tandatangan dan pulangkan satu salinan kepada kami.",
        "Issued by": "Dikeluarkan oleh", "Received in good order by": "Diterima dalam keadaan baik oleh",
        "sig_line": "Nama, tandatangan & cop syarikat", "Date:": "Tarikh:", "pay_for": "Bayaran untuk invois {n}",
        "Unpaid": "Belum dibayar", "Partially paid": "Dibayar sebahagian", "Due": "Perlu dibayar", "Download PDF": "Muat turun PDF", "Copy": "Salin", "Copied": "Disalin",
        "online_gone": "Halaman ini tidak lagi tersedia.", "online_gone2": "Minta pautan baharu daripada penghantar.",
        "online_thanks": "Terima kasih, invois ini sudah dibayar sepenuhnya.", "online_void": "Invois ini telah dibatalkan. Tiada apa yang perlu dibayar.",
        "online_paid_already": "Sudah bayar? Hantar slip bayaran kepada kami supaya kami boleh merekodkannya.",
        "Reg. No.": "No. Pendaftaran", "Tax ID": "No. Cukai (TIN)", "SST No.": "No. SST", "Passport": "Pasport",
    },
    "zh": {
        "QUOTATION": "报价单", "Quote to": "客户", "Valid until": "有效期至",
        "STATEMENT": "对账单", "Statement": "对账单", "Statement for": "客户", "Unpaid invoices": "未付发票",
        "Total outstanding": "未付总额", "Overdue": "已逾期", "Balance": "余额",
        "soa_note": "请尽快付清未付余额。如您已付款，谢谢，请忽略此对账单。",
        "INVOICE": "发票", "RECEIPT": "收据", "DELIVERY ORDER": "送货单", "DRAFT": "草稿", "PAID": "已付款", "VOID": "作废",
        "Bill to": "客户", "Received from": "付款人", "Deliver to": "收货人",
        "Issue date": "开具日期", "Due date": "到期日", "Amount due": "应付金额", "Payment date": "付款日期",
        "Invoice": "发票号", "Date": "日期", "Amount received": "实收金额",
        "Description": "项目", "Qty": "数量", "Quantity": "数量", "Price": "单价", "Amount": "金额",
        "Subtotal": "小计", "Discount": "折扣", "Total": "总计", "Paid": "已付", "Balance due": "未付余额",
        "Invoice total": "发票总额", "Paid to date": "累计已付", "Balance remaining": "剩余余额",
        "Payment details": "付款方式", "Notes": "备注", "Terms & conditions": "条款与条件", "Thank you": "谢谢",
        "receipt_thanks": "我们已收到您的付款，请妥善保存此收据。",
        "do_note": "收货时请检查货品，签名后将一份交回给我们。",
        "Issued by": "发货人", "Received in good order by": "收货人（货品完好）",
        "sig_line": "姓名、签名及公司盖章", "Date:": "日期：", "pay_for": "发票 {n} 付款",
        "Unpaid": "未付款", "Partially paid": "部分付款", "Due": "到期日", "Download PDF": "下载 PDF", "Copy": "复制", "Copied": "已复制",
        "online_gone": "这个页面已经不能查看。", "online_gone2": "请向发送人索取新的链接。",
        "online_thanks": "谢谢，这张发票已经付清。", "online_void": "这张发票已作废，无需付款。",
        "online_paid_already": "已经付款？请把付款凭证发给我们，方便我们登记。",
        "Reg. No.": "注册号", "Tax ID": "税号", "SST No.": "SST 注册号", "Passport": "护照",
    },
}
DOC_DEFAULTS = {"online_gone": "This page is no longer available.", "online_gone2": "Please ask the sender for a new link.",
                "online_thanks": "Thank you, this invoice is fully paid.", "online_void": "This invoice was cancelled. There is nothing to pay.",
                "online_paid_already": "Already paid? Please send us the payment slip so that we can record it.",
                "receipt_thanks": "We have received your payment. Please keep this receipt for your records.",
                "do_note": "Please check the goods on delivery. Sign and return one copy to us.",
                "sig_line": "Name, signature & company stamp", "pay_for": "Payment for invoice {n}",
                "soa_note": "Please settle the outstanding balance. If you have already paid, thank you, and please ignore this statement."}
MONTHS_MS = "Jan Feb Mac Apr Mei Jun Jul Ogo Sep Okt Nov Dis".split()


def doc_lang(s):
    return s.get("doc_lang") if s.get("doc_lang") in ("en", "ms", "zh") else "en"


def T(s, key, **kw):
    txt = DOC_TEXT.get(doc_lang(s), {}).get(key) or DOC_DEFAULTS.get(key, key)
    return txt.format(**kw) if kw else txt


def doc_date(s, iso):
    """A date in the document language: 1 Dec 2026 / 1 Dis 2026 / 2026年12月1日."""
    try:
        d = datetime.date.fromisoformat(iso)
    except (TypeError, ValueError):
        return "—"
    lang = doc_lang(s)
    if lang == "zh":
        return f"{d.year}年{d.month}月{d.day}日"
    if lang == "ms":
        return f"{d.day} {MONTHS_MS[d.month - 1]} {d.year}"
    return f"{d.day} {d.strftime('%b %Y')}"


def company_meta_text(s):
    """Lines under the business name on every document."""
    ids = [f"{T(s, 'Reg. No.')} {s['company_reg']}" if s.get("company_reg") else "",
           f"{T(s, 'Tax ID')} {s['company_tax_id']}" if s.get("company_tax_id") else ""]
    if s.get("einvoice_enabled") == "1":
        ids += [f"{T(s, 'SST No.')} {s['company_sst_no']}" if s.get("company_sst_no") else "",
                f"MSIC {s['company_msic']}" if s.get("company_msic") else ""]
    return "\n".join(x for x in [
        s.get("company_address"),
        " · ".join(x for x in [s.get("company_phone"), s.get("company_email")] if x),
        s.get("company_website"),
        " · ".join(x for x in ids if x),
    ] if x)


ID_TYPES = {"BRN": "BRN", "NRIC": "NRIC", "PASSPORT": "Passport", "ARMY": "Army ID"}


def customer_meta_text(cust, s, with_contact=True):
    idt = ID_TYPES.get(cust.get("id_type"), cust.get("id_type") or "ID")
    ids = [f"{T(s, 'Tax ID')} {cust['tax_id']}" if cust.get("tax_id") else "",
           f"{T(s, idt)} {cust['id_no']}" if cust.get("id_no") else "",
           f"{T(s, 'SST No.')} {cust['sst_no']}" if cust.get("sst_no") else ""]
    return "\n".join(x for x in [
        cust.get("company") if cust.get("company") and cust.get("company") != cust.get("name") else "",
        cust.get("address"),
        " · ".join(x for x in [cust.get("phone"), cust.get("email")] if x) if with_contact else "",
        " · ".join(x for x in ids if x),
    ] if x)


def invoice_payment_info(inv, s):
    pay_info = inv.get("payment_info")
    return s.get("payment_info") if pay_info is None else pay_info  # invoices created before 1.1 use Settings


# A document "spec" describes one page layout; invoices, receipts and delivery orders are all drawn from it.
#   title, number, file_title, badge (small pill under the number), stamp ("PAID"/"VOID")
#   party_label, party (customer dict), facts [(label, value)] (max 2 per row), big (label, value) or None
#   columns [(label, width or None for the flexible description column, align, key)]
#   rows [dict]  - "description"/"details" go in the flexible column, other keys are already-formatted text
#   totals [(label, value, kind)] with kind n = normal line, t = total line, b = highlighted bar
#   blocks [(title, text)] two per row under the table, signatures [label, ...] at the end

def invoice_totals(inv, s):
    sym = s.get("currency_symbol") or s.get("currency") or ""
    totals = [(T(s, "Subtotal"), money(inv["subtotal"], sym), "n")]
    if inv["discount_total"]:
        lab = f'{T(s, "Discount")} ({inv["discount_value"]:g}%)' if inv["discount_type"] == "percent" else T(s, "Discount")
        totals.append((lab, "-" + money(inv["discount_total"], sym), "n"))
    if inv["tax_rate"]:
        totals.append((f'{inv["tax_label"]} ({inv["tax_rate"]:g}%)', money(inv["tax_total"], sym), "n"))
    totals.append((T(s, "Total"), money(inv["total"], sym), "t"))
    if inv["paid_total"]:
        totals.append((T(s, "Paid"), "-" + money(inv["paid_total"], sym), "n"))
    totals.append((T(s, "Balance due"), money(inv["balance"], sym), "b"))
    return totals


def invoice_spec(inv, s):
    sym = s.get("currency_symbol") or s.get("currency") or ""
    st = inv["display_status"]
    rows = [{"no": str(i), "description": it["description"], "details": it["details"], "qty": fmt_qty(it["qty"]),
             "price": money(it["unit_price"], sym), "amount": money(it["amount"], sym)} for i, it in enumerate(inv["items"], 1)]
    return {
        "title": T(s, "INVOICE"), "number": inv["number"], "file_title": pdf_name(inv["number"])[:-4],
        "badge": T(s, "DRAFT") if st == "draft" else None, "stamp": T(s, st.upper()) if st in ("paid", "void") else None,
        "stamp_kind": st,
        "party_label": T(s, "Bill to"), "party": inv["customer"],
        "facts": [(T(s, "Issue date"), doc_date(s, inv["issue_date"])), (T(s, "Due date"), doc_date(s, inv["due_date"]))],
        "big": (T(s, "Amount due"), money(inv["balance"], sym)),
        "columns": [("#", 8.0, "L", "no"), (T(s, "Description"), None, "L", "description"), (T(s, "Qty"), 18.0, "R", "qty"),
                    (T(s, "Price"), 32.0, "R", "price"), (T(s, "Amount"), 34.0, "R", "amount")],
        "rows": rows, "totals": invoice_totals(inv, s),
        "blocks": [(T(s, t), v) for t, v in (("Payment details", invoice_payment_info(inv, s)), ("Notes", inv["notes"]),
                                             ("Terms & conditions", inv["terms"])) if v],
        "signatures": None,
    }


def quote_spec(qt, s):
    sym = s.get("currency_symbol") or s.get("currency") or ""
    rows = [{"no": str(i), "description": it["description"], "details": it["details"], "qty": fmt_qty(it["qty"]),
             "price": money(it["unit_price"], sym), "amount": money(it["amount"], sym)} for i, it in enumerate(qt["items"], 1)]
    totals = [(T(s, "Subtotal"), money(qt["subtotal"], sym), "n")]
    if qt["discount_total"]:
        lab = f'{T(s, "Discount")} ({qt["discount_value"]:g}%)' if qt["discount_type"] == "percent" else T(s, "Discount")
        totals.append((lab, "-" + money(qt["discount_total"], sym), "n"))
    if qt["tax_rate"]:
        totals.append((f'{qt["tax_label"]} ({qt["tax_rate"]:g}%)', money(qt["tax_total"], sym), "n"))
    totals.append((T(s, "Total"), money(qt["total"], sym), "b"))
    return {
        "title": T(s, "QUOTATION"), "number": qt["number"], "file_title": pdf_name(qt["number"])[:-4],
        "badge": T(s, "DRAFT") if qt["status"] == "draft" else None, "stamp": None, "stamp_kind": None,
        "party_label": T(s, "Quote to"), "party": qt["customer"],
        "facts": [(T(s, "Date"), doc_date(s, qt["issue_date"])), (T(s, "Valid until"), doc_date(s, qt["valid_until"]))],
        "big": (T(s, "Total"), money(qt["total"], sym)),
        "columns": [("#", 8.0, "L", "no"), (T(s, "Description"), None, "L", "description"), (T(s, "Qty"), 18.0, "R", "qty"),
                    (T(s, "Price"), 32.0, "R", "price"), (T(s, "Amount"), 34.0, "R", "amount")],
        "rows": rows, "totals": totals,
        "blocks": [(T(s, t), v) for t, v in (("Notes", qt["notes"]), ("Terms & conditions", qt["terms"])) if v],
        "signatures": None,
    }


def receipt_spec(inv, pay, s):
    sym = s.get("currency_symbol") or s.get("currency") or ""
    # balance right after this payment (later payments are not counted)
    paid_upto = sum(p["amount"] for p in inv["payments"] if (p["date"], p["id"]) <= (pay["date"], pay["id"]))
    details = " · ".join(x for x in [pay.get("method"), pay.get("note")] if x)
    totals = [(T(s, "Invoice total"), money(inv["total"], sym), "n"), (T(s, "Paid to date"), money(paid_upto, sym), "n"),
              (T(s, "Balance remaining"), money(max(inv["total"] - paid_upto, 0), sym), "n"),
              (T(s, "Amount received"), money(pay["amount"], sym), "b")]
    number = pay["receipt_no"] or f"R{pay['id']}"
    return {
        "title": T(s, "RECEIPT"), "number": number, "file_title": pdf_name(number)[:-4],
        "badge": None, "stamp": None, "stamp_kind": None,
        "party_label": T(s, "Received from"), "party": inv["customer"],
        "facts": [(T(s, "Payment date"), doc_date(s, pay["date"])), (T(s, "Invoice"), inv["number"])],
        "big": (T(s, "Amount received"), money(pay["amount"], sym)),
        "columns": [("#", 8.0, "L", "no"), (T(s, "Description"), None, "L", "description"), (T(s, "Amount"), 40.0, "R", "amount")],
        "rows": [{"no": "1", "description": T(s, "pay_for", n=inv["number"]), "details": details, "amount": money(pay["amount"], sym)}],
        "totals": totals,
        "blocks": [(T(s, "Thank you"), T(s, "receipt_thanks"))],
        "signatures": None,
    }


def do_spec(inv, s):
    rows = [{"no": str(i), "description": it["description"], "details": it["details"], "qty": fmt_qty(it["qty"])}
            for i, it in enumerate(inv["items"], 1)]
    return {
        "title": T(s, "DELIVERY ORDER"), "number": inv["do_number"], "file_title": pdf_name(inv["do_number"])[:-4],
        "badge": None, "stamp": None, "stamp_kind": None,
        "party_label": T(s, "Deliver to"), "party": dict(inv["customer"]),
        "facts": [(T(s, "Date"), doc_date(s, today())), (T(s, "Invoice"), inv["number"])],
        "big": None,
        "columns": [("#", 8.0, "L", "no"), (T(s, "Description"), None, "L", "description"), (T(s, "Quantity"), 30.0, "R", "qty")],
        "rows": rows, "totals": [],
        "blocks": [(T(s, "Notes"), T(s, "do_note"))],
        "signatures": [T(s, "Issued by"), T(s, "Received in good order by")],
    }


DOC_STYLES = ("classic", "minimal", "bold")


def doc_style(s):
    v = (s or {}).get("doc_style")
    return v if v in DOC_STYLES else "classic"


def render_doc_pdf(spec, s):
    """Draw one document spec as an A4 PDF with fpdf2. Returns bytes."""
    import base64
    import logging
    logging.getLogger("fontTools").setLevel(logging.ERROR)  # quiet harmless font-subsetting notices
    from fpdf import FPDF
    from fpdf.enums import XPos, YPos

    accent = _rgb(s.get("accent"))
    soft = _rgb(hex_soft("#%02x%02x%02x" % accent))
    style = doc_style(s)
    WHITE = (255, 255, 255)
    INK, TXT, SLATE, MUTED, FAINT, LINE = (15, 23, 42), (30, 41, 59), (71, 85, 105), (100, 116, 139), (148, 163, 184), (226, 232, 240)
    cust = spec["party"]
    footer_txt = " · ".join(x for x in [s.get("company_name"), s.get("company_email"), s.get("company_phone")] if x)

    class Doc(FPDF):
        def footer(self):
            self.set_y(-12)
            font(8, color=FAINT)
            self.cell(0, 4, clean(footer_txt), align="C")
            self.set_xy(16, -12)
            self.cell(178, 4, f"{self.page_no()} / {{nb}}", align="R")

    pdf = Doc(unit="mm", format="A4")
    pdf.set_auto_page_break(False)
    pdf.set_margins(16, 16, 16)
    pdf.set_title(spec["file_title"])
    pdf.set_author(s.get("company_name") or APP_NAME)
    pdf.set_creator(APP_NAME)

    # Fonts: Segoe UI (Windows) with Microsoft YaHei as fallback for Chinese text.
    reg, bold = _font_path("segoeui.ttf", "arial.ttf", "DejaVuSans.ttf"), _font_path("segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf")
    if reg and bold:
        pdf.add_font("ui", "", reg)
        pdf.add_font("ui", "B", bold)
        fam = "ui"
        all_text = json.dumps([spec, {k: s.get(k) for k in s if k != "logo"}], ensure_ascii=False)
        if any(ord(ch) > 0x2FFF for ch in all_text):  # only load the big CJK font when it is needed
            cjk, cjkb = _font_path("msyh.ttc", "msyh.ttf", "simsun.ttc"), _font_path("msyhbd.ttc", "msyh.ttc", "simsun.ttc")
            try:
                if cjk:
                    pdf.add_font("cjk", "", cjk, collection_font_number=0)
                    pdf.add_font("cjk", "B", cjkb or cjk, collection_font_number=0)
                    pdf.set_fallback_fonts(["cjk"], exact_match=False)
            except Exception:  # noqa - a missing/odd CJK font must never stop the PDF
                traceback.print_exc()
        clean = lambda t: str(t or "")
    else:
        fam = "helvetica"
        clean = lambda t: str(t or "").encode("latin-1", "replace").decode("latin-1")

    def font(size, bold=False, color=TXT):
        pdf.set_font(fam, "B" if bold else "", size)
        pdf.set_text_color(*color)

    def lh(size, k=1.35):
        return size * 0.3528 * k

    def cell(x, y, w, txt, size, bold=False, color=TXT, align="L", spacing=0):
        font(size, bold, color)
        if spacing:
            pdf.set_char_spacing(spacing)
        pdf.set_xy(x, y)
        pdf.cell(w, lh(size), clean(txt), align=align)
        if spacing:
            pdf.set_char_spacing(0)

    def multi(x, y, w, txt, size, bold=False, color=TXT, k=1.35, align="L", dry=False):
        if not txt:
            return 0
        font(size, bold, color)
        pdf.set_xy(x, y)
        if dry:
            return pdf.multi_cell(w, lh(size, k), clean(txt), align=align, dry_run=True, output="HEIGHT")
        pdf.multi_cell(w, lh(size, k), clean(txt), align=align, new_x=XPos.LEFT, new_y=YPos.NEXT)
        return pdf.get_y() - y

    cjk_labels = doc_lang(s) == "zh"  # Chinese labels read better a little larger and without letter-spacing

    def label(x, y, txt, w=60, align="L", color=MUTED):
        cell(x, y, w, txt.upper(), 7.8 if cjk_labels else 6.8, True, color, align, spacing=0.2 if cjk_labels else 0.7)

    L, R = 16.0, 194.0
    W = R - L
    BOTTOM = 297 - 20

    def new_page():
        pdf.add_page()
        if style != "minimal":
            pdf.set_fill_color(*accent)
            pdf.rect(0, 0, 210, 1.8, style="F")
        return 16.0

    pdf.add_page()
    if spec.get("stamp"):  # faint rotated stamp, drawn first so content sits on top
        word = spec["stamp"]
        col = (22, 163, 74) if spec.get("stamp_kind") == "paid" else (220, 38, 38)
        with pdf.local_context(fill_opacity=0.12, stroke_opacity=0.12):
            with pdf.rotation(16, x=105, y=128):
                font(70, True, col)
                pdf.set_char_spacing(4)
                tw = pdf.get_string_width(word)
                pdf.set_draw_color(*col)
                pdf.set_line_width(2.4)
                pdf.rect(105 - tw / 2 - 9, 128 - 15, tw + 18, 30, style="D", round_corners=True, corner_radius=6)
                pdf.set_xy(105 - tw / 2 - 2, 128 - 12.5)
                pdf.cell(tw + 4, 25, word, align="C")
                pdf.set_char_spacing(0)
    if style == "classic":
        pdf.set_fill_color(*accent)
        pdf.rect(0, 0, 210, 1.8, style="F")

    # ---- header (bold: on a full-width band of the accent colour)
    y = 16.0
    logo_img = None
    logo = s.get("logo") or ""
    if logo.startswith("data:image/") and "," in logo:
        try:
            raw = base64.b64decode(logo.split(",", 1)[1])
            from PIL import Image as _Img
            iw, ih = _Img.open(io.BytesIO(raw)).size
            h_ = min(15.0, 48.0 * ih / iw)
            logo_img = (raw, h_ * iw / ih, h_)
        except Exception:  # noqa - a broken logo should not stop the PDF
            traceback.print_exc()
    title = spec["title"]
    long_title = len(title) > 9  # "DELIVERY ORDER", "NOTA PENGHANTARAN"
    title_size = 19 if long_title else 24
    head_w = W - (100 if long_title else 70)
    band = style == "bold"
    meta_text = company_meta_text(s)
    if band:
        name_c, meta_c, title_c, no_c = WHITE, tuple(int(c + (255 - c) * 0.82) for c in accent), WHITE, WHITE
    else:
        name_c, meta_c, title_c, no_c = INK, MUTED, (INK if style == "minimal" else accent), SLATE
    yr = y + 16 + (6 if spec.get("badge") else 0)
    if band:
        left_h = (logo_img[2] + 3 if logo_img else 0) + multi(L, 0, head_w, s.get("company_name"), 13, True, INK, 1.25, dry=True) + \
            (0.5 + multi(L, 0, head_w, meta_text, 8.5, False, MUTED, 1.4, dry=True) if meta_text else 0)
        band_h = max(y + left_h, yr) + 7
        pdf.set_fill_color(*accent)
        pdf.rect(0, 0, 210, band_h, style="F")
    yl = y
    if logo_img:
        raw, w_, h_ = logo_img
        try:
            if band:
                pdf.set_fill_color(*WHITE)
                pdf.rect(L - 2, yl - 1.5, w_ + 4, h_ + 3, style="F", round_corners=True, corner_radius=2)
            pdf.image(io.BytesIO(raw), x=L, y=yl, w=w_, h=h_)
            yl += h_ + 3
        except Exception:  # noqa
            traceback.print_exc()
    yl += multi(L, yl, head_w, s.get("company_name"), 13, True, name_c, 1.25)
    yl += multi(L, yl + 0.5, head_w, meta_text, 8.5, False, meta_c, 1.4)
    cell(L, y - 1, W, title, title_size, True, title_c, "R", spacing=2.6 if title_size == 24 else 1.6)
    cell(L, y + 10.5, W, f"# {spec['number']}", 10, True, no_c, "R")
    yr = y + 16
    if spec.get("badge"):
        font(6.8, True, WHITE if band else MUTED)
        pdf.set_char_spacing(0.7)
        tw = pdf.get_string_width(spec["badge"]) + 7
        pdf.set_draw_color(*(WHITE if band else (203, 213, 225)))
        pdf.set_line_width(0.25)
        pdf.rect(R - tw, yr + 0.5, tw, 4.6, style="D", round_corners=True, corner_radius=2.3)
        pdf.set_xy(R - tw, yr + 0.5)
        pdf.cell(tw, 4.6, spec["badge"], align="C")
        pdf.set_char_spacing(0)
        yr += 6
    y = band_h + 8 if band else max(yl, yr) + 7

    # ---- party / facts panel
    pad = 6.0
    px = 0.0 if style == "minimal" else pad
    lw = W * 0.55 - pad
    rx = L + W * 0.58
    cust_meta = customer_meta_text(cust, s)
    left_h = 5 + multi(L + px, 0, lw, cust.get("name"), 11, True, INK, 1.3, dry=True) + \
        (1 + multi(L + px, 0, lw, cust_meta, 9, False, SLATE, 1.4, dry=True) if cust_meta else 0)
    panel_h = max(left_h, 30 if spec.get("big") else 12) + pad * 2
    if style == "minimal":
        pdf.set_draw_color(*LINE)
        pdf.set_line_width(0.25)
        pdf.line(L, y, R, y)
        pdf.line(L, y + panel_h, R, y + panel_h)
    else:
        pdf.set_fill_color(*soft)
        pdf.rect(L, y, W, panel_h, style="F", round_corners=True, corner_radius=3.5)
    py = y + pad
    label(L + px, py, spec["party_label"])
    ny = py + 5
    ny += multi(L + px, ny, lw, cust.get("name"), 11, True, INK, 1.3)
    multi(L + px, ny + 1, lw, cust_meta, 9, False, SLATE, 1.4)
    cw = (R - px - rx) / 2
    for k, (flab, fval) in enumerate(spec["facts"][:2]):
        label(rx + k * cw, py, flab)
        cell(rx + k * cw, py + 4.5, cw, fval, 10, True, INK)
    if spec.get("big"):
        label(rx, py + 13, spec["big"][0])
        cell(rx, py + 17.5, R - px - rx, spec["big"][1], 17, True, accent)
    y += panel_h + 8

    # ---- line items
    cols = spec["columns"]
    flex = W - sum(c[1] for c in cols if c[1])
    widths = [c[1] if c[1] else flex for c in cols]
    xs = [L + sum(widths[:i]) for i in range(len(cols))]
    di = next(i for i, c in enumerate(cols) if c[1] is None)

    def table_head(y):
        hc = MUTED
        if style == "bold":
            pdf.set_fill_color(*accent)
            pdf.rect(L, y - 2.2, W, 7.7, style="F", round_corners=True, corner_radius=1.5)
            hc = WHITE
        for i, (lab, _, align, _k) in enumerate(cols):
            if i == 0:
                label(xs[i] + 1, y, lab, widths[i], color=hc)
            elif i == di:
                label(xs[i] + 2, y, lab, widths[i], color=hc)
            else:
                label(xs[i], y, lab, widths[i] - 2, align, color=hc)
        if style != "bold":
            pdf.set_draw_color(*INK)
            pdf.set_line_width(0.4)
            pdf.line(L, y + 5.5, R, y + 5.5)
        return y + 5.5

    y = table_head(y)
    dw = widths[di] - 4
    for row in spec["rows"]:
        dh = multi(xs[di] + 2, 0, dw, row["description"], 9.5, True, INK, 1.3, dry=True)
        th = multi(xs[di] + 2, 0, dw, row.get("details"), 8.5, False, MUTED, 1.35, dry=True) if row.get("details") else 0
        row_h = dh + th + 6.5
        if y + row_h > BOTTOM:
            y = table_head(new_page())
        ty = y + 3.3
        for i, (_lab, _w, align, key) in enumerate(cols):
            if i == di:
                multi(xs[i] + 2, ty, dw, row["description"], 9.5, True, INK, 1.3)
                if th:
                    multi(xs[i] + 2, ty + dh + 0.3, dw, row["details"], 8.5, False, MUTED, 1.35)
            elif i == 0:
                cell(xs[i] + 1, ty, widths[i], row.get(key, ""), 9, False, FAINT)
            else:
                cell(xs[i], ty, widths[i] - 2, row.get(key, ""), 9.5, False, TXT, align)
        y += row_h
        pdf.set_draw_color(*LINE)
        pdf.set_line_width(0.2)
        pdf.line(L, y, R, y)

    # ---- totals
    if spec["totals"]:
        need = 6.5 * len(spec["totals"]) + 12
        if y + 5 + need > BOTTOM:
            y = new_page()
        tx, tw_ = R - 84, 84.0
        y += 5
        for lab, val, kind in spec["totals"]:
            if kind == "n":
                cell(tx + 3, y, 44, lab, 9.5, False, TXT)
                cell(tx, y, tw_ - 3, val, 9.5, True, INK, "R")
                y += 6.5
            elif kind == "t":
                pdf.set_draw_color(*INK)
                pdf.set_line_width(0.4)
                pdf.line(tx, y + 0.5, R, y + 0.5)
                cell(tx + 3, y + 2.5, 40, lab, 12, True, INK)
                cell(tx, y + 2.5, tw_ - 3, val, 12, True, INK, "R")
                y += 10
            else:
                y += 1
                if style == "minimal":
                    pdf.set_draw_color(*accent)
                    pdf.set_line_width(0.6)
                    pdf.line(tx, y, R, y)
                    bc = accent
                else:
                    pdf.set_fill_color(*accent)
                    pdf.rect(tx, y, tw_, 9.5, style="F", round_corners=True, corner_radius=2.2)
                    bc = WHITE
                cell(tx + 3, y + 2.4, 44, lab, 10.5, True, bc)
                cell(tx, y + 2.4, tw_ - 3, val, 10.5, True, bc, "R")
                y += 9.5

    # ---- payment details / notes / terms (two columns)
    blocks = spec["blocks"]
    colw = (W - 10) / 2
    y += 10
    for j in range(0, len(blocks), 2):
        pair = blocks[j:j + 2]
        hs = [5 + multi(L, 0, colw, v, 8.5, False, SLATE, 1.45, dry=True) for _, v in pair]
        if y + max(hs) > BOTTOM:
            y = new_page()
        for k, (t, v) in enumerate(pair):
            x = L + k * (colw + 10)
            label(x, y, t, colw)
            multi(x, y + 5, colw, v, 8.5, False, SLATE, 1.45)
        y += max(hs) + 6

    # ---- signature boxes (delivery orders)
    if spec.get("signatures"):
        sig_h = 30.0
        if y + 6 + sig_h > BOTTOM:
            y = new_page()
        y += 6
        n = len(spec["signatures"])
        gap = 10.0
        sw = (W - gap * (n - 1)) / n
        for k, lab in enumerate(spec["signatures"]):
            x = L + k * (sw + gap)
            label(x, y, lab, sw)
            pdf.set_draw_color(*INK)
            pdf.set_line_width(0.3)
            pdf.line(x, y + 20, x + sw, y + 20)
            cell(x, y + 21.5, sw, T(s, "sig_line"), 7.5, False, MUTED)
            cell(x, y + 25.5, sw, T(s, "Date:"), 7.5, False, MUTED)

    out = pdf.output()
    return bytes(out)


def render_invoice_pdf(inv, s):
    return render_doc_pdf(invoice_spec(inv, s), s)


def esc(s):
    return html.escape(str(s or ""))


def hex_soft(hex_color, alpha=0.07):
    m = re.fullmatch(r"#?([0-9a-fA-F]{6})", hex_color or "")
    if not m:
        return "#f4f5fb"
    r, g, b = (int(m.group(1)[i:i + 2], 16) for i in (0, 2, 4))
    mix = lambda c: int(round(255 - (255 - c) * alpha))
    return f"#{mix(r):02x}{mix(g):02x}{mix(b):02x}"


def render_invoice_doc(inv, s, spec=None):
    """The invoice (or quotation) as an HTML page (preview in the app, printing, and the PDF fallback). Same content as the PDF."""
    accent = s.get("accent") if re.fullmatch(r"#[0-9a-fA-F]{6}", s.get("accent") or "") else "#035e57"
    sp = spec or invoice_spec(inv, s)
    cust = inv["customer"]
    rows = []
    for r in sp["rows"]:
        det = f'<div class="det">{esc(r["details"])}</div>' if r["details"] else ""
        rows.append(f'<tr><td class="num">{r["no"]}</td><td><div class="desc">{esc(r["description"])}</div>{det}</td>'
                    f'<td class="r">{r["qty"]}</td><td class="r">{r["price"]}</td><td class="r">{r["amount"]}</td></tr>')
    cls = {"t": ' class="tot"', "b": ' class="bal"', "n": ""}
    sums = [f'<tr{cls[k]}><td>{esc(lab)}</td><td>{esc(val)}</td></tr>' for lab, val, k in sp["totals"]]
    foot_parts = [f'<div><div class="lbl">{esc(t)}</div><div class="txt">{esc(v)}</div></div>' for t, v in sp["blocks"]]
    foot = f'<div class="foot">{"".join(foot_parts)}</div>' if foot_parts else ""
    stamp = f'<div class="stamp">{esc(sp["stamp"])}</div>' if sp["stamp"] else ""
    logo = s.get("logo") or ""
    logo_html = f'<img src="{esc(logo)}" alt="">' if logo.startswith("data:image/") else ""
    cols = [c[0] for c in sp["columns"]]
    return DOC_TPL.safe_substitute(
        title=esc(sp["file_title"]),  # browsers use the title as the "Save as PDF" file name
        accent=accent, soft=hex_soft(accent), style=doc_style(s), stampc="#16a34a" if sp["stamp_kind"] == "paid" else "#dc2626",
        stamp=stamp, logo=logo_html, company=esc(s.get("company_name")), company_meta=esc(company_meta_text(s)),
        doc_title=esc(sp["title"]), number=esc(inv["number"]),
        draft=f'<div class="draft">{esc(sp["badge"])}</div>' if sp["badge"] else "",
        l_party=esc(sp["party_label"]), cust_name=esc(cust.get("name")), cust_meta=esc(customer_meta_text(cust, s)),
        l_issue=esc(sp["facts"][0][0]), issue=esc(sp["facts"][0][1]), l_due=esc(sp["facts"][1][0]), due=esc(sp["facts"][1][1]),
        l_amount_due=esc(sp["big"][0]), amount_due=esc(sp["big"][1]),
        l_desc=esc(cols[1]), l_qty=esc(cols[2]), l_price=esc(cols[3]), l_amount=esc(cols[4]),
        rows="".join(rows), sum_rows="".join(sums), foot=foot,
        footer=esc(" · ".join(x for x in [s.get("company_name"), s.get("company_email"), s.get("company_phone")] if x)),
    )


# --------------------------------------------------------------------------- HTTP server

class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "EazyInvoice"

    def log_message(self, *a):
        pass

    def send_bytes(self, data, ctype, code=200, headers=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, obj, code=200, headers=None):
        self.send_bytes(json.dumps(obj).encode("utf-8"), "application/json; charset=utf-8", code, headers)

    def body(self):
        if not hasattr(self, "_body"):
            n = int(self.headers.get("Content-Length") or 0)
            if n > 20 * 1024 * 1024:
                raise ApiError("Request too large.", 413)
            raw = self.rfile.read(n) if n else b""
            try:
                self._body = json.loads(raw.decode("utf-8")) if raw else {}
            except ValueError:
                raise ApiError("Invalid request.")
            if not isinstance(self._body, dict):
                raise ApiError("Invalid request.")
        return self._body

    def session(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == f"ez_session_{STATE['company']}":
                return v
        return None

    def authed(self):
        return not password_set() or self.session() in sessions()

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def do_PUT(self):
        self.dispatch("PUT")

    def do_DELETE(self):
        self.dispatch("DELETE")

    def dispatch(self, method):
        self.__dict__.pop("_body", None)  # handler object is reused across keep-alive requests
        u = urllib.parse.urlparse(self.path)
        path, q = u.path, urllib.parse.parse_qs(u.query)
        try:
            host = (self.headers.get("Host") or "").split(":")[0].lower()
            if host not in ("127.0.0.1", "localhost"):
                raise ApiError("Forbidden", 403)
            # Block cross-site writes: every write must carry our custom header (forces a CORS preflight we never allow).
            if method != "GET" and self.headers.get("X-Eazy") != "1":
                raise ApiError("Forbidden", 403)
            if method == "GET" and path in ("/", "/index.html"):
                return self.send_bytes(APP_HTML.encode("utf-8"), "text/html; charset=utf-8")
            if path == "/api/focus" and method == "POST":  # a second start (e.g. a company's desktop shortcut)
                cid = str(self.body().get("company") or "")
                changed = bool(cid) and cid != STATE["company"] and cid in load_registry()["order"]
                if changed:
                    switch_to(cid)
                native = bring_to_front()
                if changed and STATE.get("window"):
                    try:
                        STATE["window"].evaluate_js("history.replaceState(null,'','#/dashboard');boot()")
                    except Exception:  # noqa
                        pass
                return self.send_json({"native": native})
            if path == "/api/ping":
                STATE["last_ping"] = time.time()
                return self.send_json({"app": APP_ID, "version": APP_VERSION})
            if path == "/api/status":
                s = get_settings()
                return self.send_json({"onboarded": s.get("onboarded") == "1",
                                       "locked": bool(s.get("password_hash")) and self.session() not in sessions(),
                                       "company": STATE["company"], "companies": len(load_registry()["order"]),
                                       "can_shortcut": can_make_shortcut(),
                                       "company_name": s.get("company_name"), "logo": s.get("logo"),
                                       "accent": s.get("accent"), "version": APP_VERSION, "lang": s.get("lang") or "en",
                                       "migrated": bool(STATE.pop("migrated_from", None)),
                                       "updated": bool(STATE.pop("just_updated", False))})
            if path == "/api/onboard" and method == "POST":
                if get_settings().get("onboarded") == "1":
                    raise ApiError("Already set up.")
                b = self.body()
                if not str(b.get("company_name") or "").strip():
                    raise ApiError("Business name is required.")
                put_settings({k: b[k] for k in PUBLIC_SETTING_KEYS if k in b})
                headers = {}
                if b.get("password"):
                    set_password(b["password"])
                    tok = secrets.token_urlsafe(32)
                    sessions().add(tok)
                    headers["Set-Cookie"] = session_cookie(tok)
                put_settings({"onboarded": "1"})
                return self.send_json({"ok": True}, headers=headers)
            if path == "/api/login" and method == "POST":
                time.sleep(0.4)
                if not check_password(self.body().get("password") or ""):
                    raise ApiError("Wrong password. Please try again.", 401)
                tok = secrets.token_urlsafe(32)
                sessions().add(tok)
                return self.send_json({"ok": True}, headers={"Set-Cookie": session_cookie(tok)})
            if path == "/api/logout" and method == "POST":
                sessions().discard(self.session())
                return self.send_json({"ok": True}, headers={"Set-Cookie": f"ez_session_{STATE['company']}=; Max-Age=0; Path=/"})
            # Company list and switching work on the lock screen too: the company you switch to keeps its own lock.
            if path == "/api/companies" and method == "GET":
                return self.send_json(api_companies_list(self, q))
            if path == "/api/companies/switch" and method == "POST":
                return self.send_json(api_company_switch(self, q))
            m = re.fullmatch(r"/doc/invoice/(\d+)", path)
            if m and method == "GET":
                pt = q.get("pt", [None])[0]
                if not (self.authed() or (pt and pt in PRINT_TOKENS)):
                    raise ApiError("Locked", 401)
                with DB() as c:
                    inv = load_invoice(c, int(m.group(1)))
                return self.send_bytes(render_invoice_doc(inv, get_settings()).encode("utf-8"), "text/html; charset=utf-8")
            m = re.fullmatch(r"/doc/quote/(\d+)", path)
            if m and method == "GET":
                if not self.authed():
                    raise ApiError("Locked", 401)
                with DB() as c:
                    qt = load_quote(c, int(m.group(1)))
                st = get_settings()
                return self.send_bytes(render_invoice_doc(qt, st, quote_spec(qt, st)).encode("utf-8"), "text/html; charset=utf-8")
            if not path.startswith("/api/"):
                raise ApiError("Not found", 404)
            if not self.authed():
                raise ApiError("Locked", 401)
            for meth, rx, fn in ROUTES:
                if meth == method:
                    mm = re.fullmatch(rx, path)
                    if mm:
                        res = fn(self, q, *mm.groups())
                        if res is not None:
                            self.send_json(res)
                        return
            raise ApiError("Not found", 404)
        except ApiError as e:
            self.send_json({"error": str(e)}, e.code)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as e:  # noqa
            traceback.print_exc()
            try:
                self.send_json({"error": f"Unexpected error: {e}"}, 500)
            except Exception:
                pass


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False


def ping_existing(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=1.5) as r:
            return json.loads(r.read().decode()).get("app") == APP_ID
    except Exception:
        return False


def focus_existing(port, company=None):
    """Ask the copy that is already running to bring its window to the front (and open `company`).
    True if it has a native window."""
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/focus", method="POST",
                                     data=json.dumps({"company": company or ""}).encode(),
                                     headers={"X-Eazy": "1", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=2) as r:
            return bool(json.loads(r.read().decode()).get("native"))
    except Exception:
        return False


def open_ui(url):
    """Browser mode (used when the native window is not available): Edge/Chrome in app mode, else the default browser."""
    browser = find_browser()
    if browser and os.name == "nt" and "--browser-tab" not in sys.argv:
        try:
            subprocess.Popen([browser, f"--app={url}", "--window-size=1380,900"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except OSError:
            pass
    webbrowser.open(url)


def watchdog():
    """Browser mode without a console: quit a few minutes after the app window is closed."""
    last_tick = time.time()
    while True:
        time.sleep(10)
        now = time.time()
        if now - last_tick > 60:  # computer was asleep: don't count that time
            STATE["last_ping"] = now
        last_tick = now
        if STATE["last_ping"] and now - STATE["last_ping"] > 240:
            STATE["server"].shutdown()
            return


# --------------------------------------------------------------------------- native window (pywebview + Microsoft Edge WebView2)

def dialog_file_types(desc, ext):
    """File-type filters for the Save dialog. pywebview only accepts letters, digits and spaces in a description
    ("CSV (opens in Excel)" was refused), so anything else is dropped."""
    desc = re.sub(r"\s+", " ", re.sub(r"[^\w ]+", " ", desc or "")).strip() or "File"
    return (f"{desc} (*.{ext})", "All files (*.*)") if ext else ("All files (*.*)",)


class NativeBridge:
    """Functions the page can call as window.pywebview.api.* when it runs in the native window."""

    def save_file(self, name, b64, desc="File", ext=""):
        """Show the Windows "Save as" dialog and write the file. Returns the saved path, or None if cancelled."""
        import base64
        import webview
        win = STATE.get("window")
        ext = (ext or os.path.splitext(name)[1] or "").lstrip(".")
        types = dialog_file_types(desc, ext)
        mode = webview.FileDialog.SAVE if hasattr(webview, "FileDialog") else webview.SAVE_DIALOG
        folder = os.path.join(os.path.expanduser("~"), "Documents")
        res = win.create_file_dialog(mode, directory=folder if os.path.isdir(folder) else "", save_filename=name, file_types=types)
        if not res:
            return None
        path = res[0] if isinstance(res, (list, tuple)) else res
        if ext and not path.lower().endswith("." + ext.lower()):
            path += "." + ext
        with open(path, "wb") as f:
            f.write(base64.b64decode(b64))
        return path

    def quit(self):
        threading.Thread(target=quit_app, daemon=True).start()


def quit_app():
    """Really quit: remove the tray icon and close the window (main() then stops the server)."""
    STATE["quitting"] = True
    time.sleep(0.2)
    stop_tray()
    win = STATE.get("window")
    if win:
        win.destroy()


# ---- system tray: closing the window keeps Eazy Invoice running next to the clock; right-click → Quit

TRAY_TEXT = {
    "en": ("Open Eazy Invoice", "Quit Eazy Invoice", "Eazy Invoice is still running here. Right-click this icon and choose Quit to close it completely."),
    "ms": ("Buka Eazy Invoice", "Keluar dari Eazy Invoice", "Eazy Invoice masih berjalan di sini. Klik kanan ikon ini dan pilih Keluar untuk menutupnya sepenuhnya."),
    "zh": ("打开 Eazy Invoice", "退出 Eazy Invoice", "Eazy Invoice 仍在这里运行。右键点击这个图标，选择“退出”即可完全关闭。"),
}


def tray_image(size=64):
    """The app logo (same shapes as eazy-invoice-logo.svg / build-tools/make_icon.py), drawn big then scaled down."""
    from PIL import Image, ImageDraw
    ss = size * 8
    k = ss / 100
    tf = lambda pts: [(x * k, y * k) for x, y in pts]
    img = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, ss - 1, ss - 1], radius=31 * k, fill=(2, 90, 93, 255))
    d.polygon(tf([(24, 26), (73.6, 26), (73.6, 34.3), (81.8, 34.3), (63, 62.9), (82, 62.9), (82, 72.1), (46.4, 72.1),
                  (70, 34.3), (26.6, 34.3), (26.6, 44.5), (47.5, 44.5), (47.5, 52.5), (26.6, 52.5), (26.6, 62.9),
                  (48.4, 62.9), (43.1, 72.1), (24, 72.1), (18, 66.1), (18, 32)]), fill=(255, 255, 255, 255))
    d.rounded_rectangle([18 * k, 26 * k, 26.6 * k, 72.1 * k], radius=6 * k, fill=(255, 255, 255, 255))
    d.polygon(tf([(73.6, 26), (81.8, 34.3), (73.6, 34.3)]), fill=(111, 236, 176, 255))
    return img.resize((size, size), Image.LANCZOS)


def start_tray():
    """Show the tray icon (pystray). Returns False if it is not available; then closing the window quits."""
    try:
        import pystray
    except Exception:  # noqa
        return False
    lang = get_settings().get("lang") if get_settings().get("lang") in TRAY_TEXT else "en"
    open_txt, quit_txt, _tip = TRAY_TEXT[lang]
    try:
        icon = pystray.Icon("EazyInvoice", tray_image(), APP_NAME, menu=pystray.Menu(
            pystray.MenuItem(open_txt, lambda i, it: threading.Thread(target=bring_to_front, daemon=True).start(), default=True),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(quit_txt, lambda i, it: threading.Thread(target=quit_app, daemon=True).start())))
        STATE["tray"] = icon
        threading.Thread(target=icon.run, daemon=True).start()
        return True
    except Exception:  # noqa
        traceback.print_exc()
        STATE.pop("tray", None)
        return False


def stop_tray():
    icon = STATE.pop("tray", None)
    if icon:
        try:
            icon.stop()
        except Exception:  # noqa
            pass


def on_window_closing():
    """The window's close button. With the tray: hide instead of quitting (return False cancels the close)."""
    if STATE.get("quitting") or not STATE.get("tray") or get_settings().get("close_to_tray") == "0":
        stop_tray()
        return True
    win = STATE.get("window")
    threading.Thread(target=win.hide, daemon=True).start()
    if get_settings().get("tray_tip_shown") != "1":  # explain once where the app went
        put_settings({"tray_tip_shown": "1"})
        lang = get_settings().get("lang") if get_settings().get("lang") in TRAY_TEXT else "en"
        try:
            STATE["tray"].notify(TRAY_TEXT[lang][2], APP_NAME)
        except Exception:  # noqa
            pass
    return False


def bring_to_front():
    win = STATE.get("window")
    if not win:
        return False
    try:
        win.show()
        win.restore()
        win.on_top = True  # briefly on top so it really comes to the front
        time.sleep(0.3)
        win.on_top = False
    except Exception:  # noqa
        traceback.print_exc()
    return True


def smoke_test(win, out):
    """--smoke-test <file>: used by the Windows build check. Waits for the page, checks it, writes JSON, closes."""
    res = {"ok": False}
    try:
        for _ in range(60):
            ready = win.evaluate_js("!!document.querySelector('#obName, #main')")
            bridge = win.evaluate_js("!!(window.pywebview && window.pywebview.api && window.pywebview.api.save_file)")
            if ready and bridge:
                break
            time.sleep(0.5)
        res.update(page=bool(ready), bridge=bool(bridge), title=win.evaluate_js("document.title"),
                   lang_switch=bool(win.evaluate_js("!!document.querySelector('[data-lang=zh]')")),
                   status=json.loads(urllib.request.urlopen(f"http://127.0.0.1:{STATE['port']}/api/status", timeout=5).read()))
        res["pdfs"] = smoke_pdfs()
        res["companies"] = smoke_companies()
        res["save_dialog_filters"] = save_dialog_filters_ok()
        res["tray"] = bool(STATE.get("tray_ok"))
        if res["tray"]:  # the close button must hide the window, not quit
            res["close_hides"] = on_window_closing() is False and STATE.get("window") is not None
        res["ok"] = (res["page"] and res["bridge"] and res["status"].get("version") == APP_VERSION and all(res["pdfs"].values()) and all(res["companies"].values()) and res["save_dialog_filters"]
                     and res["tray"] == res.get("close_hides", False))
    except Exception as e:  # noqa
        res["error"] = repr(e)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(res, f, indent=2)
    quit_app()


def save_dialog_filters_ok():
    """Build check: every Save dialog the app opens must pass pywebview's own filter check."""
    from webview.util import parse_file_type
    try:
        for desc, ext in (("CSV (opens in Excel)", "csv"), ("PDF document", "pdf"), ("Eazy Invoice backup", "db"), ("", "")):
            for t in dialog_file_types(desc, ext):
                parse_file_type(t)
        return True
    except ValueError:
        return False


def webview_available():
    try:
        import webview  # noqa: F401
        return True
    except Exception:  # noqa
        return False


def smoke_pdfs():
    """Build check: set up a sample business and make every kind of PDF (English and Chinese)."""
    base = f"http://127.0.0.1:{STATE['port']}"

    def call(method, path, body=None, raw=False):
        req = urllib.request.Request(base + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                     headers={"X-Eazy": "1", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            data = r.read()
        return data if raw else json.loads(data)

    if get_settings().get("onboarded") != "1":
        call("POST", "/api/onboard", {"company_name": "Kedai Ujian Sdn Bhd", "company_address": "1 Jalan Test, Kuala Lumpur"})
    cu = call("POST", "/api/customers", {"name": "陈大文 Tan", "phone": "012-345 6789"})
    inv = call("POST", "/api/invoices", {"customer_id": cu["id"], "number": f"SMOKE-{int(time.time())}", "status": "sent",
                                         "items": [{"description": "测试 Test item", "qty": 2, "unit_price": 12345}]})
    pay = call("POST", f"/api/invoices/{inv['id']}/payments", {"amount": 1000})["payments"][0]
    out = {}
    for lang in ("en", "zh"):
        call("PUT", "/api/settings", {"doc_lang": lang})
        for kind, path in (("invoice", f"/api/invoices/{inv['id']}/pdf"), ("receipt", f"/api/payments/{pay['id']}/receipt"),
                           ("delivery_order", f"/api/invoices/{inv['id']}/do")):
            data = call("GET", path, raw=True)
            out[f"{kind}_{lang}"] = data[:5] == b"%PDF-" and len(data) > 2000
    for st in DOC_STYLES:  # every invoice style must draw (bold and minimal take other paths through the PDF code)
        call("PUT", "/api/settings", {"doc_style": st})
        data = call("GET", f"/api/invoices/{inv['id']}/pdf", raw=True)
        out[f"style_{st}"] = data[:5] == b"%PDF-" and len(data) > 2000
    call("PUT", "/api/settings", {"doc_style": "classic"})
    # quotation: PDF in both languages, then "Convert to invoice" must copy the lines and total
    qt = call("POST", "/api/quotes", {"customer_id": cu["id"], "number": f"SMOKEQ-{int(time.time())}",
                                      "items": [{"description": "报价 Quote item", "qty": 3, "unit_price": 2500}]})
    for lang in ("en", "zh"):
        call("PUT", "/api/settings", {"doc_lang": lang})
        data = call("GET", f"/api/quotes/{qt['id']}/pdf", raw=True)
        out[f"quotation_{lang}"] = data[:5] == b"%PDF-" and len(data) > 2000
    for lang in ("en", "zh"):
        call("PUT", "/api/settings", {"doc_lang": lang})
        data = call("GET", f"/api/customers/{cu['id']}/statement", raw=True)
        out[f"statement_{lang}"] = data[:5] == b"%PDF-" and len(data) > 2000
    conv = call("POST", f"/api/quotes/{qt['id']}/convert")
    made = call("GET", f"/api/invoices/{conv['id']}")
    out["quotation_to_invoice"] = (made["total"] == qt["total"] == 7500 and len(made["items"]) == 1 and made["status"] == "draft"
                                   and call("GET", f"/api/quotes/{qt['id']}")["display_status"] == "invoiced")
    call("PUT", "/api/settings", {"doc_lang": "en"})
    return out


def smoke_companies():
    """Build check: add a second company, keep its data apart, switch back, then delete it (name typed)."""
    base = f"http://127.0.0.1:{STATE['port']}"

    def call(method, path, body=None):
        req = urllib.request.Request(base + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                     headers={"X-Eazy": "1", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            return {"http_error": e.code}

    first = STATE["company"]
    new = call("POST", "/api/companies")
    out = {"created": bool(new.get("ok"))}
    call("POST", "/api/onboard", {"company_name": "Syarikat Kedua"})
    out["separate_data"] = call("GET", "/api/customers") == []
    out["switched_back"] = call("POST", "/api/companies/switch", {"id": first}).get("active") == first
    out["wrong_name_refused"] = "http_error" in call("POST", f"/api/companies/{new.get('id')}/delete", {"name": "x"})
    out["deleted"] = bool(call("POST", f"/api/companies/{new.get('id')}/delete", {"name": "Syarikat Kedua"}).get("ok"))
    out["one_left"] = len(call("GET", "/api/companies").get("companies", [])) == 1
    # reset, then bring the company back from the set-up screen's list
    out["reset"] = bool(call("POST", "/api/reset", {"confirm": "RESET"}).get("ok"))
    found = call("GET", "/api/found-data").get("found", [])
    out["found_after_reset"] = len(found) >= 1
    out["brought_back"] = bool(found) and bool(call("POST", "/api/found-data/import", {"folder": found[0]["folder"]}).get("ok"))
    if can_make_shortcut():
        r = call("POST", "/api/shortcut", {})
        out["shortcut"] = bool(r.get("ok")) and os.path.isfile(r.get("path", ""))
        try:
            os.remove(r["path"])  # leave the build machine's desktop as it was
        except (KeyError, OSError):
            pass
    return out


def smoke_restart_parent(out):
    """--smoke-restart <file>: the build check restarts the app exactly like an update does. The check then makes
    sure the new copy unpacked into its own temp folder and that both temp folders are gone afterwards."""
    time.sleep(3)
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"parent_mei": getattr(sys, "_MEIPASS", ""), "parent_pid": os.getpid()}, f)
    restart_app(["--smoke-restart-child", out, "--data-dir", DATA_DIR, "--port", str(STATE["port"])])


def smoke_restart_child(out):
    time.sleep(3)
    try:
        with open(out, encoding="utf-8") as f:
            res = json.load(f)
    except (OSError, ValueError):
        res = {}
    res.update(child_mei=getattr(sys, "_MEIPASS", ""), child_pid=os.getpid(), child_version=APP_VERSION)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(res, f)
    quit_app()  # a normal quit must clean up too


def run_native_window(url):
    """Show the app in its own window. Returns False when pywebview / WebView2 is not available (use the browser)."""
    try:
        import webview
    except Exception:  # noqa - not installed (running from source without it)
        return False
    smoke = _arg("--smoke-test")
    try:
        win = webview.create_window(APP_NAME, url, width=1380, height=900, min_size=(1024, 680), js_api=NativeBridge(),
                                    text_select=True, background_color="#f5f6fa")
        STATE["window"] = win
        win.events.closing += on_window_closing
        STATE["tray_ok"] = start_tray()
        if smoke:
            win.events.loaded += lambda: threading.Thread(target=smoke_test, args=(win, smoke), daemon=True).start()
        for flag, fn in (("--smoke-restart", smoke_restart_parent), ("--smoke-restart-child", smoke_restart_child)):
            if _arg(flag):
                win.events.loaded += lambda fn=fn, flag=flag: threading.Thread(target=fn, args=(_arg(flag),), daemon=True).start()
        webview.start(gui="edgechromium" if os.name == "nt" else None)
        stop_tray()
        return True
    except Exception:  # noqa - e.g. the WebView2 runtime is missing: fall back to the browser
        traceback.print_exc()
        STATE.pop("window", None)
        return False


def main():
    port = DEFAULT_PORT
    if "--port" in sys.argv:  # e.g. --port 8799, to run a second copy side by side
        try:
            port = int(sys.argv[sys.argv.index("--port") + 1])
        except (IndexError, ValueError):
            pass
    try:
        srv = Server(("127.0.0.1", port), Handler)
    except OSError:
        if ping_existing(port):  # already running: show that window instead of starting a second copy
            if not focus_existing(port, _arg("--company")):
                open_ui(f"http://127.0.0.1:{port}/")
            return
        srv = Server(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
    STATE["server"], STATE["port"] = srv, port
    # Only the running instance touches the data (another copy just showed the existing window above).
    try:
        STATE["migrated_from"] = migrate_legacy_db()
    except Exception:  # noqa - never block start-up; the old file stays where it was
        traceback.print_exc()
    use_company(load_registry()["active"])
    want = _arg("--company")  # a company's desktop shortcut
    if want and want != STATE["company"] and want in load_registry()["order"]:
        try:
            switch_to(want)
        except Exception:  # noqa
            traceback.print_exc()
    for cid in load_registry()["order"]:  # daily safety copy of every company
        try:
            auto_backup(14, *company_paths(cid))
        except Exception:  # noqa
            traceback.print_exc()
    after_update = "--after-update" in sys.argv
    if after_update:
        STATE["just_updated"] = True
    threading.Thread(target=cleanup_old_exe, daemon=True).start()
    threading.Thread(target=job_loop, daemon=True).start()
    url = f"http://127.0.0.1:{port}/"
    if sys.stdout:
        print(f"\n  {APP_NAME} {APP_VERSION} is running at {url}")
        print(f"  Data file: {DB_PATH}\n")

    # Native window (default): closing it ends the app. Browser mode: --browser, or when the window cannot open.
    if "--browser" not in sys.argv and "--no-browser" not in sys.argv and webview_available():
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        if run_native_window(url):
            srv.shutdown()
            srv.server_close()
            return
        srv.shutdown()  # window could not open: serve on this thread and use the browser instead
    if not sys.stdout:
        threading.Thread(target=watchdog, daemon=True).start()
    if after_update and "--browser" in sys.argv:
        # The browser window that started the update reloads by itself; open a new one only if nobody shows up.
        threading.Timer(10, lambda: None if STATE["last_ping"] else open_ui(url)).start()
    elif "--no-browser" not in sys.argv:
        threading.Timer(0.5, open_ui, args=(url,)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


# --------------------------------------------------------------------------- front-end (single page app)

APP_HTML = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover">
<title>Eazy Invoice</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'%3E%3Crect width='100' height='100' rx='31' fill='%23025a5d'/%3E%3Cpath fill='%23fff' d='M24 26H73.6V34.3H81.8L63 62.9H82V72.1H46.4L70 34.3H26.6V44.5H47.5V52.5H26.6V62.9H48.4L43.1 72.1H24A6 6 0 0 1 18 66.1V32A6 6 0 0 1 24 26Z'/%3E%3Cpath fill='%236fecb0' d='M73.6 26L81.8 34.3H73.6Z'/%3E%3C/svg%3E">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap" rel="stylesheet">
<style>
:root{
  --accent:#035e57;--accent-ink:#fff;
  --accent-soft:color-mix(in srgb,var(--accent) 10%,#fff);
  --accent-softer:color-mix(in srgb,var(--accent) 5%,#fff);
  --bg:#f5f6fa;--panel:#fff;--ink:#0f172a;--ink-2:#334155;--muted:#64748b;--faint:#94a3b8;
  --line:#e8eaf1;--line-2:#f0f2f7;
  --green:#16a34a;--green-soft:#e9f8ef;--red:#e11d48;--red-soft:#fdecf0;--amber:#d97706;--amber-soft:#fdf3e2;
  --blue:#2563eb;--blue-soft:#e8f0fe;
  --r:14px;--shadow:0 1px 2px rgba(15,23,42,.04),0 4px 16px rgba(15,23,42,.04);
  --shadow-lg:0 20px 60px rgba(15,23,42,.18);
}
*{box-sizing:border-box}
html,body{margin:0;height:100%}
body{font-family:Inter,"Segoe UI Variable Text","Segoe UI",system-ui,sans-serif;background:var(--bg);color:var(--ink);font-size:14px;
  -webkit-font-smoothing:antialiased;font-feature-settings:"cv11","ss01"}
button,input,select,textarea{font:inherit;color:inherit}
a{color:inherit;text-decoration:none}
h1,h2,h3{margin:0;letter-spacing:-.02em}
body{padding-left:env(safe-area-inset-left,0px);padding-right:env(safe-area-inset-right,0px)}
::selection{background:var(--accent-soft)}

/* layout */
.app{display:grid;grid-template-columns:252px 1fr;min-height:100vh}
.side{background:var(--panel);border-right:1px solid var(--line);padding:20px 14px;display:flex;flex-direction:column;gap:4px;position:sticky;top:0;height:100vh}
.logo{display:flex;align-items:center;gap:11px;padding:4px 10px 22px}
.logo-mark{width:38px;height:38px;flex-shrink:0;color:#035e57;display:grid;place-items:center}
.logo-mark svg{width:100%;height:100%;display:block}
.logo b{font-size:15.5px;letter-spacing:-.02em;display:block}
.logo small{color:var(--muted);font-size:11.5px}
.made-by{color:inherit;text-decoration:none;cursor:pointer}.made-by:hover{text-decoration:underline}
.logo .made-by:hover{color:var(--accent)}
.nav a{display:flex;align-items:center;gap:11px;padding:9px 12px;border-radius:10px;color:var(--ink-2);font-weight:500;transition:.15s}
.nav a:hover{background:var(--line-2)}
.nav a.on{background:var(--accent-soft);color:var(--accent);font-weight:600}
.nav a svg{opacity:.85}
.nav .sec{font-size:11px;text-transform:uppercase;letter-spacing:.1em;color:var(--faint);font-weight:600;padding:16px 12px 6px}
.side-foot{margin-top:auto;border-top:1px solid var(--line);padding-top:14px}
.biz{display:flex;align-items:center;gap:10px;padding:8px 10px;border-radius:12px}
.biz .av{width:34px;height:34px;border-radius:10px;background:var(--line-2);display:grid;place-items:center;font-weight:700;color:var(--muted);overflow:hidden;flex-shrink:0}
.biz .av img{width:100%;height:100%;object-fit:contain;background:#fff}
.biz .nm{font-weight:600;font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.biz .sub{font-size:11.5px;color:var(--muted)}
.side-actions{display:flex;gap:6px;padding:8px 6px 0}
button.biz{width:100%;border:0;background:transparent;cursor:pointer;text-align:left;color:inherit;font:inherit}
button.biz:hover{background:var(--line-2)}
button.biz>svg{color:var(--faint);flex-shrink:0}
.menu.co-menu{left:0;right:auto;top:auto;bottom:calc(100% + 6px);width:100%;min-width:240px;max-height:60vh;overflow:auto}
.co-menu .co-h{font-size:11px;text-transform:uppercase;letter-spacing:.1em;color:var(--faint);font-weight:600;padding:6px 11px 4px}
.co-menu button .av,.co-row .av,.lock-cos .av{width:28px;height:28px;border-radius:8px;background:var(--line-2);display:grid;place-items:center;font-weight:700;font-size:11px;color:var(--muted);overflow:hidden;flex-shrink:0}
.co-menu button .av img,.co-row .av img,.lock-cos .av img{width:100%;height:100%;object-fit:contain;background:#fff}
.co-menu button.on{background:var(--accent-soft)}
.co-menu button>.co-n+svg{margin-left:auto;color:var(--accent)}
.co-n{display:flex;flex-direction:column;min-width:0;flex:1}
.co-n b{font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.co-n small{color:var(--muted);font-size:11.5px;display:flex;align-items:center;gap:3px}
.co-row{display:flex;align-items:center;gap:12px;padding:10px 0;border-bottom:1px solid var(--line-2)}
.co-row:last-of-type{border-bottom:0}
.co-row .av{width:36px;height:36px;border-radius:10px;font-size:13px}
.co-acts{display:flex;gap:6px;align-items:center;flex-wrap:wrap;justify-content:flex-end}
.btn.ghost.danger{color:var(--red)}.btn.ghost.danger:hover{background:var(--red-soft)}
.found{border:1px solid color-mix(in srgb,var(--accent) 30%,#fff);background:var(--accent-soft);border-radius:14px;padding:14px 16px;margin-bottom:22px;display:flex;flex-direction:column;gap:10px}
.found-h{display:flex;gap:10px;align-items:flex-start;color:var(--accent)}
.found-h b{display:block;color:var(--ink);font-size:14px}.found-h span{color:var(--muted);font-size:12.5px}
.cr-steps{margin:0 0 12px;padding-left:20px;display:flex;flex-direction:column;gap:6px;font-size:13.5px}
.cr-co{border:1px solid var(--line);border-radius:12px;padding:12px 14px;margin-bottom:12px}.cr-co>b{display:block;margin-bottom:6px}
.found-r{display:flex;align-items:center;gap:12px;background:#fff;border-radius:10px;padding:9px 12px}
#obShortcut{margin-top:18px}
.ver-link{display:flex;align-items:center;justify-content:center;gap:6px;width:100%;margin-top:6px;border:0;background:transparent;color:var(--muted);font-size:12px;font-weight:500;padding:7px;border-radius:8px;cursor:pointer}
.ver-link:hover{background:var(--line-2);color:var(--accent)}
.lock-cos{margin-top:22px;padding-top:16px;border-top:1px solid var(--line-2);display:flex;flex-direction:column;gap:6px;align-items:stretch}
.lock-cos>span{font-size:12px;color:var(--muted)}
.lock-cos .btn{justify-content:flex-start;gap:10px}
.side-actions button{flex:1}

.main{min-width:0}
.top{display:flex;align-items:center;justify-content:space-between;gap:16px;padding:26px 36px 0;max-width:1260px;margin:0 auto;flex-wrap:wrap}
.top h1{font-size:25px;font-weight:700}
.top .crumb{color:var(--muted);font-size:13px;display:flex;align-items:center;gap:4px;margin-bottom:4px}
.top .crumb a:hover{color:var(--accent)}
.actions{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.content{padding:22px 36px 60px;max-width:1260px;margin:0 auto}

/* components */
.btn{display:inline-flex;align-items:center;justify-content:center;gap:7px;height:38px;padding:0 15px;border-radius:10px;border:1px solid var(--line);
  background:var(--panel);font-weight:600;font-size:13.5px;cursor:pointer;transition:.15s;white-space:nowrap;color:var(--ink-2)}
.btn:hover{border-color:#d5d9e4;background:#fafbfd}
.btn:active{transform:translateY(1px)}
.btn.primary{background:var(--accent);border-color:var(--accent);color:var(--accent-ink);box-shadow:0 4px 14px color-mix(in srgb,var(--accent) 28%,transparent)}
.btn.primary:hover{filter:brightness(1.07)}
.btn.ghost{border-color:transparent;background:transparent}
.btn.ghost:hover{background:var(--line-2)}
.btn.danger{color:var(--red)}
.btn.danger:hover{background:var(--red-soft);border-color:#f7c6d2}
.btn.sm{height:32px;padding:0 11px;font-size:12.5px;border-radius:9px}
.btn[disabled]{opacity:.55;pointer-events:none}
.icon-btn{width:34px;height:34px;display:inline-grid;place-items:center;border-radius:9px;border:0;background:transparent;cursor:pointer;color:var(--muted)}
.icon-btn:hover{background:var(--line-2);color:var(--ink)}
.icon-btn.del:hover{background:var(--red-soft);color:var(--red)}
.card{background:var(--panel);border:1px solid var(--line);border-radius:var(--r);box-shadow:var(--shadow)}
.card-h{display:flex;align-items:center;justify-content:space-between;padding:18px 20px 0;gap:10px}
.card-h h3{font-size:15px;font-weight:650;flex:0 1 auto;min-width:min-content;word-break:keep-all}
.card-b{padding:18px 20px}
.muted{color:var(--muted)}
.chip{display:inline-flex;align-items:center;gap:6px;padding:3px 10px;border-radius:99px;font-size:12px;font-weight:600;white-space:nowrap}
.chip::before{content:"";width:6px;height:6px;border-radius:50%;background:currentColor}
.s-draft{background:#eef0f4;color:#64748b}.s-sent{background:var(--blue-soft);color:var(--blue)}
.s-partial{background:var(--amber-soft);color:var(--amber)}.s-paid{background:var(--green-soft);color:var(--green)}
.s-overdue{background:var(--red-soft);color:var(--red)}.s-void{background:#eef0f4;color:#94a3b8;text-decoration:line-through}
.s-accepted{background:var(--green-soft);color:var(--green)}.s-invoiced{background:var(--accent-soft);color:var(--accent)}
.s-declined{background:var(--red-soft);color:var(--red)}.s-expired{background:var(--amber-soft);color:var(--amber)}
.fb-opts{display:flex;flex-direction:column;gap:8px;margin-top:14px}
.fb-opt{display:flex;align-items:center;gap:12px;width:100%;text-align:left;border:1px solid var(--line);background:var(--panel);border-radius:12px;padding:12px 14px;cursor:pointer;color:var(--ink);font:inherit}
.fb-opt:hover{border-color:var(--accent);background:var(--accent-softer)}
.fb-opt .fi{width:36px;height:36px;border-radius:10px;display:grid;place-items:center;background:var(--accent-soft);color:var(--accent);flex-shrink:0}
.fb-opt span.tx{flex:1;display:flex;flex-direction:column;min-width:0}.fb-opt small{color:var(--muted);font-size:12px;margin-top:1px}
.ver-link+.ver-link{margin-top:0}
.ver-link{white-space:nowrap}.ver-link span{overflow:hidden;text-overflow:ellipsis}

/* stats */
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:16px}
.stat{padding:18px 20px;position:relative;overflow:hidden}
.stat .k{display:flex;align-items:center;gap:8px;color:var(--muted);font-weight:500;font-size:13px}
.stat .k i{width:30px;height:30px;border-radius:9px;display:grid;place-items:center;font-style:normal}
.stat .v{font-size:25px;font-weight:700;letter-spacing:-.03em;margin-top:12px}
.stat .d{font-size:12.5px;color:var(--muted);margin-top:2px}
.grid2{display:grid;grid-template-columns:1.6fr 1fr;gap:16px;margin-top:16px}

/* chart */
.chart{display:flex;align-items:flex-end;gap:14px;height:210px;padding:10px 4px 0}
/* reports */
.rbar{display:flex;gap:12px;align-items:center;flex-wrap:wrap;padding:12px 14px}
.rpick{display:flex;gap:6px;align-items:center}
.rpick .in{height:36px;width:auto}
.delta{font-size:12px;font-weight:600;margin-top:4px}
.delta.up{color:var(--green)}.delta.down{color:var(--red)}.delta.flat{color:var(--muted)}
.rchart{position:relative;height:260px;margin-top:6px}
.rgrid{position:absolute;left:0;right:0;top:8px;bottom:24px}
.rgrid div{position:absolute;left:0;right:0;border-top:1px dashed var(--line)}
.rgrid span{position:absolute;left:0;top:-9px;font-size:11px;color:var(--faint);background:var(--panel);padding-right:6px}
.rcols{position:absolute;left:52px;right:0;top:8px;bottom:0;display:flex;align-items:stretch}
.rcol{flex:1;display:flex;flex-direction:column;min-width:0;border-radius:6px;transition:background .12s}
.rcol:hover{background:var(--accent-softer)}
.rcol .cb{flex:1;display:flex;align-items:flex-end;justify-content:center;gap:2px;padding:0 1px}
.rcol .cb span{width:42%;max-width:20px;border-radius:5px 5px 2px 2px;min-height:2px}
.rcol .cb .a{background:color-mix(in srgb,var(--accent) 24%,#fff)}.rcol .cb .b{background:var(--accent)}
.rcol small{height:24px;line-height:24px;text-align:center;font-size:11px;color:var(--muted);white-space:nowrap;overflow:visible}
.hbar{padding:9px 0;border-top:1px solid var(--line-2)}
.hbar:first-child{border-top:0}
.hbar .t{display:flex;justify-content:space-between;gap:10px;font-size:13.5px}
.hbar .t span:first-child{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hbar .t b{font-weight:600;white-space:nowrap}
.hbar .s{font-size:12px;color:var(--muted)}
.hbar .track{height:7px;background:var(--line-2);border-radius:99px;margin-top:6px;overflow:hidden}
.hbar .track i{display:block;height:100%;border-radius:99px;background:var(--accent)}
.donut{display:flex;align-items:center;gap:22px;flex-wrap:wrap}
.donut .lg{flex:1;min-width:170px;display:flex;flex-direction:column;gap:9px}
.donut .lg div{display:flex;align-items:center;gap:9px;font-size:13.5px}
.donut .lg i{width:10px;height:10px;border-radius:3px;flex-shrink:0}
.donut .lg b{white-space:nowrap;margin-left:auto;font-weight:600}
.grid-eq{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-top:16px}
@media (max-width:1100px){.grid-eq{grid-template-columns:1fr}}
.bar-col{flex:1;display:flex;flex-direction:column;align-items:center;gap:8px;height:100%}
.bars{flex:1;width:100%;display:flex;align-items:flex-end;justify-content:center;gap:5px}
.bars span{width:38%;max-width:22px;border-radius:7px 7px 3px 3px;min-height:3px;transition:height .6s cubic-bezier(.2,.8,.2,1)}
.bars .a{background:color-mix(in srgb,var(--accent) 22%,#fff)}.bars .b{background:var(--accent)}
.bar-col small{color:var(--muted);font-size:12px}
.legend{display:flex;gap:16px;font-size:12.5px;color:var(--muted)}
.legend i{display:inline-block;width:9px;height:9px;border-radius:3px;margin-right:6px;vertical-align:0}

/* tables */
.tbl{width:100%;border-collapse:collapse}
.tbl th{text-align:left;font-size:11.5px;text-transform:uppercase;letter-spacing:.07em;color:var(--muted);font-weight:600;padding:12px 20px;border-bottom:1px solid var(--line);background:#fbfbfd}
.tbl td{padding:14px 20px;border-bottom:1px solid var(--line-2);white-space:nowrap}
.tbl tr:last-child td{border-bottom:0}
.tbl tbody tr.click{cursor:pointer;transition:background .12s}
.tbl tbody tr.click:hover{background:var(--accent-softer)}
.tbl .r{text-align:right}
.tbl .strong{font-weight:600}
.tbl-wrap{overflow-x:auto}
.toolbar{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:14px 16px;border-bottom:1px solid var(--line);flex-wrap:wrap}
.tabs{display:flex;gap:4px;background:var(--line-2);padding:4px;border-radius:11px}
.tabs button{border:0;background:transparent;padding:6px 13px;border-radius:8px;font-weight:600;font-size:13px;color:var(--muted);cursor:pointer}
.tabs button.on{background:#fff;color:var(--ink);box-shadow:0 1px 3px rgba(15,23,42,.1)}
.tabs button .n{font-size:11px;color:var(--faint);margin-left:4px}
.search{position:relative}
.search svg{position:absolute;left:11px;top:50%;transform:translateY(-50%);color:var(--faint)}
.search input{padding-left:36px !important;width:260px}

/* forms */
.f{display:flex;flex-direction:column;gap:6px}
.f label{font-size:12.5px;font-weight:600;color:var(--ink-2)}
.f label em{color:var(--red);font-style:normal}
.f .hint{font-size:12px;color:var(--muted)}
.note-bar{display:flex;align-items:center;justify-content:space-between;gap:14px;flex-wrap:wrap;border:1px solid #f3d9a4;background:#fffaf0;border-radius:14px;padding:14px 18px;margin-bottom:16px}.note-bar>div{flex:1 1 240px;min-width:0;display:grid;gap:3px}.note-bar span{font-size:13px;color:var(--ink-2)}.note-bar a:not(.btn){color:var(--accent);font-weight:600}
.note-bar.bad{border-color:#f5c2c2;background:#fff6f6}
.copy-row{display:flex;gap:8px}.copy-row .in{flex:1;min-width:0;font-size:13px;color:var(--ink-2)}.copy-row .btn{flex:none}
.link-box{display:grid;gap:10px;border:1px solid var(--line);border-radius:12px;padding:14px;background:var(--accent-softer)}.link-box span{display:block;color:var(--muted);font-size:13px;margin-top:2px}
.or{display:flex;align-items:center;gap:12px;color:var(--muted);font-size:13px}.or::before,.or::after{content:"";flex:1;height:1px;background:var(--line)}
#autoInfo .kv{gap:12px}#autoInfo .kv span:first-child{min-width:0;overflow-wrap:anywhere}#autoInfo .kv b{white-space:nowrap;font-weight:500}#autoInfo a{color:var(--ink)}#autoInfo .adv-t{margin:4px 0}
.mail-p{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px}
.mail-p button{min-height:44px;padding:8px;border:1px solid var(--line);border-radius:10px;background:var(--card);color:var(--ink);font:inherit;font-size:13.5px;font-weight:600;cursor:pointer}
@media (hover:hover){.mail-p button:hover{border-color:var(--accent)}}.mail-p button.on{border-color:var(--accent);box-shadow:inset 0 0 0 1px var(--accent);color:var(--accent)}
.mail-box{display:grid;gap:16px;padding:16px;border:1px solid var(--line);border-radius:12px}
.mail-box .hint{font-size:13px;color:var(--muted);line-height:1.5}
.mail-step{display:grid;grid-template-columns:24px minmax(0,1fr);gap:12px}.mail-step>div{display:grid;gap:8px;justify-items:start}.mail-step .row{width:100%}
.mail-step>i{width:24px;height:24px;border-radius:50%;background:var(--accent);color:#fff;font-size:12.5px;line-height:24px;font-weight:600;font-style:normal;text-align:center}
.mail-on{display:flex;align-items:center;gap:12px;flex-wrap:wrap}.mail-on>svg{color:var(--green);flex:none}.mail-on>div:nth-child(2){flex:1 1 180px;min-width:0;overflow-wrap:anywhere;font-size:14px}
.mail-act{display:flex;gap:8px;flex-wrap:wrap}
.mail-man summary{cursor:pointer;font-size:13.5px;color:var(--ink-2);padding:6px 0}.mail-man>div{display:grid;gap:14px;padding-top:10px}
@media (max-width:860px){.mail-p{grid-template-columns:repeat(2,minmax(0,1fr))}.mail-box{padding:14px}}
.in{height:40px;border:1px solid var(--line);border-radius:10px;padding:0 12px;background:#fff;outline:0;transition:.15s;width:100%}
textarea.in{height:auto;min-height:84px;padding:10px 12px;resize:vertical;line-height:1.5}
.in:focus{border-color:var(--accent);box-shadow:0 0 0 4px color-mix(in srgb,var(--accent) 14%,transparent)}
.in::placeholder{color:#a8b1c2}
.row{display:grid;gap:14px}
.c2{grid-template-columns:1fr 1fr}.c3{grid-template-columns:repeat(3,1fr)}.c4{grid-template-columns:repeat(4,1fr)}
.span2{grid-column:span 2}
.switch{position:relative;width:42px;height:24px;flex-shrink:0}
.switch input{opacity:0;width:0;height:0}
.switch span{position:absolute;inset:0;background:#d6dae3;border-radius:99px;cursor:pointer;transition:.2s}
.switch span::after{content:"";position:absolute;width:18px;height:18px;left:3px;top:3px;background:#fff;border-radius:50%;transition:.2s;box-shadow:0 1px 3px rgba(0,0,0,.2)}
.switch input:checked+span{background:var(--accent)}
.switch input:checked+span::after{transform:translateX(18px)}

/* editor */
.ed-items{width:100%;border-collapse:collapse}
.ed-items th{font-size:11.5px;text-transform:uppercase;letter-spacing:.07em;color:var(--muted);font-weight:600;text-align:left;padding:0 6px 10px}
.ed-items td{padding:6px;vertical-align:top}
.ed-items tr.item td{border-top:1px solid var(--line-2)}
.ed-items .in{height:38px}
.ed-items textarea.in{min-height:38px;height:38px;font-size:13px;color:var(--muted)}
.ed-items .amt{padding-top:15px;text-align:right;font-weight:600;white-space:nowrap}
.drag{color:var(--faint);padding-top:16px !important;font-size:12px;text-align:center;width:28px}
.totals{display:flex;flex-direction:column;gap:12px}
.totals .ln{display:flex;justify-content:space-between;align-items:center;gap:12px}
.totals .ln .ctl{display:flex;gap:6px;align-items:center}
.totals .ln .ctl .in{height:34px;width:84px;padding:0 8px}
.totals .ln .ctl select.in{width:68px}
.totals .grand{border-top:1px dashed var(--line);padding-top:14px;font-size:20px;font-weight:700;letter-spacing:-.02em}
.sticky-bar{position:sticky;bottom:0;background:rgba(245,246,250,.85);backdrop-filter:blur(10px);border-top:1px solid var(--line);margin:22px -36px -60px;padding:14px 36px;display:flex;justify-content:flex-end;gap:10px;z-index:5}

/* invoice view */
.view{display:grid;grid-template-columns:1fr 330px;gap:20px;align-items:start}
.sheet-wrap{background:#e9ebf2;border-radius:var(--r);padding:26px;overflow:hidden}
.sheet-scale{transform-origin:top left}
.sheet{width:794px;background:#fff;border-radius:6px;box-shadow:0 10px 40px rgba(15,23,42,.12);overflow:hidden}
.sheet iframe{width:794px;height:1123px;border:0;display:block}
.kv{display:flex;justify-content:space-between;padding:7px 0;font-size:13.5px}
.kv span:first-child{color:var(--muted)}
.kv b{font-weight:600}
.big-bal{font-size:28px;font-weight:700;letter-spacing:-.03em;margin:4px 0 2px}
.progress{height:7px;background:var(--line-2);border-radius:99px;overflow:hidden;margin:12px 0 6px}
.progress span{display:block;height:100%;background:var(--green);border-radius:99px}
.pay{display:flex;justify-content:space-between;align-items:center;padding:10px 0;border-top:1px solid var(--line-2);gap:8px}
.pay .pm{font-size:12px;color:var(--muted)}
.todo{cursor:pointer;border-radius:10px;margin:0 -8px;padding:10px 8px}.todo:hover{background:var(--line-2)}
.todo .tn{font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.todo .btn{flex-shrink:0}
.todo .pm span{white-space:nowrap}.todo .why.overdue{color:var(--red);font-weight:600}.todo .why.due,.todo .why.quote{color:var(--amber);font-weight:600}
.menu-wrap{position:relative}
.menu{position:absolute;right:0;top:calc(100% + 6px);background:#fff;border:1px solid var(--line);border-radius:12px;box-shadow:var(--shadow-lg);padding:6px;min-width:210px;z-index:30;display:none}
.menu.open{display:block;animation:pop .14s ease-out}
.menu button{display:flex;align-items:center;gap:10px;width:100%;border:0;background:transparent;padding:9px 11px;border-radius:8px;cursor:pointer;font-weight:500;font-size:13.5px;color:var(--ink-2);text-align:left}
.menu button:hover{background:var(--line-2)}
.menu button.danger{color:var(--red)}
.menu button.danger:hover{background:var(--red-soft)}
.menu hr{border:0;border-top:1px solid var(--line-2);margin:5px 0}

/* empty */
.empty{text-align:center;padding:56px 20px}
.empty .ill{width:64px;height:64px;border-radius:18px;background:var(--accent-soft);color:var(--accent);display:grid;place-items:center;margin:0 auto 16px}
.empty h3{font-size:16px;margin-bottom:6px}
.empty p{color:var(--muted);margin:0 auto 18px;max-width:360px;line-height:1.55}

/* modal / toast */
.overlay{position:fixed;inset:0;background:rgba(15,23,42,.38);backdrop-filter:blur(3px);display:grid;place-items:center;z-index:100;padding:20px;animation:fade .15s}
.modal{background:#fff;border-radius:18px;box-shadow:var(--shadow-lg);width:100%;max-width:480px;max-height:calc(100vh - 40px);display:flex;flex-direction:column;animation:pop .18s cubic-bezier(.2,.9,.3,1.2)}
.modal.wide{max-width:640px}
.m-head{display:flex;justify-content:space-between;align-items:center;padding:20px 22px 4px}
.m-head h3{font-size:17px}
.m-body{padding:14px 22px;overflow:auto;display:flex;flex-direction:column;gap:14px}
.m-body p{margin:0;color:var(--muted);line-height:1.55}
.m-foot{display:flex;justify-content:flex-end;gap:8px;padding:14px 22px 20px}
.toasts{position:fixed;bottom:22px;left:50%;transform:translateX(-50%);display:flex;flex-direction:column;gap:8px;z-index:200;align-items:center}
.toast{background:#0f172a;color:#fff;padding:11px 16px;border-radius:12px;font-weight:500;font-size:13.5px;box-shadow:var(--shadow-lg);display:flex;align-items:center;gap:9px;animation:up .2s ease-out}
.toast.err{background:#be123c}
@keyframes fade{from{opacity:0}}
@keyframes pop{from{opacity:0;transform:scale(.96) translateY(6px)}}
@keyframes up{from{opacity:0;transform:translateY(10px)}}
@keyframes spin{to{transform:rotate(360deg)}}
.spin{width:16px;height:16px;border:2px solid currentColor;border-right-color:transparent;border-radius:50%;animation:spin .7s linear infinite;display:inline-block}
.loading{display:grid;place-items:center;height:60vh;color:var(--muted)}

/* onboarding & lock */
.ob{min-height:100vh;background:#fff}
.ob-card{width:100%;min-height:100vh;background:#fff;display:grid;grid-template-columns:minmax(300px,30%) 1fr}
.ob-card>.ob-main{width:100%;max-width:820px;justify-self:center}
.ob-side{background:linear-gradient(160deg,var(--accent),color-mix(in srgb,var(--accent) 50%,#1e1b4b));color:#fff;padding:36px 32px;display:flex;flex-direction:column;position:relative;overflow:hidden}
.ob-side::after{content:"";position:absolute;width:340px;height:340px;border-radius:50%;background:rgba(255,255,255,.07);right:-140px;bottom:-120px}
.ob-side::before{content:"";position:absolute;width:200px;height:200px;border-radius:50%;background:rgba(255,255,255,.06);left:-80px;top:40%}
.ob-side .logo-mark{border-radius:31%;box-shadow:0 0 0 1.5px rgba(255,255,255,.4)}
.ob-steps{margin-top:44px;display:flex;flex-direction:column;gap:6px;position:relative;z-index:1}
.ob-steps div{display:flex;align-items:center;gap:12px;padding:9px 0;opacity:.6;font-weight:500;transition:.2s}
.ob-steps div.on{opacity:1;font-weight:700}
.ob-steps div.done{opacity:.9}
.ob-steps i{width:28px;height:28px;border-radius:50%;border:1.5px solid rgba(255,255,255,.5);display:grid;place-items:center;font-style:normal;font-size:12.5px;font-weight:700}
.ob-steps .on i{background:#fff;color:var(--accent);border-color:#fff}
.ob-steps .done i{background:rgba(255,255,255,.22);border-color:transparent}
.ob-side .note{margin-top:auto;font-size:12.5px;opacity:.75;line-height:1.55;position:relative;z-index:1}
.ob-main{padding:44px 56px;display:flex;flex-direction:column}
.ob-main h2{font-size:27px;font-weight:750;margin-bottom:6px}
.ob-main .lead{color:var(--muted);margin:0 0 28px;line-height:1.6;font-size:14.5px}
.ob-body{display:flex;flex-direction:column;gap:16px;flex:1}
.ob-nav{display:flex;justify-content:space-between;align-items:center;margin-top:28px;padding-top:20px;border-top:1px solid var(--line-2)}
.feat{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.feat div{border:1px solid var(--line);border-radius:14px;padding:16px}
.feat b{display:block;margin:10px 0 3px;font-size:14px}
.feat span{color:var(--muted);font-size:13px;line-height:1.5}
.feat i{width:34px;height:34px;border-radius:10px;background:var(--accent-soft);color:var(--accent);display:grid;place-items:center}
.logo-drop{display:flex;align-items:center;gap:14px}
.logo-drop .prev{width:64px;height:64px;border-radius:14px;border:1.5px dashed #cfd5e1;display:grid;place-items:center;color:var(--faint);overflow:hidden;background:#fafbfd;flex-shrink:0}
.logo-drop .prev img{width:100%;height:100%;object-fit:contain}
.opt{display:flex;align-items:center;justify-content:space-between;gap:16px;border:1px solid var(--line);border-radius:14px;padding:16px 18px}
.opt b{display:block;margin-bottom:2px}
.opt span{color:var(--muted);font-size:13px}
.done-ill{width:84px;height:84px;border-radius:26px;background:var(--green-soft);color:var(--green);display:grid;place-items:center;margin-bottom:22px}
.lock{min-height:100vh;display:grid;place-items:center;background:#fff}
.lock-card{width:100%;max-width:400px;background:#fff;padding:38px 34px;text-align:center}
.lock-card .logo-mark{margin:0 auto 18px;width:64px;height:64px}
.lock-card h2{font-size:22px;margin-bottom:4px}
.lock-card p{color:var(--muted);margin:0 0 22px}
.swatches{display:flex;gap:10px;flex-wrap:wrap}
.swatches button{width:34px;height:34px;border-radius:50%;border:3px solid #fff;box-shadow:0 0 0 1px var(--line);cursor:pointer}
.swatches button.on{box-shadow:0 0 0 2px var(--ink)}
.set-nav{display:flex;flex-direction:column;gap:2px;position:sticky;top:20px}
.set-nav a{padding:9px 12px;border-radius:9px;color:var(--muted);font-weight:500}
.set-nav a:hover{background:var(--line-2);color:var(--ink)}
.set-grid{display:grid;grid-template-columns:200px 1fr;gap:24px;align-items:start}
.set-sec{margin-bottom:18px;scroll-margin-top:20px}
.set-sec .card-b{display:flex;flex-direction:column;gap:14px}
.set-sec .desc{color:var(--muted);font-size:13px;margin-top:3px}

@media (max-width:1100px){.stats{grid-template-columns:repeat(2,1fr)}.grid2,.view{grid-template-columns:1fr}.set-grid{grid-template-columns:1fr}.set-nav{display:none}}
@media print{body *{visibility:hidden}}

.lang-pick{display:flex;gap:6px;background:var(--line-2);padding:4px;border-radius:12px;align-self:flex-start;margin:-14px 0 6px}
.lang-pick button{border:0;background:transparent;padding:7px 14px;border-radius:9px;font-weight:600;font-size:13px;color:var(--muted);cursor:pointer}
.lang-pick button.on{background:#fff;color:var(--ink);box-shadow:0 1px 3px rgba(15,23,42,.12)}
.my-badge{display:flex;width:fit-content;align-items:center;gap:6px;background:rgba(255,255,255,.16);border-radius:99px;padding:4px 11px;font-weight:700;font-size:12.5px;margin-bottom:10px;opacity:1}
/* onboarding preview */
.ob-prev{border:1px solid var(--line);border-radius:14px;padding:16px 18px;background:linear-gradient(180deg,#fff,var(--accent-softer));box-shadow:var(--shadow)}
.ob-prev .pv-top{display:flex;justify-content:space-between;gap:16px;align-items:flex-start}
.ob-prev .pv-top img{max-height:30px;max-width:110px;display:block;margin-bottom:6px;object-fit:contain}
.ob-prev .pv-top b{display:block;font-size:15px;max-width:330px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ob-prev .pv-top small{color:var(--faint);font-size:11.5px}
.ob-prev .pv-title{color:var(--accent);font-weight:800;letter-spacing:.14em;font-size:17px;text-align:right}
.ob-prev .pv-title small{display:block;color:var(--muted);letter-spacing:0;font-size:11.5px;font-weight:600;margin-top:2px}
.ob-prev .pv-lines{margin:14px 0 10px;display:flex;flex-direction:column;gap:7px}
.ob-prev .pv-lines i{display:block;height:7px;border-radius:9px;background:var(--line-2)}
.ob-prev.pv-classic{border-top:4px solid var(--accent)}
.ob-prev.pv-minimal .pv-title{color:var(--ink)}
.ob-prev.pv-minimal .pv-total{background:none;color:var(--accent);border-top:2px solid var(--accent);border-radius:0;padding:8px 2px}
.ob-prev.pv-bold{padding-top:0;overflow:hidden}
.ob-prev.pv-bold .pv-top{background:var(--accent);margin:0 -18px;padding:14px 18px}
.ob-prev.pv-bold .pv-top b,.ob-prev.pv-bold .pv-title{color:#fff}
.ob-prev.pv-bold .pv-top small,.ob-prev.pv-bold .pv-title small,.ob-prev.pv-bold .muted{color:rgba(255,255,255,.82)}
.ob-prev.pv-bold .pv-top img{background:#fff;padding:3px 5px;border-radius:5px}
.st-pick{max-width:520px;display:grid;grid-template-columns:repeat(3,1fr);gap:10px}
.st-pick button{border:1.5px solid var(--line);border-radius:12px;background:#fff;padding:8px 8px 7px;cursor:pointer;display:flex;flex-direction:column;gap:6px;font:inherit;font-size:12.5px;font-weight:600;color:var(--ink);text-align:center}
.st-pick button:hover{border-color:color-mix(in srgb,var(--accent) 45%,#fff)}
.st-pick button.on{border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-soft)}
.st-thumb{position:relative;display:block;height:62px;border-radius:7px;background:#fff;border:1px solid var(--line-2);overflow:hidden;padding:9px 8px 0}
.st-thumb i{display:block;height:4px;border-radius:3px;background:var(--line);margin-bottom:4px}
.st-thumb .h{display:flex;justify-content:space-between;align-items:center;margin-bottom:6px}
.st-thumb .h b{width:30%;height:5px;border-radius:3px;background:#94a3b8}
.st-thumb .h em{width:24%;height:6px;border-radius:3px;background:var(--accent)}
.st-thumb .p{height:10px;border-radius:4px;background:var(--accent-soft);margin-bottom:5px}
.st-thumb .t{position:absolute;right:8px;bottom:6px;width:34%;height:7px;border-radius:3px;background:var(--accent)}
.st-thumb.classic::before{content:'';position:absolute;top:0;left:0;right:0;height:3px;background:var(--accent)}
.st-thumb.minimal .h em{background:#334155}
.st-thumb.minimal .p{background:none;border-top:1px solid var(--line);border-bottom:1px solid var(--line);border-radius:0}
.st-thumb.minimal .t{background:none;border-top:2px solid var(--accent);border-radius:0;height:5px}
.st-thumb.bold .h{margin:-9px -8px 6px;padding:8px 8px 7px;background:var(--accent)}
.st-thumb.bold .h b,.st-thumb.bold .h em{background:rgba(255,255,255,.88)}
.ob-prev .pv-total{display:flex;justify-content:space-between;align-items:center;background:var(--accent);color:#fff;border-radius:9px;padding:8px 12px;font-size:13px}
.linkish{border:0;background:none;color:var(--muted);font-size:13px;display:inline-flex;align-items:center;gap:6px;cursor:pointer;padding:2px 0;align-self:flex-start}
.linkish:hover{color:var(--accent)}
/* get-started checklist */
.guide{margin-bottom:16px;overflow:hidden;border-color:color-mix(in srgb,var(--accent) 22%,#fff)}
.guide .g-head{display:flex;align-items:center;gap:18px;padding:18px 20px;background:linear-gradient(120deg,var(--accent-soft),#fff 75%)}
.guide .g-head h3{font-size:16px}
.guide .g-head .muted{font-size:13px;margin-top:2px}
.guide .g-prog{flex:1;max-width:240px;margin-left:auto;height:8px;border-radius:99px;background:#fff;box-shadow:inset 0 0 0 1px var(--line);overflow:hidden}
.guide .g-prog span{display:block;height:100%;background:var(--accent);border-radius:99px;transition:width .4s}
.guide .g-list{display:grid;grid-template-columns:1fr 1fr;gap:0 24px;padding:6px 20px 14px}
.guide .g-item{display:flex;align-items:center;gap:13px;padding:12px 0;border-top:1px solid var(--line-2)}
.guide .g-item>i{width:28px;height:28px;flex-shrink:0;border-radius:50%;display:grid;place-items:center;font-style:normal;font-weight:700;font-size:12.5px;background:var(--line-2);color:var(--muted)}
.guide .g-item.next>i{background:var(--accent);color:#fff;box-shadow:0 0 0 4px var(--accent-soft)}
.guide .g-item.done>i{background:var(--green-soft);color:var(--green)}
.guide .g-txt{flex:1;min-width:0}
.guide .g-txt b{display:block;font-size:13.5px}
.guide .g-txt span{display:block;color:var(--muted);font-size:12.5px;margin-top:1px}
.guide .g-item.done .g-txt b{color:var(--muted);text-decoration:line-through;text-decoration-color:var(--faint)}
.guide .g-item em{font-style:normal;color:var(--green);font-weight:600;font-size:12.5px}
@media(max-width:1100px){.guide .g-list{grid-template-columns:1fr}}
/* invoice view */
.nudge{border-color:color-mix(in srgb,var(--accent) 25%,#fff);background:var(--accent-softer)}
.nudge .card-b{display:flex;flex-direction:column;gap:3px;padding:14px 18px}
.nudge b{display:flex;align-items:center;gap:7px;color:var(--accent)}
.nudge span{color:var(--ink-2);font-size:13px}
.issues{margin:0;padding-left:18px;color:var(--ink-2);font-size:13px;line-height:1.7}
/* send dialog */
.send-tabs{align-self:flex-start;margin-bottom:2px}
.send-tabs button{display:inline-flex;align-items:center;gap:6px}
.send-pane{display:flex;flex-direction:column;gap:14px}
.send-pane[hidden]{display:none}
.steps2{display:flex;flex-direction:column;border:1px solid var(--line);border-radius:12px;overflow:hidden}
.steps2 .st{display:flex;align-items:center;gap:12px;padding:12px 14px}
.steps2 .st+.st{border-top:1px solid var(--line-2)}
.steps2 .st i{width:26px;height:26px;border-radius:50%;background:var(--accent-soft);color:var(--accent);display:grid;place-items:center;font-style:normal;font-weight:700;font-size:12.5px;flex-shrink:0}
.steps2 .st div{flex:1;min-width:0}

.steps2 .st b{display:block;font-size:13.5px}
.steps2 .st span{display:block;color:var(--muted);font-size:12.5px;overflow:hidden;text-overflow:ellipsis}
.em-foot{display:flex;align-items:center;justify-content:space-between;gap:14px;font-size:13px}
.em-foot .muted{display:inline-flex;align-items:center;gap:6px;flex-wrap:wrap}
/* settings */
.adv-box{border:1px dashed color-mix(in srgb,var(--accent) 30%,var(--line));background:var(--accent-softer);border-radius:12px;padding:14px 16px;display:flex;flex-direction:column;gap:12px}
.adv-box[hidden]{display:none}
.adv-t{font-size:12.5px;font-weight:700;color:var(--ink-2);display:flex;align-items:center;gap:7px;flex-wrap:wrap}
.save-row{display:flex;justify-content:flex-end;margin:-4px 0 22px}
.btn[hidden]{display:none}
/* updates */
.upd-card{display:flex;align-items:center;gap:10px;width:100%;text-align:left;border:1px solid color-mix(in srgb,var(--accent) 30%,#fff);background:var(--accent-soft);color:var(--accent);
  border-radius:12px;padding:10px 12px;margin-bottom:10px;cursor:pointer;font:inherit}
.upd-card:hover{filter:brightness(.98)}
.upd-card b{display:block;font-size:13px;color:var(--ink)}
.upd-card span{display:block;font-size:12px;color:var(--muted)}
.notes-box{white-space:pre-line;background:var(--line-2);border-radius:10px;padding:12px 14px;font-size:13px;max-height:220px;overflow:auto;color:var(--ink-2)}
/* desktop: long names are cut in the lists instead of stretching the table */
.tbl .cut{display:block;max-width:clamp(150px,15vw,280px);overflow:hidden;text-overflow:ellipsis}
@media (min-width:861px) and (max-width:1400px){.tbl th,.tbl td{padding-left:13px;padding-right:13px}}
.ml,.m-only,.tabbar,.scrim{display:none}
.pager{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:12px 16px;border-top:1px solid var(--line);font-size:13px}
.pager>div{display:flex;align-items:center;gap:8px}.pager .in{width:auto;height:32px;padding:0 8px;font-size:13px}
/* phones and narrow windows: tab bar at the bottom, the side bar becomes a drawer, tables become cards */
@media (max-width:860px){
  .app{--safe:env(safe-area-inset-bottom,0px);--tab:calc(62px + var(--safe));grid-template-columns:minmax(0,1fr)}.app.focus{--tab:0px}
  html{touch-action:pan-x pan-y}  /* no pinch zoom: it pushed the bottom bar off the screen (an iPhone ignores the viewport setting) */
  .main{overflow-x:clip}.view,.m-body,.set-grid{overflow-wrap:anywhere}
  .pager{flex-direction:column;padding:14px 12px}.pager>div{width:100%}.pager .btn{flex:1 1 0;height:42px;padding:0 6px}.pager .in{height:42px;flex:0 1 auto;min-width:0}
  .ml{display:inline}.m-only{display:inline-flex}
  .side{padding-bottom:calc(20px + env(safe-area-inset-bottom,0px));position:fixed;top:0;bottom:0;left:0;width:284px;max-width:86vw;height:auto;z-index:90;overflow-y:auto;overscroll-behavior:contain;transform:translateX(-102%);visibility:hidden;transition:transform .2s ease-out,visibility .2s}
  .app.drawer .side{transform:none;visibility:visible;box-shadow:var(--shadow-lg)}
  .app.drawer .scrim{display:block;position:fixed;inset:0;background:rgba(15,23,42,.38);z-index:80;animation:fade .15s}
  .nav a{padding:12px}.side .btn.sm{height:40px}.side .ver-link{padding:11px 7px}
  .tabbar{display:flex;position:fixed;left:0;right:0;bottom:0;height:var(--tab);padding-bottom:var(--safe);background:#fff;border-top:1px solid var(--line);z-index:40}
  .app.focus .tabbar{display:none}
  .tabbar>*{display:flex;flex:1 1 auto;flex-direction:column;align-items:center;justify-content:center;gap:4px;border:0;background:none;padding:0 2px;min-width:0;color:var(--muted);font:inherit;font-size:11px;font-weight:600;cursor:pointer;position:relative}
  .tabbar span{max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .tabbar .on{color:var(--accent)}
  .tabbar .dot::after{content:"";position:absolute;top:9px;left:calc(50% + 9px);width:8px;height:8px;border-radius:50%;background:var(--red);border:1.5px solid #fff}
  .top{padding:18px 16px 0;gap:10px}.top .btn{padding:0 12px}.top h1{font-size:22px;overflow-wrap:anywhere}.top>div:first-child{min-width:0}
  .content{padding:16px 16px calc(24px + var(--tab))}
  .stats,.c4{grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
  .grid2,.grid-eq,.view,.c2,.c3,.set-grid{grid-template-columns:minmax(0,1fr)}.span2{grid-column:1/-1}
  .f,.row>*,.grid2>*,.grid-eq>*,.view>*{min-width:0}.row>div:empty{display:none}
  .btn{height:42px}.btn.sm{height:36px}.icon-btn{width:40px;height:40px}
  .in{height:44px}input.in,select.in,textarea.in{font-size:16px}  /* under 16px an iPhone zooms the page */
  input[type=date].in,input[type=month].in{padding:0 9px;-webkit-appearance:none;appearance:none}
  textarea[name=env]{font-size:16px !important}
  .linkish{min-height:36px}.btn[data-preset]{height:36px !important}
  /* document page: buttons in full rows, "more" opens as a sheet above the tab bar */
  .actions:has(.menu-wrap){width:100%}
  .actions:has(.menu-wrap)>.btn{flex:1 1 auto}.actions:has(.menu-wrap)>.btn{padding:0 12px}
  .actions>#sendBtn,.actions>#payBtn,.actions>#convBtn,.actions:has(.menu-wrap)>.btn.primary{order:1}
  .actions .menu{position:fixed;left:12px;right:12px;top:auto;bottom:calc(var(--tab) + 12px);max-height:70vh;overflow:auto;z-index:95;padding:8px;border-radius:16px;box-shadow:0 0 0 100vmax rgba(15,23,42,.38)}
  .menu button{padding:13px 12px;font-size:15px}
  .sheet-wrap{padding:10px}
  /* numbers */
  .stat{padding:14px}.stat .k{font-size:12.5px;line-height:1.25}.stat .k i{flex-shrink:0}.stat .v{font-size:18px;overflow-wrap:anywhere}
  .card-h{padding:16px 16px 0}.card-b{padding:16px}
  .chart{gap:6px;padding:10px 0 0}.legend{flex-shrink:0}.pay .icon-btn{width:36px}
  .guide .g-item{flex-wrap:wrap}.guide .g-txt{flex:1 1 calc(100% - 60px)}.guide .g-item .btn{margin-left:41px}
  .guide .g-prog{display:none}.guide .g-head{justify-content:space-between}
  /* lists */
  .toolbar{padding:12px}.toolbar>*{width:100%}.search input{width:100%}
  .tabs{overflow-x:auto;scrollbar-width:none}.tabs button{flex:1 0 auto;padding:7px 8px;min-height:36px}.tabs button .n{display:block;margin:0;line-height:1.2}
  .rbar>*{max-width:100%}.rbar .tabs{width:100%}.rpick .in{height:42px;min-width:0;flex:0 1 auto}.rpick:has(#rFrom){flex-wrap:wrap}.rpick #rFrom,.rpick #rTo{flex:1 1 40%;width:40%;padding:0 7px}.rpick #rFrom+span{display:none}.rpick:has(#rFrom) .btn{flex:1 1 28%;padding:0 2px}
  .tbl,.tbl tbody{display:block}.tbl thead{display:none}
  .tbl tr{display:grid;gap:4px 12px;padding:13px 16px;border-bottom:1px solid var(--line-2);align-items:center}
  .tbl tbody tr:last-child{border-bottom:0}
  .tbl td{display:block;padding:0;border:0;min-width:0;overflow:hidden;text-overflow:ellipsis}
  .tbl .cut{max-width:none}
  .t-doc tr,.t-cust tr{grid-template-columns:minmax(0,1fr) auto}
  .t-doc tr{grid-template-areas:"name amt" "no st" "due bal"}
  .t-doc .c-no{grid-area:no;font-weight:500;font-size:12.5px;color:var(--ink-2)}.t-doc .c-name{grid-area:name;font-weight:600}.t-doc .c-date{display:none}
  .t-doc .c-due{grid-area:due;font-size:12.5px}.t-doc .c-due.none{display:none}.t-doc .c-amt{grid-area:amt}.t-doc .c-st{grid-area:st;text-align:right}
  .t-doc .c-bal{grid-area:bal;font-size:12.5px;color:var(--amber);font-weight:600}.t-doc .c-bal.same{display:none}
  .t-cust tr{grid-template-areas:"name out" "con con" "act act"}
  .t-cust .c-name{grid-area:name}.t-cust .c-con{grid-area:con;padding-left:48px}.t-cust .c-con>div{overflow:hidden;text-overflow:ellipsis}
  .t-cust .c-cnt{display:none}.t-cust .c-out{grid-area:out;align-self:start}.t-cust .c-act{grid-area:act}
  .t-rec tr{grid-template-columns:minmax(0,1fr) auto;grid-template-areas:"name amt" "ev st" "next act"}
  .t-rec .c-name{grid-area:name}.t-rec .c-ev{grid-area:ev;font-size:13px}.t-rec .c-next{grid-area:next;font-size:13px;align-self:center;white-space:normal}.t-rec .c-amt{grid-area:amt}.t-rec .c-st{grid-area:st;text-align:right}.t-rec .c-act{grid-area:act}
  .t-item tr{grid-template-columns:minmax(0,1fr) auto;grid-template-areas:"name price" "unit act"}
  .t-item .c-name{grid-area:name;white-space:normal;overflow-wrap:anywhere}.t-item .c-unit{grid-area:unit}.t-item .c-price{grid-area:price;align-self:start}.t-item .c-act{grid-area:act}
  /* invoice editor */
  .ed-items,.ed-items tbody{display:block}.ed-items thead{display:none}
  .ed-items tr.item{display:grid;grid-template-columns:84px minmax(0,1fr) minmax(88px,auto);grid-template-areas:"n n del" "d d d" "q p a";gap:8px 10px;padding:10px 0 16px;border-top:1px solid var(--line-2)}
  .ed-items tr.item:first-child{border-top:0;padding-top:0}
  .ed-items tr.item td{display:block;padding:0 !important;border:0;width:auto;min-width:0}
  .ed-items .drag{grid-area:n;text-align:left;align-self:center;font-weight:700}.ed-items .c-d{grid-area:d}.ed-items .c-q{grid-area:q}.ed-items .c-p{grid-area:p}
  .ed-items .amt{grid-area:a;text-align:right}.ed-items .amt b{display:block;line-height:44px}.ed-items .c-x{grid-area:del;text-align:right}
  .ed-items .ml{display:block;font-size:12px;font-weight:600;color:var(--muted);margin-bottom:4px}
  .ed-items .in,.ed-items textarea.in{height:44px;font-size:16px}
  .totals .ln .ctl .in{height:42px}.totals .ln{flex-wrap:wrap}.totals .ln>:last-child{margin-left:auto}
  .sticky-bar{bottom:var(--tab);margin:20px -16px calc(-24px);padding:10px 12px calc(10px + var(--safe));gap:8px}
  .sticky-bar .btn{flex:1 1 0;white-space:normal;line-height:1.2;padding:0 8px;height:46px}.sticky-bar .btn.primary{flex-grow:1.5}
  .sticky-bar .cancel{flex:0 0 44px;padding:0}.sticky-bar .cancel span{display:none}
  /* windows */
  .overlay{padding:12px;grid-template-columns:minmax(0,1fr)}.modal{justify-self:center;max-height:calc(100vh - 24px);max-height:calc(100dvh - 24px)}
  .m-head{padding:14px 12px 2px 18px}.m-body{padding:12px 18px;overscroll-behavior:contain}.m-body>*{min-width:0;max-width:100%}.m-foot{padding:12px 18px 16px;flex-wrap:wrap}
  .em-foot{flex-direction:column;align-items:stretch}.em-foot>span:last-child{flex-wrap:wrap}.em-foot>span:last-child .btn{flex:1 1 auto}
  .toasts{bottom:calc(76px + env(safe-area-inset-bottom));width:max-content;max-width:calc(100vw - 24px)}
  .ob-card{grid-template-columns:minmax(0,1fr)}.ob-side{display:none}.ob-main{padding:26px 18px}.ob-main .c2{gap:14px}.ob-nav{flex-wrap:wrap;gap:10px}.ob-nav .btn{flex:1 1 auto}
}
@media (max-width:375px){.pager .btn span{display:none}.pager .in{flex:2 1 auto}}
@media (max-width:350px){.stat{padding:12px}.stat .v{font-size:16px}.c4{grid-template-columns:minmax(0,1fr)}.ed-items tr.item{grid-template-columns:92px minmax(0,1fr);grid-template-areas:"n del" "d d" "q p" "a a"}.ed-items .amt b{line-height:1.4}.ed-items .amt .ml{display:none}}
</style></head>
<body><div id="root"><div class="loading"><span class="spin"></span></div></div><div class="toasts" id="toasts"></div>
<script>
'use strict';
const ICONS={
 repeat:'<path d="m17 2 4 4-4 4"/><path d="M3 11v-1a4 4 0 0 1 4-4h14"/><path d="m7 22-4-4 4-4"/><path d="M21 13v1a4 4 0 0 1-4 4H3"/>',
 link:'<path d="M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.700 1.700"/><path d="M14 11a5 5 0 0 0-7.500-.5l-3 3a5 5 0 0 0 7 7l1.700-1.700"/>',
 quote:'<rect x="8" y="2" width="8" height="4" rx="1"/><path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/><path d="M9 12h6"/><path d="M9 16h4"/>',
 github:'<path d="M15 22v-4a4.8 4.8 0 0 0-1-3.5c3 0 6-2 6-5.5.08-1.25-.27-2.48-1-3.5.28-1.15.28-2.35 0-3.5 0 0-1 0-3 1.5-2.64-.5-5.36-.5-8 0C6 2 5 2 5 2c-.3 1.15-.3 2.35 0 3.5A5.4 5.4 0 0 0 4 9c0 3.5 3 5.5 6 5.5-.39.49-.68 1.05-.85 1.65-.17.6-.22 1.23-.15 1.85v4"/><path d="M9 18c-4.51 2-5-2-7-2"/>',
 dash:'<rect x="3" y="3" width="7" height="9" rx="1.5"/><rect x="14" y="3" width="7" height="5" rx="1.5"/><rect x="14" y="12" width="7" height="9" rx="1.5"/><rect x="3" y="16" width="7" height="5" rx="1.5"/>',
 file:'<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/><path d="M16 13H8"/><path d="M16 17H8"/><path d="M10 9H8"/>',
 users:'<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>',
 box:'<path d="m7.5 4.27 9 5.15"/><path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z"/><path d="m3.3 7 8.7 5 8.7-5"/><path d="M12 22V12"/>',
 gear:'<path d="M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3M1 14h6M9 8h6M17 16h6"/>',
 plus:'<path d="M12 5v14M5 12h14"/>',
 updown:'<path d="m7 15 5 5 5-5M7 9l5-5 5 5"/>',
 org:'<rect x="4" y="3" width="16" height="18" rx="2"/><path d="M9 7h1M14 7h1M9 11h1M14 11h1M9 15h1M14 15h1M10 21v-3h4v3"/>',
 search:'<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>',
 trash:'<path d="M3 6h18M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>',
 edit:'<path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z"/>',
 download:'<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="m7 10 5 5 5-5"/><path d="M12 15V3"/>',
 printer:'<path d="M6 9V2h12v7"/><path d="M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"/><rect x="6" y="14" width="12" height="8"/>',
 copy:'<rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>',
 check:'<path d="M20 6 9 17l-5-5"/>',
 x:'<path d="M18 6 6 18M6 6l12 12"/>',
 lock:'<rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/>',
 send:'<path d="m22 2-7 20-4-9-9-4Z"/><path d="M22 2 11 13"/>',
 wallet:'<path d="M21 12V7H5a2 2 0 0 1 0-4h14v4"/><path d="M3 5v14a2 2 0 0 0 2 2h16v-5"/><path d="M18 12a2 2 0 0 0 0 4h4v-4Z"/>',
 back:'<path d="m15 18-6-6 6-6"/>',
 right:'<path d="m9 18 6-6-6-6"/>',
 power:'<path d="M12 2v10"/><path d="M18.4 6.6a9 9 0 1 1-12.77.04"/>',
 alert:'<circle cx="12" cy="12" r="10"/><path d="M12 8v4M12 16h.01"/>',
 trend:'<path d="m22 7-8.5 8.5-5-5L2 17"/><path d="M16 7h6v6"/>',
 clock:'<circle cx="12" cy="12" r="10"/><path d="M12 6v6l4 2"/>',
 db:'<ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5v14a9 3 0 0 0 18 0V5"/><path d="M3 12a9 3 0 0 0 18 0"/>',
 more:'<circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/><circle cx="5" cy="12" r="1"/>',
 ban:'<circle cx="12" cy="12" r="10"/><path d="m4.9 4.9 14.2 14.2"/>',
 undo:'<path d="M3 7v6h6"/><path d="M21 17a9 9 0 0 0-15-6.7L3 13"/>',
 image:'<rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.1-3.1a2 2 0 0 0-2.8 0L6 21"/>',
 spark:'<path d="M12 3l1.9 5.8L20 10l-6.1 1.2L12 17l-1.9-5.8L4 10l6.1-1.2z"/>',
 shield:'<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>',
 chart:'<path d="M3 3v18h18"/><path d="M18 17V9"/><path d="M13 17V5"/><path d="M8 17v-3"/>',
 chat:'<path d="M7.9 20A9 9 0 1 0 4 16.1L2 22Z"/>',
 mail:'<rect x="2" y="4" width="20" height="16" rx="2"/><path d="m22 7-8.97 5.7a1.94 1.94 0 0 1-2.06 0L2 7"/>',
 refresh:'<path d="M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16"/><path d="M16 16h5v5"/>',
 help:'<circle cx="12" cy="12" r="10"/><path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3"/><path d="M12 17h.01"/>',
 sheet:'<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 9h18M3 15h18M9 3v18"/>',
 cal:'<rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/>',
};
// Eazy Invoice logo (vector, same as eazy-invoice-logo.svg)
const LOGO='<svg viewBox="0 0 100 100" aria-label="Eazy Invoice"><rect width="100" height="100" rx="31" fill="#025a5d"/><path fill="#fff" d="M24 26H73.6V34.3H81.8L63 62.9H82V72.1H46.4L70 34.3H26.6V44.5H47.5V52.5H26.6V62.9H48.4L43.1 72.1H24A6 6 0 0 1 18 66.1V32A6 6 0 0 1 24 26Z"/><path fill="#6fecb0" d="M73.6 26L81.8 34.3H73.6Z"/></svg>';
const ic=(n,s=18)=>`<svg width="${s}" height="${s}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${ICONS[n]||''}</svg>`;
const $=(s,r=document)=>r.querySelector(s);
const $$=(s,r=document)=>[...r.querySelectorAll(s)];
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let S={};
// The same page runs in the web version (web/): there the server is a PHP script reached as ?r=/api/…, and it sets EZ_WEB.
const WEB=!!window.EZ_WEB;
const U=p=>WEB?'?r='+p.replace('?','&'):p;
/* ------------------------------------------------------------------ connect e-mail */
// key: name, page where the app password is made, the way to it on that page, note
const MAILP={
 zoho:['Zoho Mail','https://accounts.zoho.com/home#security/app_password','Security → App Passwords → Generate New Password','Zoho’s free plan may not let other apps send e-mail. Paid plans can.'],
 gmail:['Gmail','https://myaccount.google.com/apppasswords','Type a name, then press Create','Turn on 2-Step Verification in your Google account first, otherwise this page is not available.'],
 microsoft:['Microsoft 365','','','For work addresses. Your Microsoft 365 admin must have Authenticated SMTP turned on. Personal Outlook and Hotmail addresses no longer work.'],
 yahoo:['Yahoo','https://login.yahoo.com/account/security','Generate app password',''],
 icloud:['iCloud','https://account.apple.com/account/manage','Sign-In and Security → App-Specific Passwords','Turn on two-factor authentication for your Apple Account first.'],
 hostinger:['Hostinger','','',''],
 titan:['Titan','','',''],
 own:['My own hosting','','','For e-mail that came with your website, such as cPanel. The mail server is found from your address.'],
};
let mailPick='';
function mailCard(){
  const on=S.smtp_host&&S.has_smtp_pass,k=mailPick,p=MAILP[k];
  return `<div class="card set-sec" id="mail"><div class="card-h"><div><h3>E-mail sending <span class="muted" style="font-weight:400;font-size:13px">— optional</span></h3><div class="desc">Send invoices and receipts straight from Eazy Invoice, with the PDF attached. Without this, your e-mail app opens instead.</div></div>${on?'<span class="chip s-paid">Ready</span>':'<span class="chip s-draft">Off</span>'}</div><div class="card-b">
   ${on?`<div class="mail-on">${ic('check',18)}<div><b data-raw>${esc(S.smtp_user)}</b><div class="muted">Connected</div></div><div class="mail-act"><button type="button" class="btn sm" data-mailtest>${ic('send',15)} Send a test e-mail</button><button type="button" class="btn sm ghost danger" id="smtpClear">Disconnect</button></div></div>`:''}
   <div class="f"><label>${on?'Connect another address':'Where is your e-mail?'}</label><div class="mail-p">${Object.keys(MAILP).map(x=>`<button type="button" data-mailp="${x}" class="${x===k?'on':''}" aria-pressed="${x===k}">${MAILP[x][0]}</button>`).join('')}</div></div>
   ${p?`<div class="mail-box">
     ${p[3]?`<div class="hint">${p[3]}</div>`:''}
     ${p[1]?`<div class="mail-step"><i>1</i><div><b>Make an app password</b><div class="hint">${p[2]}</div><button type="button" class="btn sm" id="mailPage">${ic('lock',15)} Open the page</button></div></div>`:''}
     <div class="mail-step"><i>${p[1]?2:1}</i><div><b>${p[1]?'Paste it here':'Sign in with your mailbox'}</b>
       <div class="row c2"><div class="f"><label>Your e-mail address</label><input class="in" id="mailUser" type="email" autocomplete="off" autocapitalize="off" value="${esc(S.smtp_user||S.company_email||'')}" placeholder="you@yourcompany.com"></div>
       <div class="f"><label>${p[1]?'App password':'E-mail password'}</label><input class="in" id="mailPass" type="password" autocomplete="new-password"></div></div></div></div>
     <div class="mail-step"><i>${p[1]?3:2}</i><div><button type="button" class="btn primary" id="mailGo">${ic('send',15)} Connect and send a test</button><div class="hint">The right server is found for you. A test e-mail goes to your own address, and nothing is saved unless it works.</div></div></div>
   </div>`:''}
   <details class="mail-man"><summary>Manual settings</summary><div>
     <div class="row c2">${field('Mail server (SMTP)','smtp_host',S.smtp_host,{ph:'smtp.example.com'})}${field('Port','smtp_port',S.smtp_port,{type:'number',hint:'587 (most) or 465'})}
     ${field('Your e-mail address','smtp_user',S.smtp_user,{type:'email',ph:'you@yourcompany.com'})}${field('Password','smtp_pass','',{type:'password',ph:S.has_smtp_pass?'•••••••• (saved — leave empty to keep)':'',attrs:'autocomplete="new-password"'})}</div>
     <div><button type="button" class="btn" data-mailtest>${ic('send',15)} Save and send a test</button></div></div></details>
   <div class="row c2">${field('Sender name','smtp_from_name',S.smtp_from_name,{ph:S.company_name,hint:'The name your customers see.'})}</div>
  </div></div>`;
}
function bindMail(saveAll){
  const box=$('#mail');
  const again=()=>{const t=document.createElement('template');const n=$('[name=smtp_from_name]').value;t.innerHTML=mailCard();$('#mail').replaceWith(t.content.firstElementChild);$('[name=smtp_from_name]').value=n;bindMail(saveAll)};
  const busy=async(b,txt,fn)=>{const o=b.innerHTML;b.disabled=true;b.innerHTML='<span class="spin"></span> '+txt;try{await fn()}catch(e){fail(e)}finally{b.disabled=false;b.innerHTML=o}};
  $$('[data-mailp]',box).forEach(b=>b.onclick=()=>{const u=$('#mailUser'),v=u&&u.value;mailPick=b.dataset.mailp;again();if(v)$('#mailUser').value=v});
  const pg=$('#mailPage');if(pg)pg.onclick=()=>openUrl(MAILP[mailPick][1]).catch(fail);
  const go=$('#mailGo');
  if(go){go.onclick=()=>busy(go,'Connecting…',async()=>{
      const email=$('#mailUser').value.trim();
      S=await api('POST','/api/email/connect',{provider:mailPick,email,password:$('#mailPass').value,from_name:$('[name=smtp_from_name]').value});
      mailPick='';again();toast('Connected. Test e-mail sent to '+email)});
    $('#mailPass').onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();go.click()}}}
  $$('[data-mailtest]',box).forEach(b=>b.onclick=()=>busy(b,'Sending…',async()=>{
    await saveAll();const to=S.smtp_user||S.company_email;await api('POST','/api/email/test',{to});again();toast('Test e-mail sent to '+to)}));
  const sc=$('#smtpClear');if(sc)sc.onclick=async()=>{try{S=await api('PUT','/api/settings',{clear_smtp_pass:true});again();toast('E-mail disconnected')}catch(e){fail(e)}};
}
async function openUrl(url){  // the desktop app asks Windows to open it; in the web version the browser does
  if(!WEB)return api('POST','/api/open-url',{url});
  if(url.startsWith('mailto:'))location.href=url;else window.open(url,'_blank','noopener');
}

/* ------------------------------------------------------------------ languages */
// Screens are written in English. For Bahasa Melayu and 中文 every text that appears on screen is looked up in
// the tables at the end of this script (exact text first, then the patterns), so the page code stays plain English.
let LANG='en';
const LANGS=[['en','English'],['ms','Bahasa Melayu'],['zh','中文']];
const TR={ms:{},zh:{}},TRX={ms:[],zh:[]};
function tr(txt){
  if(LANG==='en'||!txt)return txt;
  const k=txt.trim();if(!k||!/[A-Za-z]/.test(k))return txt;
  const d=TR[LANG];let v=d[k];
  if(v===undefined){for(const [rx,rep] of TRX[LANG]){if(rx.test(k)){v=k.replace(rx,rep);break}}}
  return v===undefined?txt:txt.replace(k,v);
}
const T=tr;  // for strings built in code (toasts, errors)
const TR_SKIP='script,style,textarea,[data-raw]';
function trNode(n){
  if(n.nodeType===3){const p=n.parentElement;if(p&&!p.closest(TR_SKIP)){const v=tr(n.nodeValue);if(v!==n.nodeValue)n.nodeValue=v}return}
  if(n.nodeType!==1||n.closest(TR_SKIP))return;
  const w=document.createTreeWalker(n,NodeFilter.SHOW_TEXT);let t;
  while((t=w.nextNode())){const p=t.parentElement;if(p&&!p.closest(TR_SKIP)){const v=tr(t.nodeValue);if(v!==t.nodeValue)t.nodeValue=v}}
  [n,...n.querySelectorAll('[placeholder],[title]')].forEach(e=>{['placeholder','title'].forEach(a=>{const o=e.getAttribute&&e.getAttribute(a);if(o){const v=tr(o);if(v!==o)e.setAttribute(a,v)}})});
}
new MutationObserver(ms=>{if(LANG==='en')return;for(const m of ms){if(m.type==='characterData')trNode(m.target);else m.addedNodes.forEach(trNode)}})
  .observe(document.documentElement,{childList:true,subtree:true,characterData:true});
function setLang(l){LANG=['ms','zh'].includes(l)?l:'en';document.documentElement.lang=LANG==='zh'?'zh-Hans':LANG;if(LANG!=='en')trNode(document.body)}

class Locked extends Error{}
async function api(method,url,body){
  let r;
  try{ r=await fetch(U(url),{method:WEB&&method!=='GET'?'POST':method,headers:{'Content-Type':'application/json','X-Eazy':'1',...(WEB?{'X-Eazy-Method':method}:{})},body:body!==undefined?JSON.stringify(body):undefined}); }
  catch(e){ if(WEB)throw new Error('Cannot reach the server. Check your internet connection and try again.');showStopped(); throw new Error('Eazy Invoice is not running.'); }
  const isJson=(r.headers.get('content-type')||'').includes('json');
  const d=isJson?await r.json():null;
  if(r.status===401 && url!=='/api/login'){ renderLock(); throw new Locked('Locked'); }
  if(!r.ok) throw new Error((d&&d.error)||'Something went wrong.');
  return d;
}
const money=(c)=>{const n=(Number(c)||0)/100;return (n<0?'-':'')+(S.currency_symbol||'')+' '+Math.abs(n).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2})};
const toCents=v=>Math.round((parseFloat(String(v??'').replace(/,/g,''))||0)*100);
const fromCents=c=>((Number(c)||0)/100).toFixed(2);
const MONTHS='Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split(' ');
const MONTHS_MS='Jan Feb Mac Apr Mei Jun Jul Ogo Sep Okt Nov Dis'.split(' ');
const fmtDate=d=>{if(!d)return '—';const p=d.split('-');if(LANG==='zh')return `${p[0]}年${+p[1]}月${+p[2]}日`;return `${+p[2]} ${(LANG==='ms'?MONTHS_MS:MONTHS)[+p[1]-1]} ${p[0]}`};
const iso=d=>d.getFullYear()+'-'+String(d.getMonth()+1).padStart(2,'0')+'-'+String(d.getDate()).padStart(2,'0');
const today=()=>iso(new Date());
const addDays=(s,n)=>{const d=new Date(s+'T00:00:00');d.setDate(d.getDate()+(+n||0));return iso(d)};
const daysBetween=(a,b)=>Math.round((new Date(b+'T00:00:00')-new Date(a+'T00:00:00'))/864e5);
const LABEL={draft:'Draft',sent:'Sent',partial:'Partially paid',paid:'Paid',overdue:'Overdue',void:'Void',accepted:'Accepted',declined:'Declined',expired:'Expired',invoiced:'Invoiced'};
const chip=s=>`<span class="chip s-${s}">${LABEL[s]||s}</span>`;
const initials=s=>(s||'?').trim().split(/\s+/).slice(0,2).map(w=>w[0]).join('').toUpperCase();

function toast(msg,type){
  const el=document.createElement('div');el.className='toast '+(type||'');
  el.innerHTML=(type==='err'?ic('alert',16):ic('check',16))+'<span>'+esc(msg)+'</span>';
  $('#toasts').appendChild(el);setTimeout(()=>{el.style.transition='.3s';el.style.opacity=0;setTimeout(()=>el.remove(),300)},type==='err'?4200:2600);
  return el;
}
function fail(e){ if(!(e instanceof Locked)) toast(e.message,'err'); }

function field(label,name,value,opts={}){
  const {type='text',req,hint,ph='',cls='',attrs='',options}=opts;
  let input;
  if(type==='textarea') input=`<textarea class="in" name="${name}" placeholder="${esc(ph)}" ${attrs}>${esc(value)}</textarea>`;
  else if(type==='select') input=`<select class="in" name="${name}" ${attrs}>${options.map(o=>`<option value="${esc(o[0])}" ${String(o[0])===String(value)?'selected':''}>${esc(o[1])}</option>`).join('')}</select>`;
  else input=`<input class="in" type="${type}" name="${name}" value="${esc(value)}" placeholder="${esc(ph)}" ${attrs}>`;
  return `<div class="f ${cls}"><label>${esc(label)}${req?' <em>*</em>':''}</label>${input}${hint?`<div class="hint">${hint}</div>`:''}</div>`;
}
// PDF file name = invoice number (only characters Windows forbids are replaced)
const pdfName=n=>((n||'').replace(/[\\/:*?"<>|\x00-\x1f]+/g,'-').replace(/^[ .]+|[ .]+$/g,'')||'invoice')+'.pdf';
// Textarea with a "Save as default" link that stores the text as the preset for new invoices
function presetField(label,name,settingKey,value,ph){
  return `<div class="f"><div style="display:flex;justify-content:space-between;align-items:center;gap:8px"><label>${esc(label)}</label>
    <button type="button" class="btn sm ghost" data-preset="${name}" data-key="${settingKey}" style="height:26px;padding:0 8px;font-size:12px;color:var(--accent)">${ic('check',13)} Save as default</button></div>
    <textarea class="in" name="${name}" placeholder="${esc(ph)}">${esc(value)}</textarea></div>`;
}
document.addEventListener('click',async e=>{
  const b=e.target.closest('[data-preset]');if(!b)return;
  const v=$(`[name="${b.dataset.preset}"]`).value;
  try{S=await api('PUT','/api/settings',{[b.dataset.key]:v});toast('Saved as default for new invoices')}catch(err){fail(err)}
});
function formData(el){const o={};$$('[name]',el).forEach(i=>{o[i.name]=i.type==='checkbox'?i.checked:i.value});return o}

function modal({title,body,ok='Save',onOk,wide,danger,cancel='Cancel'}){
  const el=document.createElement('div');el.className='overlay';
  el.innerHTML=`<div class="modal ${wide?'wide':''}"><div class="m-head"><h3>${esc(title)}</h3><button class="icon-btn" data-x>${ic('x')}</button></div>
   <div class="m-body">${body}</div><div class="m-foot">${cancel?`<button class="btn ghost" data-x>${cancel}</button>`:''}<button class="btn ${danger?'danger':'primary'}" data-ok>${ok}</button></div></div>`;
  document.body.appendChild(el);
  const close=()=>{el.remove();document.removeEventListener('keydown',onKey)};
  const onKey=e=>{if(e.key==='Escape')close();if(e.key==='Enter'&&e.target.tagName==='INPUT'){e.preventDefault();okBtn.click()}};
  document.addEventListener('keydown',onKey);
  $$('[data-x]',el).forEach(b=>b.onclick=close);
  el.addEventListener('mousedown',e=>{if(e.target===el)close()});
  const okBtn=$('[data-ok]',el);
  okBtn.onclick=async()=>{okBtn.disabled=true;try{if(await onOk(el)!==false)close()}catch(e){fail(e)}finally{okBtn.disabled=false}};
  setTimeout(()=>{const f=$('input:not([type=hidden]),select,textarea',el);f&&f.focus()},60);
  return el;
}
function confirmBox(title,msg,ok='Delete',danger=true){
  return new Promise(res=>{const el=modal({title,body:`<p>${msg}</p>`,ok,danger,onOk:()=>{res(true)}});
    $$('[data-x]',el).forEach(b=>b.addEventListener('click',()=>res(false)));});
}
function emptyState(icon,title,text,btn){return `<div class="empty"><div class="ill">${ic(icon,28)}</div><h3>${title}</h3><p>${text}</p>${btn||''}</div>`}

function applyAccent(c){document.documentElement.style.setProperty('--accent',c||S.accent||'#035e57')}
let stoppedShown=false;
function showStopped(){
  if(stoppedShown)return;stoppedShown=true;
  const el=document.createElement('div');el.className='overlay';
  el.innerHTML=`<div class="modal"><div class="m-head"><h3>Eazy Invoice has stopped</h3></div><div class="m-body"><p>The app is no longer running, so changes can't be saved. Open <b>Eazy Invoice</b> again, then reload this window.</p></div>
  <div class="m-foot"><button class="btn primary" onclick="location.reload()">Reload</button></div></div>`;
  document.body.appendChild(el);
}
if(!WEB){
  setInterval(()=>fetch('/api/ping').catch(()=>showStopped()),30000);
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)fetch('/api/ping').catch(()=>showStopped())});
  fetch('/api/ping').catch(()=>{});
}

/* ------------------------------------------------------------------ boot / shell */
async function boot(){
  try{
    const st=await fetch(U('/api/status')).then(r=>r.json());
    applyAccent(st.accent);
    if(st.onboarded||WEB)setLang(st.lang);
    if(WEB&&st.locked)return renderLogin(st);
    if(!st.onboarded) return renderOnboarding(st);
    if(st.locked) return renderLock(st);
    S=await api('GET','/api/settings');applyAccent();
    renderShell();route();
    if(st.migrated)setTimeout(()=>toast('Welcome to Eazy Invoice! Your Tommy Invoice data was moved over automatically.'),600);
    if(st.updated)setTimeout(()=>toast(`Updated to Eazy Invoice ${st.version}`),600);
    setTimeout(autoUpdateCheck,1500);
    if(WEB)setTimeout(askJobs,3000);
  }catch(e){ if(!(e instanceof Locked)) $('#root').innerHTML=`<div class="loading">${esc(e.message)}</div>`; }
}
const drawer=on=>{const a=$('.app');if(a)a.classList.toggle('drawer',on)};  // phones: the side bar slides in
document.addEventListener('keydown',e=>{if(e.key==='Escape')drawer(false)});
function renderShell(){
  const nav=[['dashboard','dash','Dashboard'],['invoices','file','Invoices'],['quotes','quote','Quotations'],['customers','users','Customers'],['recurring','repeat','Recurring'],['items','box','Items'],['reports','chart','Reports']];
  $('#root').innerHTML=`<div class="app">
  <div class="scrim" id="scrim"></div>
  <aside class="side" id="side">
    <div class="logo"><div class="logo-mark">${LOGO}</div><div><b>Eazy Invoice</b><small><a href="mailto:support@eazy.my" class="made-by" data-raw title="E-mail support@eazy.my">Made by eazy.my</a></small></div></div>
    <nav class="nav">${nav.map(n=>`<a href="#/${n[0]}" data-nav="${n[0]}">${ic(n[1])}<span>${n[2]}</span></a>`).join('')}
      <div class="sec">Workspace</div><a href="#/settings" data-nav="settings">${ic('gear')}<span>Settings</span></a></nav>
    <div class="side-foot">
      <div class="menu-wrap"><button class="biz" id="bizBtn" title="Switch company">${coAvatar(S)}
        <div style="min-width:0;flex:1"><div class="nm" data-raw>${esc(S.company_name||'My business')}</div><div class="sub">${esc(S.currency)} · ${esc(S.currency_symbol)}</div></div>${ic('updown',15)}</button>
        <div class="menu co-menu" id="coMenu"></div></div>
      <div class="side-actions">
        ${S.has_password&&!WEB?`<button class="btn sm ghost" id="lockBtn" title="Lock">${ic('lock',15)} Lock</button>`:''}
        <button class="btn sm ghost" id="quitBtn" title="${WEB?'Log out':'Quit'}">${ic('power',15)} ${WEB?'Log out':'Quit'}</button>
      </div>
      <button class="ver-link" id="fbBtn" title="Report a problem or suggest an idea">${ic('chat',13)}<span>Feedback</span></button>
      <button class="ver-link" id="verBtn">${ic('refresh',13)}<span>v${esc(S.version)} · Check for updates</span></button>
    </div>
  </aside>
  <main class="main" id="main"></main>
  <nav class="tabbar">${nav.slice(0,4).map(n=>`<a href="#/${n[0]}" data-nav="${n[0]}">${ic(n[1],21)}<span>${n[2]}</span></a>`).join('')}<button id="tabMore">${ic('more',21)}<span>More</span></button></nav></div>`;
  $('#tabMore').onclick=()=>drawer(!$('.app').classList.contains('drawer'));$('#scrim').onclick=()=>drawer(false);
  $('#side').addEventListener('click',e=>{if(e.target.closest('a,.ver-link,.upd-card,#quitBtn,[data-manage]'))drawer(false)});
  showUpdBadge();
  $('#bizBtn').onclick=e=>{e.stopPropagation();openCoMenu()};
  $('#verBtn').onclick=e=>checkUpdatesNow(e.currentTarget);
  $('#fbBtn').onclick=feedbackModal;
  const lb=$('#lockBtn');if(lb)lb.onclick=async()=>{await api('POST','/api/logout');renderLock()};
  $('#quitBtn').onclick=async()=>{
    if(WEB)return logOut();
    if(!await confirmBox('Quit Eazy Invoice?','The app will stop running. Your data is already saved. Open Eazy Invoice again whenever you need it.','Quit',false))return;
    stoppedShown=true;let r={};try{r=await api('POST','/api/shutdown')}catch(e){}
    if(r.native)return;  // the native window closes by itself
    $('#root').innerHTML=`<div class="lock"><div class="lock-card"><div class="logo-mark">${LOGO}</div><h2>See you next time</h2><p>Eazy Invoice has stopped. You can close this window.</p></div></div>`;
    setTimeout(()=>window.close(),600);
  };
}
/* ------------------------------------------------------------------ companies */
// Each company is its own data file (own invoices, customers, numbering, settings, password).
const coAvatar=c=>{const logo=c.logo,name=c.company_name??c.name;return logo?`<div class="av"><img src="${esc(logo)}"></div>`:`<div class="av">${esc(initials(name))}</div>`};
async function openCoMenu(){
  const m=$('#coMenu');if(m.classList.contains('open')){m.classList.remove('open');return}
  let d;try{d=await api('GET','/api/companies')}catch(e){return fail(e)}
  m.innerHTML=`<div class="co-h">Your companies</div>${d.companies.filter(c=>c.onboarded||c.active).map(c=>`<button data-co="${c.id}" class="${c.active?'on':''}">${coAvatar(c)}
      <span class="co-n"><b data-raw>${esc(c.name||'New company')}</b><small>${esc(c.currency||'')}${c.has_password?' · '+ic('lock',11):''}</small></span>${c.active?ic('check',15):''}</button>`).join('')}
    <hr><button data-add>${ic('plus',15)} Add a company</button><button data-manage>${ic('gear',15)} Manage companies</button>`;
  m.classList.add('open');
  $$('[data-co]',m).forEach(b=>b.onclick=()=>{m.classList.remove('open');if(!b.classList.contains('on'))switchCompany(b.dataset.co)});
  $('[data-add]',m).onclick=()=>{m.classList.remove('open');addCompany()};
  $('[data-manage]',m).onclick=()=>{m.classList.remove('open');location.hash='#/settings?sec=cos'};
}
async function switchCompany(id){
  try{await api('POST','/api/companies/switch',{id})}catch(e){return fail(e)}
  updPopped=updInfo?updInfo.latest:'';  // already offered in this run
  history.replaceState(null,'','#/dashboard');await boot();
  if($('#main')&&S&&S.company_name)toast(`Switched to ${S.company_name}`);  // not on the lock screen
}
async function addCompany(){
  try{const r=await api('POST','/api/companies');sessionStorage.setItem('ezPrevCo',r.previous)}catch(e){return fail(e)}
  history.replaceState(null,'','#/dashboard');boot();
}
async function deleteCompany(c,count){
  const extra=c.active?(count>1?'<br><br>This is the company you are using. Eazy Invoice opens your other company first.':'<br><br>This is your only company. Eazy Invoice then starts with the set-up screen.'):'';
  if(!await confirmBox('Delete this company?',`<b data-raw>${esc(c.name)}</b><br>All its invoices, customers, items and settings will be removed from Eazy Invoice. A copy of the data file is kept in the deleted-companies folder.${extra}`,'Continue'))return;
  const el=modal({title:'Type the company name to delete',ok:`${ic('trash',15)} Delete company`,danger:true,body:`
    <p style="margin-top:0">To confirm, type the company name below:<br><b data-raw class="co-name-show">${esc(c.name)}</b></p>
    ${field('Company name','name','',{attrs:'autocomplete="off" spellcheck="false"'})}
    ${c.has_password?field("That company's password",'password','',{type:'password',hint:'This company is protected by a password.'}):''}`,
    onOk:async el=>{const f=formData(el);
      if((f.name||'').trim()!==c.name.trim())throw new Error('The company name does not match. Type it exactly as shown.');
      const r=await api('POST',`/api/companies/${c.id}/delete`,{name:f.name,password:f.password||''});
      toast(`${c.name} deleted`);
      if(r.was_open){history.replaceState(null,'','#/dashboard');boot()}else route()}});
  const ok=$('[data-ok]',el),inp=$('[name=name]',el);ok.disabled=true;
  inp.oninput=()=>{ok.disabled=inp.value.trim()!==c.name.trim()};
}
async function makeShortcut(id,btn){
  if(btn)btn.disabled=true;
  try{await api('POST','/api/shortcut',{company:id});toast('Shortcut added to the desktop');
    if(btn){btn.innerHTML=`${ic('check',14)} On the desktop`}}catch(e){fail(e);if(btn)btn.disabled=false}
}
async function resetApp(){
  if(!await confirmBox('Reset Eazy Invoice?','Eazy Invoice starts again like a new install. Every company is moved to the deleted-companies folder — nothing is erased, and the set-up screen offers to bring it back.','Continue'))return;
  const el=modal({title:'Type RESET to confirm',ok:`${ic('undo',15)} Reset Eazy Invoice`,danger:true,body:`
    <p style="margin-top:0">To confirm, type RESET below.</p>${field('Confirm','confirm','',{attrs:'autocomplete="off" spellcheck="false"'})}`,
    onOk:async el=>{await api('POST','/api/reset',{confirm:formData(el).confirm});history.replaceState(null,'','#/dashboard');boot()}});
  const ok=$('[data-ok]',el),inp=$('[name=confirm]',el);ok.disabled=true;
  inp.oninput=()=>{ok.disabled=inp.value.trim().toUpperCase()!=='RESET'};
}
async function companiesCard(){
  const box=$('#coList');if(!box)return;
  let d;try{d=await api('GET','/api/companies')}catch(e){return}
  const list=d.companies.filter(c=>c.onboarded||c.active);
  box.innerHTML=list.map(c=>`<div class="co-row">${coAvatar(c)}<div class="co-n"><b data-raw>${esc(c.name||'New company')}</b><small>${esc(c.currency||'')}${c.has_password?' · Password protected':''}</small></div>
    <div class="co-acts">${c.active?'<span class="chip s-paid">Open now</span>':`<button class="btn sm" data-open="${c.id}">Open</button>`}
    ${S.can_shortcut?`<button class="btn sm ghost" data-sc="${c.id}" title="Add a desktop shortcut">${ic('plus',14)} Desktop shortcut</button>`:''}
    <button class="btn sm ghost danger" data-del="${c.id}">${ic('trash',14)} Delete</button></div></div>`).join('')
    +(list.length<2?`<div class="muted" style="font-size:13px;padding-top:4px">Only one company. Add another to switch between them from the bottom-left corner.</div>`:'');
  $$('[data-open]',box).forEach(b=>b.onclick=()=>switchCompany(b.dataset.open));
  $$('[data-sc]',box).forEach(b=>b.onclick=()=>makeShortcut(b.dataset.sc,b));
  $$('[data-del]',box).forEach(b=>b.onclick=()=>deleteCompany(list.find(c=>c.id===b.dataset.del),list.length));
}
async function checkUpdatesNow(b){
  b.disabled=true;const o=b.innerHTML;b.innerHTML='<span class="spin"></span> Checking…';
  try{const u=await api('GET','/api/update/check?force=1');if(u.available){updInfo=u;showUpdBadge();updateModal(u)}else toast(`You have the latest version (${u.current})`)}catch(err){fail(err)}finally{b.disabled=false;b.innerHTML=o}
}
function page(title,actions,body,crumb){
  if(!$('#main'))throw new Locked('page left');  // the screen changed while this page was loading (silent)
  $('#main').innerHTML=`<div class="top"><div>${crumb?`<div class="crumb">${crumb}</div>`:''}<h1>${title}</h1></div><div class="actions">${actions||''}</div></div><div class="content">${body}</div>`;
}
async function route(){
  if(!$('#main'))return;
  const h=location.hash.replace(/^#\/?/,'')||'dashboard';
  const p=h.split('?')[0].split('/');
  const qs=new URLSearchParams(h.split('?')[1]||'');
  $$('[data-nav]').forEach(a=>a.classList.toggle('on',a.dataset.nav===p[0]));
  $('#tabMore').classList.toggle('on',['recurring','items','reports','settings'].includes(p[0]));drawer(false);
  $('.app').classList.toggle('focus',p[1]==='new'||p[2]==='edit'||p[0]==='recurring'&&!!p[1]);  // phones: only the save bar while editing
  $('#main').innerHTML='<div class="loading"><span class="spin"></span></div>';
  window.scrollTo(0,0);
  try{
    if(p[0]==='dashboard') await pgDashboard();
    else if(p[0]==='invoices'&&p[1]==='new') await pgEditor(null,qs);
    else if(p[0]==='invoices'&&p[1]&&p[2]==='edit') await pgEditor(+p[1]);
    else if(p[0]==='invoices'&&p[1]) await pgView(+p[1],qs);
    else if(p[0]==='invoices') await pgInvoices(qs);
    else if(p[0]==='quotes'&&p[1]==='new') await pgEditor(null,qs,'quote');
    else if(p[0]==='quotes'&&p[1]&&p[2]==='edit') await pgEditor(+p[1],null,'quote');
    else if(p[0]==='quotes'&&p[1]) await pgQuoteView(+p[1]);
    else if(p[0]==='quotes') await pgQuotes(qs);
    else if(p[0]==='recurring'&&p[1]==='new') await pgEditor(null,qs,'recurring');
    else if(p[0]==='recurring'&&p[1]) await pgEditor(+p[1],null,'recurring');
    else if(p[0]==='recurring') await pgRecurring();
    else if(p[0]==='customers') await pgCustomers(qs);
    else if(p[0]==='items') await pgItems(qs);
    else if(p[0]==='reports') await pgReports();
    else if(p[0]==='settings') await pgSettings();
    else location.hash='#/dashboard';
  }catch(e){fail(e)}
}
window.addEventListener('hashchange',route);
document.addEventListener('click',()=>$$('.menu.open').forEach(m=>m.classList.remove('open')));
document.addEventListener('click',async e=>{const a=e.target.closest('.made-by');if(!a)return;e.preventDefault();
  try{await openUrl('mailto:support@eazy.my?subject='+encodeURIComponent('Eazy Invoice'));toast('Your e-mail app is opening…')}catch(err){fail(err)}});

/* ------------------------------------------------------------------ dashboard */
async function pgDashboard(){
  const d=await api('GET','/api/dashboard');const s=d.stats;
  const hr=new Date().getHours();const greet=hr<12?'Good morning':hr<18?'Good afternoon':'Good evening';
  const max=Math.max(1,...d.monthly.map(m=>Math.max(m.received,m.invoiced)));
  const stat=(icon,bg,col,k,v,sub)=>`<div class="card stat"><div class="k"><i style="background:${bg};color:${col}">${ic(icon,16)}</i>${k}</div><div class="v">${v}</div><div class="d">${sub}</div></div>`;
  page(`${greet} 👋`,`<a class="btn primary" href="#/invoices/new">${ic('plus',16)} New invoice</a>`,`
   ${d.mail_failed.length?`<div class="note-bar bad"><div><b>${d.mail_failed.length===1?'1 automatic e-mail was not sent':d.mail_failed.length+' automatic e-mails were not sent'}</b><span>${d.mail_failed.slice(0,3).map(x=>`<a href="#/invoices/${x.id}" data-raw>${esc(x.number)}</a>`).join(', ')}</span><span>${esc(d.mail_failed[0].note)}</span></div><a class="btn sm" href="#/settings?sec=mail">Check e-mail settings</a></div>`:''}
   ${guideCard(d.guide,d.recent)}
   ${!s.invoice_count?`<div class="card"><div class="card-b">${emptyState('file','Your numbers will show up here','Once you create invoices you will see what is outstanding, overdue and paid — all in one place.',`<a class="btn primary" href="#/invoices/new">${ic('plus',16)} Create your first invoice</a>`)}</div></div>`:`
   <div class="stats">
     ${stat('wallet','var(--accent-soft)','var(--accent)','Outstanding',money(s.outstanding),`${s.unpaid_count} unpaid invoice${s.unpaid_count===1?'':'s'}`)}
     ${stat('alert','var(--red-soft)','var(--red)','Overdue',money(s.overdue),`${s.overdue_count} past due date`)}
     ${stat('trend','var(--green-soft)','var(--green)','Received this month',money(s.received_month),MONTHS[new Date().getMonth()]+' '+new Date().getFullYear())}
     ${stat('file','var(--blue-soft)','var(--blue)','Invoiced this year',money(s.invoiced_year),`${s.invoice_count} invoices · ${s.customer_count} customers`)}
   </div>
   <div class="grid2">
     <div class="card"><div class="card-h"><h3>Last 6 months</h3><div class="legend"><span><i style="background:color-mix(in srgb,var(--accent) 22%,#fff)"></i>Invoiced</span><span><i style="background:var(--accent)"></i>Received</span></div></div>
       <div class="card-b"><div class="chart">${d.monthly.map(m=>`<div class="bar-col"><div class="bars">
         <span class="a" style="height:${m.invoiced/max*100}%" title="Invoiced ${money(m.invoiced)}"></span><span class="b" style="height:${m.received/max*100}%" title="Received ${money(m.received)}"></span></div><small>${m.label}</small></div>`).join('')}</div></div></div>
     <div class="card"><div class="card-h"><h3>To do today</h3>${d.todo.count?`<span class="chip s-partial">${d.todo.count}</span>`:''}</div><div class="card-b" style="padding-top:8px">
       ${d.todo.items.length?d.todo.items.map((t,i)=>`<div class="pay todo" data-go="${t.kind==='quote'?'#/quotes/':'#/invoices/'}${t.id}">
         <div style="min-width:0"><div class="tn">${esc(t.customer_name)}</div><div class="pm"><span>${esc(t.number)}</span> · <span class="why ${t.reason}">${todoWhy(t)}</span> · <span>${money(t.amount)}</span></div></div>
         <button class="btn sm ${t.reason==='overdue'?'primary':''}" data-todo="${i}">${ic('send',13)} ${t.reason==='draft'?'Send':t.reason==='quote'?'Follow up':'Remind'}</button></div>`).join('')
         +(d.todo.count>d.todo.items.length?`<a class="btn sm ghost" href="#/invoices?f=unpaid" style="margin-top:8px">View all ${ic('right',14)}</a>`:'')
       :`<div class="empty" style="padding:30px 10px"><div class="ill" style="background:var(--green-soft);color:var(--green)">${ic('check',26)}</div><h3>All caught up</h3><p style="margin:0">Nothing to chase today. Nice!</p></div>`}
     </div></div>
   </div>
   <div class="card" style="margin-top:16px"><div class="card-h" style="padding-bottom:14px"><h3>Recent invoices</h3><a class="btn sm ghost" href="#/invoices">View all ${ic('right',14)}</a></div>
     ${d.recent.length?invTable(d.recent):emptyState('file','No invoices yet','Your latest invoices will show up here.')}</div>`}`);
  bindRows();bindGuide(d.guide,d.recent);
  $$('[data-todo]').forEach(b=>b.onclick=e=>{e.stopPropagation();const t=d.todo.items[+b.dataset.todo];
    if(t.kind==='quote')sendModal({title:'Follow up on '+t.number,share:`/api/quotes/${t.id}/share?remind=1`,pdf:`/api/quotes/${t.id}/pdf`,email:`/api/quotes/${t.id}/email`,after:async()=>{}});
    else sendModal({title:t.reason==='draft'?'Send invoice '+t.number:'Send a reminder',share:`/api/invoices/${t.id}/share${t.reason==='draft'?'':'?remind=1'}`,
      pdf:`/api/invoices/${t.id}/pdf`,email:`/api/invoices/${t.id}/email`,after:async()=>{if(t.reason==='draft'){await api('POST',`/api/invoices/${t.id}/shared`);toast('Marked as sent')}}});
  });
}
// Why an item is on the "To do today" list
function todoWhy(t){
  const n=t.days;
  if(t.reason==='overdue')return n===1?'1 day overdue':`${n} days overdue`;
  if(t.reason==='due')return n===0?'Due today':n===1?'Due tomorrow':`Due in ${n} days`;
  if(t.reason==='quote')return n===0?'Quotation expires today':n===1?'Quotation expires tomorrow':`Quotation expires in ${n} days`;
  return 'Draft, not sent yet';
}

/* ------------------------------------------------------------------ get-started checklist */
function guideSteps(g,recent){
  const anyInv=g.draft_id||(recent[0]&&recent[0].id);
  return [
    {k:'profile',t:'Add your business details',d:'Address and phone number appear at the top of every invoice.',b:'Add details',act:()=>bizModal()},
    {k:'payment',t:'Tell customers how to pay you',d:'Your bank account or DuitNow ID, printed on each invoice.',b:'Add payment details',act:()=>payInfoModal()},
    {k:'customer',t:'Add your first customer',d:'Save their details once; they fill in automatically after that.',b:'Add customer',act:()=>customerModal(null,()=>route())},
    {k:'invoice',t:'Create your first invoice',d:'Pick the customer, add what you sold. About a minute.',b:'New invoice',act:()=>location.hash='#/invoices/new'},
    {k:'sent',t:'Send it by e-mail',d:'Open the invoice and press Send. The PDF is ready in one click.',b:'Send invoice',act:()=>location.hash=anyInv?`#/invoices/${anyInv}?send=1`:'#/invoices/new'},
    {k:'paid',t:'Record a payment',d:'Mark it paid when the money comes in. A receipt is created for you.',b:'Record payment',act:()=>location.hash=g.unpaid_id?`#/invoices/${g.unpaid_id}?pay=1`:'#/invoices'},
  ];
}
function guideCard(g,recent){
  if(!g||g.dismissed)return '';
  const steps=guideSteps(g,recent),done=steps.filter(x=>g[x.k]).length;
  if(done===steps.length)return '';
  const next=steps.find(x=>!g[x.k]);
  return `<div class="card guide" id="guide"><div class="g-head">
      <div><h3>Get started with Eazy Invoice</h3><div class="muted">${done?`${done} of ${steps.length} done — nice!`:'Six small steps. Do them in any order.'}</div></div>
      <div class="g-prog"><span style="width:${Math.round(done/steps.length*100)}%"></span></div>
      <button class="icon-btn" id="gHide" title="Hide this checklist">${ic('x',16)}</button></div>
    <div class="g-list">${steps.map((x,i)=>`<div class="g-item ${g[x.k]?'done':''} ${x===next?'next':''}">
      <i>${g[x.k]?ic('check',14):i+1}</i><div class="g-txt"><b>${x.t}</b><span>${x.d}</span></div>
      ${g[x.k]?'<em>Done</em>':`<button class="btn sm ${x===next?'primary':''}" data-g="${x.k}">${x.b}</button>`}</div>`).join('')}</div></div>`;
}
function bindGuide(g,recent){
  if(!$('#guide'))return;
  const steps=guideSteps(g,recent);
  $$('[data-g]').forEach(b=>b.onclick=()=>steps.find(x=>x.k===b.dataset.g).act());
  $('#gHide').onclick=async()=>{if(!await confirmBox('Hide the checklist?','You can bring it back any time in Settings → Help.','Hide',false))return;
    try{await api('POST','/api/guide',{dismissed:true});$('#guide').remove()}catch(e){fail(e)}};
}
function bizModal(){
  modal({title:'Your business details',ok:'Save',body:`<p class="muted" style="margin:0">These appear at the top of every invoice, receipt and delivery order.</p>
    ${field('Address','company_address',S.company_address,{type:'textarea',ph:'Street, postcode, city'})}
    <div class="row c2">${field('Phone','company_phone',S.company_phone,{ph:'e.g. 012-345 6789'})}${field('E-mail','company_email',S.company_email,{type:'email',ph:'you@business.com'})}</div>
    <div class="row c2">${field('Registration no.','company_reg',S.company_reg,{ph:'SSM no. (optional)'})}${field('Website','company_website',S.company_website,{ph:'Optional'})}</div>`,
    onOk:async el=>{const f=formData(el);if(!f.company_address.trim()&&!f.company_phone.trim()&&!f.company_email.trim())throw new Error('Add at least your address and phone number.');
      S=await api('PUT','/api/settings',f);toast('Business details saved');route()}});
}
function payInfoModal(){
  modal({title:'How customers pay you',ok:'Save',body:`<p class="muted" style="margin:0">Printed on every new invoice and added to e-mail messages.</p>
    ${field('Payment details','payment_info',S.payment_info,{type:'textarea',ph:'Maybank 5123 4567 8901\nMaju Trading Sdn Bhd\nDuitNow: 012-345 6789',attrs:'rows="5"'})}
    <div class="hint muted" style="font-size:12.5px">Tip: bank name, account name and number is enough. You can still change it on each invoice.</div>`,
    onOk:async el=>{const f=formData(el);if(!f.payment_info.trim())throw new Error('Enter your bank or payment details.');
      S=await api('PUT','/api/settings',f);toast('Payment details saved');route()}});
}
function invTable(rows){
  return `<div class="tbl-wrap"><table class="tbl t-doc"><thead><tr><th>Invoice</th><th>Customer</th><th>Issued</th><th>Due</th><th class="r">Amount</th><th class="r">Balance</th><th>Status</th></tr></thead><tbody>
  ${rows.map(i=>`<tr class="click" data-go="#/invoices/${i.id}"><td class="strong c-no">${esc(i.number)}</td><td class="c-name"><span class="cut">${esc(i.customer_name)}</span></td><td class="muted c-date">${fmtDate(i.issue_date)}</td><td class="muted c-due ${i.due_date?'':'none'}"><span class="ml">Due</span> ${fmtDate(i.due_date)}</td>
   <td class="r strong c-amt">${money(i.total)}</td><td class="r c-bal ${i.display_status!=='void'&&i.balance>0&&i.balance<i.total?'':'same'}"><span class="ml">Balance</span> ${money(i.balance)}</td><td class="c-st">${chip(i.display_status)}</td></tr>`).join('')}</tbody></table></div>`;
}
function bindRows(){$$('[data-go]').forEach(r=>r.onclick=()=>{LISTS.open=r.dataset.go;location.hash=r.dataset.go})}
// Long lists come in pages. Filter, search and page stay in the address, so "back" returns to the same place.
const PER=25,LISTS={};
function paged(rows,p){
  const n=Math.max(1,Math.ceil(rows.length/PER));p=Math.min(Math.max(1,parseInt(p)||1),n);
  const a=(p-1)*PER,b=Math.min(a+PER,rows.length),num=x=>x.toLocaleString('en-US');
  return {p,rows:rows.slice(a,b),html:n<2?'':`<div class="pager"><span class="muted">${num(a+1)}–${num(b)} of ${num(rows.length)}</span><div>
    <button class="btn sm" data-pg="${p-1}" ${p<2?'disabled':''} title="Previous">${ic('back',15)}<span>Previous</span></button>
    <select class="in" title="Go to page">${Array.from({length:n},(_,i)=>`<option value="${i+1}" ${i+1===p?'selected':''}>Page ${i+1} of ${n}</option>`).join('')}</select>
    <button class="btn sm" data-pg="${p+1}" ${p>=n?'disabled':''} title="Next"><span>Next</span>${ic('right',15)}</button></div></div>`};
}
function bindPager(box,go){
  const turn=p=>{go(+p);const y=box.getBoundingClientRect().top;if(y<0)window.scrollBy(0,y-12)};
  $$('.pager [data-pg]',box).forEach(b=>b.onclick=()=>turn(b.dataset.pg));
  const s=$('.pager select',box);if(s)s.onchange=()=>turn(s.value);
}
function keepPlace(list,st){
  const q=new URLSearchParams();if(st.f&&st.f!=='all')q.set('f',st.f);if(st.q)q.set('q',st.q);if(st.p>1)q.set('p',st.p);
  LISTS[list]='#/'+list+(String(q)?'?'+q:'');
  if(location.hash!==LISTS[list])try{history.replaceState(null,'',LISTS[list])}catch(e){}
}
function backToRow(){  // coming back from an invoice: show the row that was opened
  const r=LISTS.open&&$$('[data-go]').find(x=>x.dataset.go===LISTS.open);LISTS.open='';
  if(r&&r.getBoundingClientRect().bottom>innerHeight-90)r.scrollIntoView({block:'center'});
}

/* ------------------------------------------------------------------ invoices list */
async function pgInvoices(qs){
  const all=await api('GET','/api/invoices');
  let f=qs.get('f')||'all',q=qs.get('q')||'',p=qs.get('p');
  const groups={all:()=>true,draft:i=>i.display_status==='draft',unpaid:i=>['sent','partial','overdue'].includes(i.display_status),overdue:i=>i.display_status==='overdue',paid:i=>i.display_status==='paid'};
  const names={all:'All',draft:'Draft',unpaid:'Unpaid',overdue:'Overdue',paid:'Paid'};
  page('Invoices',`${all.length?`<button class="btn" id="expBtn" title="Export all invoices to Excel (CSV)">${ic('sheet',15)} Export</button>`:''}<a class="btn primary" href="#/invoices/new">${ic('plus',16)} New invoice</a>`,`<div class="card">
    <div class="toolbar"><div class="tabs" id="tabs"></div><div class="search">${ic('search',16)}<input class="in" id="q" placeholder="Search number or customer…"></div></div><div id="list"></div></div>`);
  if(!groups[f])f='all';
  const draw=()=>{
    $('#tabs').innerHTML=Object.keys(groups).map(k=>`<button data-f="${k}" class="${k===f?'on':''}">${names[k]}<span class="n">${all.filter(groups[k]).length}</span></button>`).join('');
    $$('#tabs button').forEach(b=>b.onclick=()=>{f=b.dataset.f;p=1;draw()});
    const ql=q.toLowerCase();
    const rows=all.filter(groups[f]).filter(i=>!ql||i.number.toLowerCase().includes(ql)||i.customer_name.toLowerCase().includes(ql));
    const pg=paged(rows,p);p=pg.p;keepPlace('invoices',{f,q,p});
    $('#list').innerHTML=rows.length?invTable(pg.rows)+pg.html:(all.length?emptyState('search','Nothing found','Try another filter or search term.'):
      emptyState('file','No invoices yet','Create your first invoice — it only takes a minute.',`<a class="btn primary" href="#/invoices/new">${ic('plus',16)} New invoice</a>`));
    bindRows();bindPager($('#list'),x=>{p=x;draw()});
  };
  $('#q').value=q;$('#q').oninput=e=>{q=e.target.value;p=1;draw()};
  const eb=$('#expBtn');if(eb)eb.onclick=()=>exportCsv('invoices');
  draw();backToRow();
}

/* ------------------------------------------------------------------ invoice editor */
async function pgEditor(id,qs,kind){
  // the same editor makes quotations and recurring invoices
  const Q=kind==='quote',R=kind==='recurring',base=R?'/api/recurring':Q?'/api/quotes':'/api/invoices',home=R?'#/recurring':Q?'#/quotes':'#/invoices';
  const [customers,products]=await Promise.all([api('GET','/api/customers'),api('GET','/api/products')]);
  let inv;
  if(id){inv=await api('GET',base+'/'+id);if(Q)inv.due_date=inv.valid_until}
  else if(R&&qs&&qs.get('from')){  // "Repeat this invoice"
    inv=await api('GET','/api/invoices/'+(+qs.get('from')));
    const d=inv.issue_date,tok=x=>monthToken(x,d);let k=1;while(addMonths(d,k)<today())k++;
    Object.assign(inv,{every:'m1',next_date:addMonths(d,k),due_days:Math.max(0,daysBetween(d,inv.due_date||d)),end_date:'',auto_send:0,notes:tok(inv.notes),terms:tok(inv.terms),items:inv.items.map(i=>({...i,description:tok(i.description),details:tok(i.details)}))});
  }
  else{
    const n=R?{}:await api('GET',Q?'/api/next-number?kind=quote':'/api/next-number');
    inv={number:n.number,every:'m1',next_date:today(),due_days:S.default_due_days||14,end_date:'',auto_send:0,customer_id:qs&&qs.get('customer')||'',issue_date:today(),due_date:addDays(today(),Q?(S.quote_valid_days||30):(S.default_due_days||14)),status:'draft',
      discount_type:'percent',discount_value:0,tax_label:S.tax_label||'Tax',tax_rate:parseFloat(S.default_tax_rate)||0,
      notes:S.default_notes||'',terms:S.default_terms||'',items:[]};
  }
  let items=(inv.items.length?inv.items:[{description:'',details:'',qty:1,unit_price:0}]).map(i=>({description:i.description,details:i.details||'',qty:String(i.qty),price:fromCents(i.unit_price),class_code:i.class_code||''}));
  const custOpts=()=>`<option value="">${customers.length?'Select a customer…':'No customers yet — add one'}</option>`+customers.map(c=>`<option value="${c.id}" ${String(c.id)===String(inv.customer_id)?'selected':''}>${esc(c.name)}${c.company&&c.company!==c.name?' — '+esc(c.company):''}</option>`).join('')
    +`<option value="__new">＋ Add a new customer…</option>`;
  page(R?(id?'Edit recurring invoice':'New recurring invoice'):id?`Edit ${esc(inv.number)}`:Q?'New quotation':'New invoice','',`
  <div class="card"><div class="card-b" style="padding:22px">
    <div class="row c4">
      <div class="f span2"><label>Customer <em>*</em></label><div style="display:flex;gap:8px"><select class="in" id="cust">${custOpts()}</select><button class="btn" id="newCust" title="New customer">${ic('plus',16)} New</button></div><div class="hint" id="custInfo"></div></div>
      ${R?`${field('Repeats','every',inv.every,{type:'select',options:Object.entries(EVERY)})}${field('Next invoice date','next_date',inv.next_date,{type:'date'})}
      ${field('Payment due (days)','due_days',inv.due_days,{type:'number',attrs:'min="0" max="365"'})}${field('Stop after (optional)','end_date',inv.end_date||'',{type:'date'})}
      <div class="span2">${`<div class="opt"><div><b>Send by e-mail automatically</b><span>Off: the new invoice waits as a draft, so you can check it first.</span></div><label class="switch"><input type="checkbox" name="auto_send" ${inv.auto_send?'checked':''}><span></span></label></div>`}</div>`:`
      ${field(Q?'Quotation number':'Invoice number','number',inv.number,{req:1})}
      <div></div>
      ${field(Q?'Date':'Issue date','issue_date',inv.issue_date,{type:'date'})}
      ${field(Q?'Valid until':'Due date','due_date',inv.due_date,{type:'date'})}
      ${Q?field('Valid for','due_quick','',{type:'select',options:[['','Choose…'],['7','7 days'],['14','14 days'],['30','30 days'],['60','60 days'],['90','90 days']]})
        :field('Payment due in','due_quick','',{type:'select',options:[['','Choose…'],['0','On receipt'],['7','7 days'],['14','14 days'],['30','30 days'],['60','60 days']]})}`}
    </div>
  </div></div>
  <div class="card" style="margin-top:16px"><div class="card-h"><h3>Items</h3>${R?'<span class="muted" style="font-size:12.5px">Write {month} or {year}, and each invoice gets its own</span>':products.length?'<span class="muted" style="font-size:12.5px">Tip: start typing to pick a saved item</span>':''}</div><div class="card-b" style="overflow-x:auto">
    <table class="ed-items"><thead><tr><th></th><th style="min-width:260px">Description</th><th style="width:90px">Qty</th><th style="width:140px">Price (${esc(S.currency_symbol)})</th><th style="width:130px;text-align:right">Amount</th><th style="width:40px"></th></tr></thead><tbody id="rows"></tbody></table>
    <datalist id="prodList">${products.map(p=>`<option value="${esc(p.name)}">${money(p.price)}${p.unit?' / '+esc(p.unit):''}</option>`).join('')}</datalist>
    <button class="btn" id="addRow" style="margin-top:10px">${ic('plus',16)} Add line</button>
  </div></div>
  <div class="row c2" style="margin-top:16px;align-items:start">
    <div class="card"><div class="card-b" style="display:flex;flex-direction:column;gap:14px;padding:22px">
      ${Q?'':presetField('Payment details','payment_info','payment_info',inv.payment_info??S.payment_info,'Bank name, account name & number, DuitNow / PayNow…')}
      ${presetField('Terms & conditions','terms','default_terms',inv.terms,Q?'Deposit, delivery time, what is included, etc.':'Payment terms, late fees, etc.')}
      ${presetField('Notes','notes','default_notes',inv.notes,'Shown on the invoice, e.g. a thank-you note')}
    </div></div>
    <div class="card"><div class="card-b totals" style="padding:22px">
      <div class="ln"><span class="muted">Subtotal</span><b id="tSub"></b></div>
      <div class="ln"><span class="ctl"><span class="muted">Discount</span><input class="in" id="dval" value="${esc(inv.discount_type==='fixed'?fromCents(inv.discount_value):inv.discount_value)}"><select class="in" id="dtype"><option value="percent">%</option><option value="fixed" ${inv.discount_type==='fixed'?'selected':''}>${esc(S.currency_symbol)}</option></select></span><b id="tDisc"></b></div>
      <div class="ln"><span class="ctl"><input class="in" id="tlabel" value="${esc(inv.tax_label)}" style="width:84px" title="Tax name"><input class="in" id="trate" value="${esc(inv.tax_rate)}" style="width:64px" title="Tax rate"><span class="muted">%</span></span><b id="tTax"></b></div>
      <div class="ln grand"><span>Total</span><span id="tTot"></span></div>
    </div></div>
  </div>
  <div class="sticky-bar"><a class="btn ghost cancel" href="${id&&!R?home+'/'+id:home}" title="Cancel"><i class="m-only">${ic('x',19)}</i><span>Cancel</span></a>
    ${R?`<button class="btn primary" id="saveDraft">${ic('check',16)} Save</button>`:inv.status==='draft'?`<button class="btn" id="saveDraft">Save as draft</button><button class="btn primary" id="saveSend">${ic('send',15)} Save &amp; mark as sent</button>`
      :`<button class="btn primary" id="saveDraft">${ic('check',16)} Save changes</button>`}</div>`,
  `<a href="${home}">${R?'Recurring invoices':Q?'Quotations':'Invoices'}</a>${ic('right',13)}<span>${R?(id?esc(inv.customer_name):'New'):id?esc(inv.number):'New'}</span>`);

  const custInfo=()=>{const c=customers.find(c=>String(c.id)===$('#cust').value);$('#custInfo').textContent=c?[c.email,c.phone].filter(Boolean).join(' · ')||'No contact details':''};
  const addCust=()=>customerModal(null,c=>{customers.push(c);inv.customer_id=c.id;$('#cust').innerHTML=custOpts();custInfo()});
  $('#cust').onchange=()=>{if($('#cust').value==='__new'){$('#cust').value=inv.customer_id||'';addCust()}else{inv.customer_id=$('#cust').value}custInfo()};custInfo();
  $('#newCust').onclick=addCust;
  if(!customers.length&&!id)setTimeout(()=>customerModal(null,c=>{customers.push(c);inv.customer_id=c.id;$('#cust').innerHTML=custOpts();custInfo()},
    'Add your customer once. Next time, just pick them from the list.'),250);  // first invoice ever: start with the customer
  if(!R)$('[name=due_quick]').onchange=e=>{if(e.target.value!=='')$('[name=due_date]').value=addDays($('[name=issue_date]').value||today(),e.target.value)};

  const calc=()=>{
    let sub=0;items.forEach((it,i)=>{const a=Math.round((parseFloat(it.qty)||0)*toCents(it.price));sub+=a;const c=$(`#amt${i}`);if(c)c.textContent=money(a)});
    const dt=$('#dtype').value,dv=$('#dval').value;
    const disc=dt==='fixed'?Math.min(Math.max(toCents(dv),0),sub):Math.round(sub*Math.min(Math.max(parseFloat(dv)||0,0),100)/100);
    const tax=Math.round((sub-disc)*Math.max(parseFloat($('#trate').value)||0,0)/100);
    $('#tSub').textContent=money(sub);$('#tDisc').textContent=disc?'-'+money(disc):money(0);$('#tTax').textContent=money(tax);$('#tTot').textContent=money(sub-disc+tax);
  };
  const drawRows=()=>{
    $('#rows').innerHTML=items.map((it,i)=>`<tr class="item"><td class="drag">${i+1}</td>
      <td class="c-d"><input class="in" data-i="${i}" data-k="description" value="${esc(it.description)}" list="prodList" placeholder="Item or service">
        <textarea class="in" data-i="${i}" data-k="details" placeholder="Details (optional)" rows="1" style="margin-top:6px">${esc(it.details)}</textarea></td>
      <td class="c-q"><span class="ml">Qty</span><input class="in" data-i="${i}" data-k="qty" value="${esc(it.qty)}" inputmode="decimal"></td>
      <td class="c-p"><span class="ml">Price</span><input class="in" data-i="${i}" data-k="price" value="${esc(it.price)}" inputmode="decimal"></td>
      <td class="amt"><span class="ml">Amount</span><b id="amt${i}"></b></td>
      <td class="c-x"><button class="icon-btn del" data-del="${i}" title="Remove">${ic('trash',16)}</button></td></tr>`).join('');
    $$('#rows [data-k]').forEach(el=>{
      el.oninput=()=>{items[el.dataset.i][el.dataset.k]=el.value;
        if(el.dataset.k==='description'){const p=products.find(p=>p.name===el.value);if(p){const i=el.dataset.i,it=items[i];it.price=fromCents(p.price);it.class_code=p.class_code||'';if(!it.details)it.details=p.description||'';drawRows();const qn=$(`[data-i="${i}"][data-k=qty]`);qn.focus();qn.select();return}}
        calc()};
    });
    $$('#rows textarea').forEach(t=>{const fit=()=>{t.style.height='38px';t.style.height=Math.max(38,t.scrollHeight+2)+'px'};t.addEventListener('input',fit);fit()});
    $$('[data-del]').forEach(b=>b.onclick=()=>{items.splice(+b.dataset.del,1);if(!items.length)items.push({description:'',details:'',qty:'1',price:'0.00'});drawRows()});
    calc();
  };
  drawRows();
  $('#addRow').onclick=()=>{items.push({description:'',details:'',qty:'1',price:'0.00'});drawRows();$(`[data-i="${items.length-1}"][data-k=description]`).focus()};
  ['dval','dtype','trate'].forEach(x=>$('#'+x).oninput=calc);
  const save=async(status,btn)=>{
    const dt=$('#dtype').value;
    const val=n=>$(`[name=${n}]`).value;
    if(R&&$('[name=auto_send]').checked&&!(S.smtp_host&&S.has_smtp_pass))return toast('Connect your e-mail in Settings first, or turn off automatic sending.','err');
    const body={customer_id:$('#cust').value,...(R?{every:val('every'),next_date:val('next_date'),due_days:+val('due_days')||0,end_date:val('end_date'),auto_send:$('[name=auto_send]').checked}
      :{number:val('number'),issue_date:val('issue_date'),[Q?'valid_until':'due_date']:val('due_date')}),
      discount_type:dt,discount_value:dt==='fixed'?toCents($('#dval').value):parseFloat($('#dval').value)||0,tax_label:$('#tlabel').value,tax_rate:parseFloat($('#trate').value)||0,
      notes:$('[name=notes]').value,terms:$('[name=terms]').value,
      items:items.map(i=>({description:i.description,details:i.details,qty:parseFloat(i.qty)||0,unit_price:toCents(i.price),class_code:i.class_code||''}))};
    if(!Q)body.payment_info=$('[name=payment_info]').value;
    if(status)body.status=status;
    btn.disabled=true;
    try{const r=await api(id?'PUT':'POST',id?base+'/'+id:base,body);if(R){toast('Recurring invoice saved');if(WEB)api('POST','/api/jobs/run',{now:true}).catch(()=>{});location.hash=home;return}
      toast(Q?(id?'Quotation saved':'Quotation created'):(id?'Invoice saved':'Invoice created'));location.hash=home+'/'+r.id}
    catch(e){fail(e)}finally{btn.disabled=false}
  };
  $('#saveDraft').onclick=e=>save(inv.status==='draft'?'draft':null,e.currentTarget);
  const ss=$('#saveSend');if(ss)ss.onclick=e=>save('sent',e.currentTarget);
}

/* ------------------------------------------------------------------ invoice view */
async function pgView(id,qs){
  const inv=await api('GET','/api/invoices/'+id);
  const st=inv.display_status,open=st!=='paid'&&st!=='void';
  const pct=inv.total?Math.min(100,Math.round(inv.paid_total/inv.total*100)):0;
  const sendLabel=st==='overdue'?'Send reminder':st==='partial'?'Send balance':'Send';
  page(`${esc(inv.number)} &nbsp;${chip(st)}`,`
    <a class="btn" href="#/invoices/${id}/edit">${ic('edit',15)} Edit</a>
    <button class="btn" id="printBtn">${ic('printer',15)} Print</button>
    <button class="btn" id="pdfBtn">${ic('download',15)} PDF</button>
    ${st!=='void'?`<button class="btn ${st==='draft'?'primary':''}" id="sendBtn">${ic('send',15)} ${sendLabel}</button>`:''}
    ${open&&st!=='draft'?`<button class="btn primary" id="payBtn">${ic('wallet',15)} Record payment</button>`:''}
    <div class="menu-wrap"><button class="btn" id="moreBtn" title="More">${ic('more',16)}</button><div class="menu" id="menu">
      ${inv.status==='draft'?`<button data-act="sent">${ic('check',16)} Mark as sent</button><button data-act="pay">${ic('wallet',16)} Record payment</button>`:''}
      ${inv.status==='sent'&&!inv.paid_total?`<button data-act="draft">${ic('undo',16)} Back to draft</button>`:''}
      <button data-act="do">${ic('box',16)} Delivery order (PDF)</button>
      <button data-act="dup">${ic('copy',16)} Duplicate</button>
      <button data-act="rep">${ic('repeat',16)} Repeat this invoice…</button>
      ${WEB&&S.online_link==='1'&&st!=='draft'?`<button data-act="link">${ic('link',16)} Copy link for the customer</button><button data-act="newlink">${ic('refresh',16)} Replace the link…</button>`:''}
      ${inv.status!=='void'?`<button data-act="void">${ic('ban',16)} Mark as void</button>`:`<button data-act="sent">${ic('undo',16)} Restore invoice</button>`}
      <hr><button data-act="del" class="danger">${ic('trash',16)} Delete invoice</button></div></div>`,
  `<div class="view">
    <div class="sheet-wrap" id="sheetWrap"><div class="sheet-scale" id="sheetScale"><div class="sheet"><iframe id="docFrame" src="${U(`/doc/invoice/${id}?v=${Date.now()}`)}"></iframe></div></div></div>
    <div style="display:flex;flex-direction:column;gap:16px">
      ${st==='draft'?`<div class="card nudge"><div class="card-b"><b>${ic('spark',15)} Ready to send?</b><span>Send it by e-mail — it's marked as sent automatically.</span></div></div>`:''}
      <div class="card"><div class="card-b">
        <div class="muted" style="font-size:13px">Balance due</div><div class="big-bal">${money(inv.balance)}</div>
        <div class="muted" style="font-size:12.5px">${st==='overdue'?`<span style="color:var(--red);font-weight:600">${daysBetween(inv.due_date,today())} days overdue</span>`:st==='paid'?'Fully paid — thank you!':inv.status==='void'?'This invoice is void':`Due ${fmtDate(inv.due_date)}`}</div>
        <div class="progress"><span style="width:${pct}%"></span></div>
        <div class="kv"><span>Total</span><b>${money(inv.total)}</b></div>
        <div class="kv"><span>Paid</span><b style="color:var(--green)">${money(inv.paid_total)}</b></div>
      </div></div>
      <div class="card"><div class="card-h"><h3>Payments &amp; receipts</h3>${open?`<button class="btn sm" id="payBtn2">${ic('plus',14)} Add</button>`:''}</div><div class="card-b" style="padding-top:10px">
        ${inv.payments.length?inv.payments.map(p=>`<div class="pay"><div><b>${money(p.amount)}</b><div class="pm">${fmtDate(p.date)}${p.method?' · '+esc(p.method):''}${p.note?' · '+esc(p.note):''}</div><div class="pm">Receipt ${esc(p.receipt_no)}</div></div>
          <div style="display:flex"><button class="icon-btn" data-rcpt="${p.id}" title="Download receipt (PDF)">${ic('download',15)}</button><button class="icon-btn" data-rsend="${p.id}" title="Send receipt">${ic('send',15)}</button><button class="icon-btn del" data-delpay="${p.id}" title="Remove payment">${ic('trash',15)}</button></div></div>`).join('')
          :'<div class="muted" style="font-size:13px;padding:6px 0">No payments yet. When the customer pays, record it here and a receipt is created.</div>'}
      </div></div>
      ${(inv.status==='sent'&&open&&S.remind_on==='1')||inv.mails.length||inv.viewed_at?`<div class="card"><div class="card-h"><h3>Follow-up</h3></div><div class="card-b" style="padding-top:10px">
        ${inv.viewed_at?`<div class="kv"><span>Opened by the customer</span><b>${fmtUtc(inv.viewed_at)}</b></div>`:''}
        ${inv.mails.map(m=>`<div class="kv"><span>${STAGE(m.stage)}</span><b>${m.status==='sent'?fmtUtc(m.updated_at):m.status==='failed'?'<span style="color:var(--red)">Not sent</span>':'Waiting'}</b></div>${m.status==='failed'?`<div class="muted" style="font-size:12.5px">${esc(m.note)}</div>`:''}`).join('')}
        ${inv.status==='sent'&&open&&S.remind_on==='1'?`<div class="kv" style="align-items:center"><span>Automatic reminders</span><label class="switch"><input type="checkbox" id="remOn" ${inv.no_reminders?'':'checked'}><span></span></label></div>${inv.contact.email||inv.no_reminders?'':'<div class="muted" style="font-size:12.5px">This customer has no e-mail address, so no reminders are sent.</div>'}`:''}
      </div></div>`:''}
      ${inv.einvoice_issues?`<div class="card"><div class="card-h"><h3>LHDN e-Invoice</h3>${inv.einvoice_issues.length?'<span class="chip s-partial">Details missing</span>':'<span class="chip s-paid">Details complete</span>'}</div><div class="card-b" style="padding-top:10px">
        ${inv.einvoice_issues.length?`<ul class="issues">${inv.einvoice_issues.map(x=>`<li>${esc(x)}</li>`).join('')}</ul>`:'<div class="muted" style="font-size:13px">All the details MyInvois asks for are filled in.</div>'}
        <div class="hint muted" style="font-size:12px;margin-top:8px">Eazy Invoice collects these details for you. It does not submit to MyInvois.</div></div></div>`:''}
      <div class="card"><div class="card-h"><h3>Customer</h3></div><div class="card-b" style="padding-top:10px">
        <div style="font-weight:600">${esc(inv.customer.name)}</div>
        <div class="muted" style="font-size:13px;white-space:pre-line;margin-top:4px">${esc([inv.customer.company,inv.contact.email,inv.contact.phone,inv.customer.address].filter(Boolean).join('\n'))}</div>
        <div class="kv" style="margin-top:10px"><span>Issued</span><b>${fmtDate(inv.issue_date)}</b></div>
        <div class="kv"><span>Due</span><b>${fmtDate(inv.due_date)}</b></div>
        ${inv.recurring_id?`<div class="kv"><span>Made by</span><b><a href="#/recurring/${inv.recurring_id}" style="color:var(--accent)">Recurring invoice</a></b></div>`:''}
        ${inv.do_number?`<div class="kv"><span>Delivery order</span><b>${esc(inv.do_number)}</b></div>`:''}
        ${inv.quote?`<div class="kv"><span>From quotation</span><b><a href="#/quotes/${inv.quote.id}" style="color:var(--accent)">${esc(inv.quote.number)}</a></b></div>`:''}
      </div></div>
    </div></div>`,
  `<a href="${LISTS.invoices||'#/invoices'}">Invoices</a>${ic('right',13)}<span>${esc(inv.number)}</span>`);

  const frame=$('#docFrame'),wrap=$('#sheetWrap'),sc=$('#sheetScale');
  const fit=()=>{if(!document.body.contains(wrap))return ro.disconnect();const w=wrap.clientWidth-2*parseFloat(getComputedStyle(wrap).paddingLeft);const s=Math.min(1,w/794);sc.style.transform=`scale(${s})`;
    let h=1123;try{h=Math.max(1123,frame.contentDocument.documentElement.scrollHeight)}catch(e){}frame.style.height=h+'px';sc.style.height=(h*s)+'px';sc.style.width=(794*s)+'px'};
  const ro=new ResizeObserver(fit);ro.observe(wrap);frame.onload=fit;
  $('#printBtn').onclick=()=>{
    // The print dialog's "Save as PDF" names the file after the window title, so use the invoice number while printing.
    const oldTitle=document.title;document.title=pdfName(inv.number).slice(0,-4);
    try{frame.contentWindow.focus();frame.contentWindow.print()}catch(e){window.open(U('/doc/invoice/'+id))}
    finally{setTimeout(()=>{document.title=oldTitle},1000)}
  };
  $('#pdfBtn').onclick=e=>savePdf(`/api/invoices/${id}/pdf`,pdfName(inv.number),e.currentTarget);
  const sendInv=()=>sendModal({title:st==='overdue'?'Send a reminder':'Send invoice '+inv.number,share:`/api/invoices/${id}/share`,pdf:`/api/invoices/${id}/pdf`,
    email:`/api/invoices/${id}/email`,link:`/api/invoices/${id}/link`,after:async()=>{if(inv.status==='draft'){await api('POST',`/api/invoices/${id}/shared`);toast('Marked as sent')}route()}});
  const sb=$('#sendBtn');if(sb)sb.onclick=sendInv;
  const payModal=()=>modal({title:'Record payment',ok:'Save payment',body:`
    <div class="row c2">${field('Amount ('+S.currency_symbol+')','amount',fromCents(inv.balance),{req:1,attrs:'inputmode="decimal"'})}${field('Date','date',today(),{type:'date'})}</div>
    ${field('Method','method','Bank transfer',{type:'select',options:['Bank transfer','DuitNow / QR','Cash','Card','E-wallet','Cheque','Other'].map(x=>[x,x])})}
    ${field('Note','note','',{ph:'Reference number, etc. (optional)'})}
    <div class="hint muted" style="font-size:12.5px">${ic('file',13)} A receipt is created automatically. You can send it right after.</div>`,
    onOk:async el=>{const f=formData(el);const r=await api('POST',`/api/invoices/${id}/payments`,{...f,amount:toCents(f.amount)});toast('Payment recorded');
      route();const p=r.payments.reduce((a,b)=>b.id>a.id?b:a,r.payments[0]);setTimeout(()=>offerReceipt(p),350)}});
  ['#payBtn','#payBtn2'].forEach(s=>{const b=$(s);if(b)b.onclick=payModal});
  $$('[data-rcpt]').forEach(b=>b.onclick=e=>{const p=inv.payments.find(x=>x.id==b.dataset.rcpt);savePdf(`/api/payments/${p.id}/receipt`,pdfName(p.receipt_no),e.currentTarget)});
  $$('[data-rsend]').forEach(b=>b.onclick=()=>{const p=inv.payments.find(x=>x.id==b.dataset.rsend);sendReceipt(p)});
  $$('[data-delpay]').forEach(b=>b.onclick=async()=>{if(!await confirmBox('Remove payment?','The invoice balance will go back up by this amount. Its receipt number will not be reused.','Remove'))return;
    try{await api('DELETE','/api/payments/'+b.dataset.delpay);toast('Payment removed');route()}catch(e){fail(e)}});
  const ro2=$('#remOn');if(ro2)ro2.onchange=async()=>{try{await api('POST',`/api/invoices/${id}/reminders`,{on:ro2.checked});toast(ro2.checked?'Reminders on for this invoice':'Reminders off for this invoice')}catch(e){fail(e)}};
  const menu=$('#menu');
  $('#moreBtn').onclick=e=>{e.stopPropagation();menu.classList.toggle('open')};
  $$('[data-act]',menu).forEach(b=>b.onclick=async ev=>{
    menu.classList.remove('open');const a=b.dataset.act;
    try{
      if(a==='sent'||a==='draft'){await api('POST',`/api/invoices/${id}/status`,{status:a});toast(a==='sent'?'Marked as sent':'Moved back to draft');route()}
      else if(a==='pay')payModal();
      else if(a==='do'){await savePdf(`/api/invoices/${id}/do`,'delivery-order.pdf',$('#moreBtn'));route()}
      else if(a==='void'){if(!await confirmBox('Mark as void?','Use this when an invoice was issued by mistake. It stays in your records but no longer counts as money owed.','Mark as void'))return;
        await api('POST',`/api/invoices/${id}/status`,{status:'void'});toast('Invoice voided');route()}
      else if(a==='rep')location.hash='#/recurring/new?from='+id;
      else if(a==='link')await copyText((await api('POST',`/api/invoices/${id}/link`)).url).then(()=>toast('Link copied'));
      else if(a==='newlink'){if(!await confirmBox('Replace the link?','The old link stops working at once. Use this when it went to the wrong person.','Replace',false))return;
        await api('POST',`/api/invoices/${id}/link`,{new:true});toast('The old link no longer works');route()}
      else if(a==='dup'){const r=await api('POST',`/api/invoices/${id}/duplicate`);toast('Copy created as draft');location.hash=`#/invoices/${r.id}/edit`}
      else if(a==='del'){if(!await confirmBox('Delete this invoice?',`${esc(inv.number)} and its payments will be permanently deleted. This cannot be undone.`))return;
        await api('DELETE','/api/invoices/'+id);toast('Invoice deleted');location.hash='#/invoices'}
    }catch(e){fail(e)}
  });
  // links from the Get-started checklist: #/invoices/5?send=1 or ?pay=1
  if(qs&&qs.get('send')&&sb){history.replaceState(null,'',`#/invoices/${id}`);sendInv()}
  else if(qs&&qs.get('pay')&&open){history.replaceState(null,'',`#/invoices/${id}`);payModal()}
}
function offerReceipt(p){
  modal({title:'Payment recorded',ok:`${ic('send',15)} Send receipt`,cancel:'Not now',body:`<div style="display:flex;gap:14px;align-items:center">
    <div class="done-ill" style="width:52px;height:52px;border-radius:16px;margin:0">${ic('check',26)}</div>
    <div><b>Receipt ${esc(p.receipt_no)} is ready.</b><div class="muted" style="font-size:13px;margin-top:2px">Send it to your customer now? You can also find it under Payments &amp; receipts.</div></div></div>`,
    onOk:()=>{setTimeout(()=>sendReceipt(p),50)}});
}
function sendReceipt(p){
  sendModal({title:'Send receipt '+p.receipt_no,share:`/api/payments/${p.id}/share`,pdf:`/api/payments/${p.id}/receipt`,email:`/api/payments/${p.id}/email`});
}

/* ------------------------------------------------------------------ PDF download + sending */
// In the native window, files are saved through the app (Windows "Save as" dialog) instead of the browser.
const NATIVE=()=>!!(window.pywebview&&window.pywebview.api&&window.pywebview.api.save_file);
async function nativeSave(name,blob,desc,ext){
  const b64=await new Promise((res,rej)=>{const fr=new FileReader();fr.onload=()=>res(String(fr.result).split(',')[1]||'');fr.onerror=()=>rej(new Error('Could not read the file.'));fr.readAsDataURL(blob)});
  const path=await window.pywebview.api.save_file(name,b64,desc||'File',ext||'');
  if(path)toast('Saved '+String(path).split(/[\\/]/).pop());
  return !!path;
}
// Ask where to save (Windows "Save as"), file name = document number. The PDF is made first so a failure never leaves an empty file.
async function savePdf(url,fname,btn){
  const old=btn&&btn.innerHTML;if(btn){btn.disabled=true;btn.innerHTML='<span class="spin"></span>'+(btn.classList.contains('icon-btn')?'':' Creating PDF…')}
  try{
    const r=await fetch(U(url));
    if(!r.ok){const d=await r.json().catch(()=>({}));throw new Error(d.error||'Could not create the PDF.')}
    const cd=r.headers.get('content-disposition')||'';const m=cd.match(/filename\*=UTF-8''([^;]+)/);if(m)fname=decodeURIComponent(m[1]);
    const blob=await r.blob();
    if(blob.size<100||blob.type!=='application/pdf')throw new Error('The PDF could not be created. Please try again.');
    if(NATIVE())return await nativeSave(fname,blob,'PDF document','pdf');
    let handle=null;
    if(window.showSaveFilePicker){
      try{handle=await window.showSaveFilePicker({suggestedName:fname,types:[{description:'PDF document',accept:{'application/pdf':['.pdf']}}]})}
      catch(err){if(err.name==='AbortError')return false;handle=null}
    }
    if(handle){const ws=await handle.createWritable();await ws.write(blob);await ws.close();toast('Saved '+handle.name)}
    else{const a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download=fname;document.body.appendChild(a);a.click();a.remove();
      setTimeout(()=>URL.revokeObjectURL(a.href),5000);toast('Saved '+fname+' to Downloads')}
    return true;
  }catch(err){fail(err);return false}finally{if(btn){btn.disabled=false;btn.innerHTML=old}}
}
async function sendModal({title,share,pdf,email,link,after}){
  const sh=await api('GET',share),url=WEB&&link&&S.online_link==='1'?(await api('POST',link)).url:'';
  const el=modal({title,wide:1,ok:'Done',cancel:'',body:`
    ${url?`<div class="link-box"><div><b>Send a link</b><span>Paste it in any chat. The customer sees the invoice on the phone and can download the PDF.</span></div><div class="copy-row"><input class="in" readonly id="sUrl" value="${esc(url)}"><button class="btn" id="sCopy">${ic('copy',15)} Copy</button>${navigator.share?`<button class="btn primary" id="sShare">${ic('send',15)} Share</button>`:''}</div></div><div class="or">or send an e-mail</div>`:''}
    ${field('To','em_to',sh.email,{type:'email',ph:'customer@email.com'})}
    ${field('Subject','em_sub',sh.subject)}
    ${field('Message','em_body',sh.message,{type:'textarea',attrs:'rows="9"'})}
    <div class="em-foot">${sh.smtp_ready?`<span class="muted">${ic('file',14)} ${esc(sh.pdf_name)} is attached automatically.</span>
        <span style="display:flex;gap:8px;flex-shrink:0"><button class="btn" id="sPdf">${ic('download',15)} Save PDF</button><button class="btn primary" id="sEm">${ic('send',15)} Send e-mail</button></span>`
      :`<span class="muted">Opens your e-mail app — attach the saved PDF there. <a href="#/settings" id="sSet" style="color:var(--accent);font-weight:600">Send directly with the PDF attached →</a></span>
        <span style="display:flex;gap:8px;flex-shrink:0"><button class="btn" id="sPdf">${ic('download',15)} Save PDF</button><button class="btn primary" id="sMail">${ic('mail',15)} Open e-mail app</button></span>`}</div>`,onOk:()=>{}});
  $('[data-ok]',el).className='btn';
  let acted=false;
  const done=async()=>{if(acted)return;acted=true;try{after&&await after()}catch(e){fail(e)}};
  const cp=$('#sCopy',el);if(cp){$('#sUrl',el).onclick=e=>e.target.select();
    cp.onclick=()=>copyText(url).then(()=>{toast('Link copied');done()},fail);
    const sr=$('#sShare',el);if(sr)sr.onclick=()=>navigator.share({text:sh.subject,url}).then(done,e=>{if(e.name!=='AbortError')fail(new Error('Could not share. Copy the link instead.'))})}
  $('#sPdf',el).onclick=e=>savePdf(pdf,sh.pdf_name,e.currentTarget);
  const se=$('#sEm',el);if(se)se.onclick=async e=>{const b=e.currentTarget;b.disabled=true;const o=b.innerHTML;b.innerHTML='<span class="spin"></span> Sending…';
    try{await api('POST',email,{to:$('[name=em_to]',el).value,subject:$('[name=em_sub]',el).value,body:$('[name=em_body]',el).value});toast('E-mail sent');el.remove();acted=false;done()}
    catch(err){fail(err)}finally{b.disabled=false;b.innerHTML=o}};
  const sm=$('#sMail',el);if(sm)sm.onclick=async()=>{
    const u=`mailto:${encodeURIComponent($('[name=em_to]',el).value.trim())}?subject=${encodeURIComponent($('[name=em_sub]',el).value)}&body=${encodeURIComponent($('[name=em_body]',el).value)}`;
    try{await openUrl(u);toast('Your e-mail app is opening…');done()}catch(e){fail(e)}};
  const ss=$('#sSet',el);if(ss)ss.onclick=()=>{el.remove();setTimeout(()=>{const t=document.getElementById('mail');t&&t.scrollIntoView()},400)};
  // closing the dialog after an action refreshes the page (e.g. draft → sent)
  $$('[data-x],[data-ok]',el).forEach(b=>b.addEventListener('click',()=>{if(acted&&after)route()}));
  return el;
}

/* ------------------------------------------------------------------ quotations */
// A quotation is sent before the work. When the customer agrees, "Convert to invoice" copies it into a new draft invoice.
function quoteTable(rows){
  return `<div class="tbl-wrap"><table class="tbl t-doc"><thead><tr><th>Quotation</th><th>Customer</th><th>Date</th><th>Valid until</th><th class="r">Amount</th><th>Status</th></tr></thead><tbody>
  ${rows.map(i=>`<tr class="click" data-go="#/quotes/${i.id}"><td class="strong c-no">${esc(i.number)}</td><td class="c-name"><span class="cut">${esc(i.customer_name)}</span></td><td class="muted c-date">${fmtDate(i.issue_date)}</td><td class="muted c-due"><span class="ml">Valid until</span> ${fmtDate(i.valid_until)}</td>
   <td class="r strong c-amt">${money(i.total)}</td><td class="c-st">${chip(i.display_status)}</td></tr>`).join('')}</tbody></table></div>`;
}
async function pgQuotes(qs){
  const all=await api('GET','/api/quotes');
  let f=qs.get('f')||'all',q=qs.get('q')||'',p=qs.get('p');
  const groups={all:()=>true,draft:i=>i.display_status==='draft',sent:i=>i.display_status==='sent',accepted:i=>['accepted','invoiced'].includes(i.display_status),closed:i=>['declined','expired'].includes(i.display_status)};
  const names={all:'All',draft:'Draft',sent:'Waiting for reply',accepted:'Accepted',closed:'Declined / expired'};
  const newBtn=`<a class="btn primary" href="#/quotes/new">${ic('plus',16)} New quotation</a>`;
  page('Quotations',newBtn,`<div class="card">
    <div class="toolbar"><div class="tabs" id="tabs"></div><div class="search">${ic('search',16)}<input class="in" id="q" placeholder="Search number or customer…"></div></div><div id="list"></div></div>`);
  if(!groups[f])f='all';
  const draw=()=>{
    $('#tabs').innerHTML=Object.keys(groups).map(k=>`<button data-f="${k}" class="${k===f?'on':''}">${names[k]}<span class="n">${all.filter(groups[k]).length}</span></button>`).join('');
    $$('#tabs button').forEach(b=>b.onclick=()=>{f=b.dataset.f;p=1;draw()});
    const ql=q.toLowerCase();
    const rows=all.filter(groups[f]).filter(i=>!ql||i.number.toLowerCase().includes(ql)||i.customer_name.toLowerCase().includes(ql));
    const pg=paged(rows,p);p=pg.p;keepPlace('quotes',{f,q,p});
    $('#list').innerHTML=rows.length?quoteTable(pg.rows)+pg.html:(all.length?emptyState('search','Nothing found','Try another filter or search term.'):
      emptyState('quote','No quotations yet','Send your price first. When the customer agrees, turn the quotation into an invoice with one click.',newBtn));
    bindRows();bindPager($('#list'),x=>{p=x;draw()});
  };
  $('#q').value=q;$('#q').oninput=e=>{q=e.target.value;p=1;draw()};
  draw();backToRow();
}
async function pgQuoteView(id){
  const qt=await api('GET','/api/quotes/'+id);
  const st=qt.display_status,conv=!!qt.invoice_number;
  const note=conv?`Turned into invoice ${qt.invoice_number}`:st==='expired'?`Expired on ${fmtDate(qt.valid_until)}`:st==='accepted'?'Accepted — convert it to an invoice when you are ready.'
    :st==='declined'?'The customer declined this quotation.':`Valid until ${fmtDate(qt.valid_until)}`;
  page(`${esc(qt.number)} &nbsp;${chip(st)}`,`
    <a class="btn" href="#/quotes/${id}/edit">${ic('edit',15)} Edit</a>
    <button class="btn" id="printBtn">${ic('printer',15)} Print</button>
    <button class="btn" id="pdfBtn">${ic('download',15)} PDF</button>
    <button class="btn ${st==='draft'?'primary':''}" id="sendBtn">${ic('send',15)} Send</button>
    ${conv?`<a class="btn primary" href="#/invoices/${qt.invoice_id}">${ic('file',15)} Open invoice</a>`:`<button class="btn ${st==='draft'?'':'primary'}" id="convBtn">${ic('file',15)} Convert to invoice</button>`}
    <div class="menu-wrap"><button class="btn" id="moreBtn" title="More">${ic('more',16)}</button><div class="menu" id="menu">
      ${qt.status==='draft'?`<button data-act="sent">${ic('check',16)} Mark as sent</button>`:''}
      ${!conv&&qt.status!=='accepted'?`<button data-act="accepted">${ic('check',16)} Mark as accepted</button>`:''}
      ${!conv&&qt.status!=='declined'?`<button data-act="declined">${ic('ban',16)} Mark as declined</button>`:''}
      ${!conv&&qt.status!=='draft'?`<button data-act="draft">${ic('undo',16)} Back to draft</button>`:''}
      <button data-act="dup">${ic('copy',16)} Duplicate</button>
      <hr><button data-act="del" class="danger">${ic('trash',16)} Delete quotation</button></div></div>`,
  `<div class="view">
    <div class="sheet-wrap" id="sheetWrap"><div class="sheet-scale" id="sheetScale"><div class="sheet"><iframe id="docFrame" src="${U(`/doc/quote/${id}?v=${Date.now()}`)}"></iframe></div></div></div>
    <div style="display:flex;flex-direction:column;gap:16px">
      ${st==='draft'?`<div class="card nudge"><div class="card-b"><b>${ic('spark',15)} Ready to send?</b><span>Send it by e-mail — it's marked as sent automatically.</span></div></div>`
        :!conv&&st!=='declined'?`<div class="card nudge"><div class="card-b"><b>${ic('spark',15)} Customer said yes?</b><span>Click Convert to invoice. The items and prices are copied into a new draft invoice.</span></div></div>`:''}
      <div class="card"><div class="card-b">
        <div class="muted" style="font-size:13px">Quotation total</div><div class="big-bal">${money(qt.total)}</div>
        <div class="muted" style="font-size:12.5px">${st==='expired'||st==='declined'?`<span style="color:var(--red);font-weight:600">${esc(note)}</span>`:esc(note)}</div>
        ${conv?`<div class="kv" style="margin-top:12px"><span>Invoice</span><b><a href="#/invoices/${qt.invoice_id}" style="color:var(--accent)">${esc(qt.invoice_number)}</a></b></div>`:''}
      </div></div>
      <div class="card"><div class="card-h"><h3>Customer</h3></div><div class="card-b" style="padding-top:10px">
        <div style="font-weight:600">${esc(qt.customer.name)}</div>
        <div class="muted" style="font-size:13px;white-space:pre-line;margin-top:4px">${esc([qt.customer.company,qt.contact.email,qt.contact.phone,qt.customer.address].filter(Boolean).join('\n'))}</div>
        <div class="kv" style="margin-top:10px"><span>Date</span><b>${fmtDate(qt.issue_date)}</b></div>
        <div class="kv"><span>Valid until</span><b>${fmtDate(qt.valid_until)}</b></div>
      </div></div>
    </div></div>`,
  `<a href="${LISTS.quotes||'#/quotes'}">Quotations</a>${ic('right',13)}<span>${esc(qt.number)}</span>`);

  const frame=$('#docFrame'),wrap=$('#sheetWrap'),sc=$('#sheetScale');
  const fit=()=>{if(!document.body.contains(wrap))return ro.disconnect();const w=wrap.clientWidth-2*parseFloat(getComputedStyle(wrap).paddingLeft);const s=Math.min(1,w/794);sc.style.transform=`scale(${s})`;
    let h=1123;try{h=Math.max(1123,frame.contentDocument.documentElement.scrollHeight)}catch(e){}frame.style.height=h+'px';sc.style.height=(h*s)+'px';sc.style.width=(794*s)+'px'};
  const ro=new ResizeObserver(fit);ro.observe(wrap);frame.onload=fit;
  $('#printBtn').onclick=()=>{
    const oldTitle=document.title;document.title=pdfName(qt.number).slice(0,-4);
    try{frame.contentWindow.focus();frame.contentWindow.print()}catch(e){window.open(U('/doc/quote/'+id))}
    finally{setTimeout(()=>{document.title=oldTitle},1000)}
  };
  $('#pdfBtn').onclick=e=>savePdf(`/api/quotes/${id}/pdf`,pdfName(qt.number),e.currentTarget);
  $('#sendBtn').onclick=()=>sendModal({title:'Send quotation '+qt.number,share:`/api/quotes/${id}/share`,pdf:`/api/quotes/${id}/pdf`,
    email:`/api/quotes/${id}/email`,after:async()=>{if(qt.status==='draft'){await api('POST',`/api/quotes/${id}/shared`);toast('Marked as sent')}route()}});
  const convert=async btn=>{if(btn)btn.disabled=true;
    try{const r=await api('POST',`/api/quotes/${id}/convert`);toast(r.existing?'This quotation already has an invoice':'Invoice created as a draft — check it, then send');location.hash=`#/invoices/${r.id}`}
    catch(e){fail(e)}finally{if(btn)btn.disabled=false}};
  const cb=$('#convBtn');if(cb)cb.onclick=e=>convert(e.currentTarget);
  const menu=$('#menu');
  $('#moreBtn').onclick=e=>{e.stopPropagation();menu.classList.toggle('open')};
  $$('[data-act]',menu).forEach(b=>b.onclick=async()=>{
    menu.classList.remove('open');const a=b.dataset.act;
    try{
      if(['sent','draft','accepted','declined'].includes(a)){await api('POST',`/api/quotes/${id}/status`,{status:a});
        toast({sent:'Marked as sent',draft:'Moved back to draft',accepted:'Marked as accepted',declined:'Marked as declined'}[a]);route()}
      else if(a==='dup'){const r=await api('POST',`/api/quotes/${id}/duplicate`);toast('Copy created as draft');location.hash=`#/quotes/${r.id}/edit`}
      else if(a==='del'){if(!await confirmBox('Delete this quotation?',`${esc(qt.number)} will be permanently deleted. This cannot be undone.${conv?' Its invoice stays.':''}`))return;
        await api('DELETE','/api/quotes/'+id);toast('Quotation deleted');location.hash='#/quotes'}
    }catch(e){fail(e)}
  });
}

/* ------------------------------------------------------------------ feedback */
// GitHub works for everyone; e-mail shows only when FEEDBACK_EMAIL is filled in (Python side).
async function feedbackModal(){
  let f;try{f=await api('GET','/api/feedback')}catch(e){return fail(e)}
  const info=`Eazy Invoice ${f.version} · ${f.os} · ${LANG}`;
  const opts=[];
  if(f.email)opts.push(['em','mail','E-mail',f.email]);
  opts.push(['gh','github','GitHub','Post it on our public page. Needs a free GitHub account.']);
  const el=modal({title:'Send feedback',ok:'Close',cancel:'',body:`
    <p class="muted" style="margin:0 0 12px">Found a problem, or have an idea to make Eazy Invoice better? Tell us. Every message is read.</p>
    ${field('Your message','fb_msg','',{type:'textarea',attrs:'rows="5"',ph:'What happened, or what would you like Eazy Invoice to do?'})}
    <div class="fb-opts">${opts.map(o=>`<button class="fb-opt" data-fb="${o[0]}"><span class="fi">${ic(o[1],18)}</span><span class="tx"><b>Send with ${o[2]}</b><small>${esc(o[3])}</small></span>${ic('right',15)}</button>`).join('')}</div>
    <div class="hint muted" style="font-size:12px;margin-top:12px">${ic('shield',12)} Only your message and the app version are sent — never your invoices or customers.</div>`,onOk:()=>{}});
  $('[data-ok]',el).className='btn';
  $$('[data-fb]',el).forEach(b=>b.onclick=async()=>{
    const msg=$('[name=fb_msg]',el).value.trim();
    if(!msg){toast('Please write your message first.');$('[name=fb_msg]',el).focus();return}
    const text=`${msg}\n\n— ${info}`,k=b.dataset.fb;
    const url=k==='em'?`mailto:${f.email}?subject=${encodeURIComponent('Eazy Invoice feedback')}&body=${encodeURIComponent(text)}`
      :`${f.github}?title=${encodeURIComponent(msg.split('\n')[0].slice(0,80))}&body=${encodeURIComponent(msg+'\n\n---\n'+info)}`;
    try{await openUrl(url);toast('Opening… thank you for your feedback!');el.remove()}catch(e){fail(e)}
  });
}

/* ------------------------------------------------------------------ customers */
function customerModal(c,onSaved,intro){
  c=c||{};
  modal({title:c.id?'Edit customer':intro?'Who is this invoice for?':'New customer',wide:1,ok:c.id?'Save changes':'Add customer',body:`
    ${intro?`<p class="muted" style="margin:0">${intro}</p>`:''}
    <div class="row c2">${field('Name','name',c.name,{req:1,ph:'Person or business name'})}${field('Company','company',c.company,{ph:'Optional'})}
    ${field('Email','email',c.email,{type:'email',ph:'For sending by e-mail'})}${field('Phone','phone',c.phone,{ph:'e.g. 012-345 6789'})}</div>
    ${field('Billing address','address',c.address,{type:'textarea'})}
    ${S.einvoice_enabled==='1'?`<div class="adv-box"><div class="adv-t">${ic('shield',14)} LHDN e-Invoice details</div>
      <div class="row c2">${field('TIN (Tax Identification No.)','tax_id',c.tax_id,{ph:'e.g. C1234567890 or IG…'})}${field('SST registration no.','sst_no',c.sst_no,{ph:'If registered'})}
      ${field('ID type','id_type',c.id_type||'BRN',{type:'select',options:[['BRN','Business reg. no. (BRN)'],['NRIC','MyKad / NRIC'],['PASSPORT','Passport'],['ARMY','Army / police ID']]})}${field('ID number','id_no',c.id_no,{ph:'e.g. 202401012345'})}</div></div>
      ${field('Private notes','notes',c.notes,{ph:'Only you can see this'})}`
    :`<div class="row c2">${field('Tax / Registration no.','tax_id',c.tax_id,{ph:'Optional'})}${field('Private notes','notes',c.notes,{ph:'Only you can see this'})}</div>
      <input type="hidden" name="id_type" value="${esc(c.id_type||'')}"><input type="hidden" name="id_no" value="${esc(c.id_no||'')}"><input type="hidden" name="sst_no" value="${esc(c.sst_no||'')}">`}`,
    onOk:async el=>{const f=formData(el);const r=await api(c.id?'PUT':'POST',c.id?'/api/customers/'+c.id:'/api/customers',f);toast(c.id?'Customer saved':'Customer added');onSaved&&onSaved(r)}});
}
async function pgCustomers(qs){
  const list=await api('GET','/api/customers');let q=qs.get('q')||'',p=qs.get('p');
  page('Customers',`<button class="btn primary" id="addC">${ic('plus',16)} New customer</button>`,`<div class="card">
    ${list.length?`<div class="toolbar"><div class="muted">${list.length} customer${list.length===1?'':'s'}</div><div class="search">${ic('search',16)}<input class="in" id="q" placeholder="Search customers…"></div></div>`:''}<div id="list"></div></div>`);
  const draw=()=>{
    const ql=q.toLowerCase();const rows=list.filter(c=>!ql||[c.name,c.company,c.email,c.phone].join(' ').toLowerCase().includes(ql));
    const pg=paged(rows,p);p=pg.p;keepPlace('customers',{q,p});
    $('#list').innerHTML=!list.length?emptyState('users','No customers yet','Add the people and businesses you bill. Their details are filled in automatically on each invoice.',`<button class="btn primary" id="addC2">${ic('plus',16)} Add your first customer</button>`)
     :!rows.length?emptyState('search','Nothing found','Try another search term.'):
     `<div class="tbl-wrap"><table class="tbl t-cust"><thead><tr><th>Name</th><th>Contact</th><th class="r">Invoices</th><th class="r">Outstanding</th><th class="r" style="width:250px"></th></tr></thead><tbody>
     ${pg.rows.map(c=>`<tr><td class="c-name"><div style="display:flex;align-items:center;gap:12px"><div class="av" style="width:36px;height:36px;flex-shrink:0;border-radius:11px;background:var(--accent-soft);color:var(--accent);display:grid;place-items:center;font-weight:700;font-size:13px">${esc(initials(c.name))}</div>
       <div style="min-width:0"><div class="strong cut">${esc(c.name)}</div><div class="muted cut" style="font-size:12.5px">${esc(c.company||'')}</div></div></div></td>
       <td class="c-con"><div class="cut">${esc(c.email||'—')}</div><div class="muted" style="font-size:12.5px">${esc(c.phone||'')}</div></td>
       <td class="r c-cnt">${c.invoice_count}</td><td class="r strong c-out" style="${c.outstanding?'color:var(--amber)':''}">${money(c.outstanding)}</td>
       <td class="r c-act" style="white-space:nowrap">${c.outstanding?`<button class="btn sm" data-soa="${c.id}" title="Send this customer a list of their unpaid invoices">${ic('send',13)} Statement</button>`:''}<a class="icon-btn" href="#/invoices/new?customer=${c.id}" title="New invoice">${ic('file',16)}</a><button class="icon-btn" data-edit="${c.id}" title="Edit">${ic('edit',16)}</button><button class="icon-btn del" data-del="${c.id}" title="Delete">${ic('trash',16)}</button></td></tr>`).join('')}</tbody></table></div>`+pg.html;
    bindPager($('#list'),x=>{p=x;draw()});
    const a2=$('#addC2');if(a2)a2.onclick=()=>customerModal(null,()=>route());
    $$('[data-edit]').forEach(b=>b.onclick=()=>customerModal(list.find(c=>c.id==b.dataset.edit),()=>route()));
    $$('[data-soa]').forEach(b=>b.onclick=()=>{const c=list.find(c=>c.id==b.dataset.soa);
      sendModal({title:'Statement for '+c.name,share:`/api/customers/${c.id}/statement/share`,pdf:`/api/customers/${c.id}/statement`,email:`/api/customers/${c.id}/statement/email`})});
    $$('[data-del]').forEach(b=>b.onclick=async()=>{const c=list.find(c=>c.id==b.dataset.del);
      if(!await confirmBox('Delete customer?',`${esc(c.name)} will be removed permanently.`))return;
      try{await api('DELETE','/api/customers/'+c.id);toast('Customer deleted');route()}catch(e){fail(e)}});
  };
  $('#addC').onclick=()=>customerModal(null,()=>route());
  const qi=$('#q');if(qi){qi.value=q;qi.oninput=e=>{q=e.target.value;p=1;draw()}}
  draw();
}

/* ------------------------------------------------------------------ reports */
// Ask where to save (Windows "Save as"), then write the file. The dialog must open before any await.
async function saveAs(name,mime,ext,desc,makeBlob){
  if(NATIVE())return nativeSave(name,await makeBlob(),desc,ext);
  let handle=null;
  if(window.showSaveFilePicker){
    try{handle=await window.showSaveFilePicker({suggestedName:name,types:[{description:desc,accept:{[mime]:[ext]}}]})}
    catch(err){if(err.name==='AbortError')return false;handle=null}
  }
  const blob=await makeBlob();
  if(handle){const ws=await handle.createWritable();await ws.write(blob);await ws.close();toast('Saved '+handle.name)}
  else{const a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download=name;document.body.appendChild(a);a.click();a.remove();
    setTimeout(()=>URL.revokeObjectURL(a.href),5000);toast('Saved '+name+' to Downloads')}
  return true;
}
const compact=c=>{const n=(c||0)/100,a=Math.abs(n);return a>=1e6?+(n/1e6).toFixed(2)+'M':a>=1e3?+(n/1e3).toFixed(1)+'k':String(+n.toFixed(0))};
const niceMax=v=>{if(v<=0)return 10000;const n=v/100,p=Math.pow(10,Math.floor(Math.log10(n))),f=n/p;return (f<=1?1:f<=2?2:f<=2.5?2.5:f<=5?5:10)*p*100};
const STATUS_COLOR={paid:'var(--green)',partial:'var(--amber)',sent:'var(--blue)',overdue:'var(--red)'};
const STATUS_NAME={paid:'Paid',partial:'Partially paid',sent:'Unpaid (not due)',overdue:'Overdue'};
const lastDay=(y,m)=>new Date(y,m,0).getDate();
const RS_KEY='eazy.reports.v1';

async function pgReports(){
  const now=new Date(),thisMonth=iso(now).slice(0,7),thisYear=now.getFullYear();
  let st={mode:'month',month:thisMonth,year:thisYear,from:addDays(today(),-29),to:today()};
  try{Object.assign(st,JSON.parse(localStorage.getItem(RS_KEY))||{})}catch(e){}
  let data=null;
  page('Reports',`<button class="btn" id="csvBtn">${ic('download',15)} Export CSV</button>`,`
    <div class="card"><div class="rbar">
      <div class="tabs" id="rMode"><button data-m="month">Monthly</button><button data-m="year">Yearly</button><button data-m="custom">Custom</button></div>
      <div class="rpick" id="rPick"></div>
      <div class="muted" id="rRange" style="margin-left:auto;font-size:13px;display:flex;align-items:center;gap:6px"></div>
    </div></div>
    <div id="rBody" style="margin-top:16px"><div class="loading" style="height:40vh"><span class="spin"></span></div></div>`);

  const range=()=>{
    if(st.mode==='month'){const [y,m]=st.month.split('-').map(Number);return [`${st.month}-01`,`${st.month}-${String(lastDay(y,m)).padStart(2,'0')}`]}
    if(st.mode==='year')return [`${st.year}-01-01`,`${st.year}-12-31`];
    return st.from<=st.to?[st.from,st.to]:[st.to,st.from];
  };
  const shiftMonth=(s,n)=>{let [y,m]=s.split('-').map(Number);m+=n;while(m<1){m+=12;y--}while(m>12){m-=12;y++}return `${y}-${String(m).padStart(2,'0')}`};
  const drawPick=()=>{
    $$('#rMode button').forEach(b=>b.classList.toggle('on',b.dataset.m===st.mode));
    const p=$('#rPick');
    if(st.mode==='month'){
      p.innerHTML=`<button class="icon-btn" data-step="-1" title="Previous month">${ic('back',16)}</button><input class="in" type="month" id="rMonth" value="${st.month}" max="${thisMonth}"><button class="icon-btn" data-step="1" title="Next month">${ic('right',16)}</button>
        ${st.month!==thisMonth?`<button class="btn sm ghost" id="rNow">This month</button>`:''}`;
      $('#rMonth').onchange=e=>{if(e.target.value){st.month=e.target.value;go()}};
      $$('[data-step]',p).forEach(b=>b.onclick=()=>{st.month=shiftMonth(st.month,+b.dataset.step);go()});
      const n=$('#rNow');if(n)n.onclick=()=>{st.month=thisMonth;go()};
    }else if(st.mode==='year'){
      const years=[];for(let y=thisYear+1;y>=thisYear-9;y--)years.push(y);
      p.innerHTML=`<button class="icon-btn" data-step="-1" title="Previous year">${ic('back',16)}</button><select class="in" id="rYear">${years.map(y=>`<option ${y==st.year?'selected':''}>${y}</option>`).join('')}</select><button class="icon-btn" data-step="1" title="Next year">${ic('right',16)}</button>
        ${st.year!=thisYear?`<button class="btn sm ghost" id="rNow">This year</button>`:''}`;
      $('#rYear').onchange=e=>{st.year=+e.target.value;go()};
      $$('[data-step]',p).forEach(b=>b.onclick=()=>{st.year=+st.year+(+b.dataset.step);go()});
      const n=$('#rNow');if(n)n.onclick=()=>{st.year=thisYear;go()};
    }else{
      const q=[['Last 7 days',6],['Last 30 days',29],['Last 90 days',89]];
      p.innerHTML=`<input class="in" type="date" id="rFrom" value="${st.from}"><span class="muted">to</span><input class="in" type="date" id="rTo" value="${st.to}">
        ${q.map(x=>`<button class="btn sm ghost" data-last="${x[1]}">${x[0]}</button>`).join('')}`;
      $('#rFrom').onchange=e=>{if(e.target.value){st.from=e.target.value;go()}};
      $('#rTo').onchange=e=>{if(e.target.value){st.to=e.target.value;go()}};
      $$('[data-last]',p).forEach(b=>b.onclick=()=>{st.to=today();st.from=addDays(st.to,-b.dataset.last);go()});
    }
  };
  const go=async()=>{
    try{localStorage.setItem(RS_KEY,JSON.stringify(st))}catch(e){}
    drawPick();
    const [f,t]=range();
    $('#rRange').innerHTML=`${ic('cal',14)} ${fmtDate(f)} – ${fmtDate(t)}`;
    try{data=await api('GET',`/api/reports?from=${f}&to=${t}`);renderReport(data)}catch(e){fail(e)}
  };
  $$('#rMode button').forEach(b=>b.onclick=()=>{st.mode=b.dataset.m;go()});
  $('#csvBtn').onclick=()=>{
    if(!data||!data.invoices.length)return toast('No invoices in this period to export.','err');
    const [f,t]=range();
    const name=st.mode==='month'?`Report ${st.month}.csv`:st.mode==='year'?`Report ${st.year}.csv`:`Report ${f} to ${t}.csv`;
    const cell=v=>{v=String(v??'');return /[",\n]/.test(v)?'"'+v.replace(/"/g,'""')+'"':v};
    const head=['Invoice','Customer','Issue date','Due date','Status','Subtotal','Discount','Tax','Total','Paid','Balance'];
    const lines=[head].concat(data.invoices.map(i=>[i.number,i.customer_name,i.issue_date,i.due_date,LABEL[i.display_status],
      fromCents(i.subtotal),fromCents(i.discount_total),fromCents(i.tax_total),fromCents(i.total),fromCents(i.paid_total),fromCents(i.balance)]));
    saveAs(name,'text/csv','.csv','CSV spreadsheet',async()=>new Blob(['﻿'+lines.map(r=>r.map(cell).join(',')).join('\r\n')],{type:'text/csv'})).catch(fail);
  };
  go();
}

function deltaHtml(cur,prev){
  if(!prev&&!cur)return `<div class="delta flat">No change vs previous period</div>`;
  if(!prev)return `<div class="delta up">New vs previous period</div>`;
  const pct=Math.round((cur-prev)/prev*100);
  if(pct===0)return `<div class="delta flat">Same as previous period</div>`;
  return `<div class="delta ${pct>0?'up':'down'}">${pct>0?'▲':'▼'} ${Math.abs(pct)}% vs previous period</div>`;
}
function renderReport(d){
  const t=d.totals;
  const kpi=(icon,bg,col,k,v,extra)=>`<div class="card stat"><div class="k"><i style="background:${bg};color:${col}">${ic(icon,16)}</i>${k}</div><div class="v">${v}</div>${extra}</div>`;
  const rate=t.invoiced?Math.round((t.invoiced-t.outstanding)/t.invoiced*100):0;
  // trend chart
  const max=niceMax(Math.max(0,...d.series.map(s=>Math.max(s.invoiced,s.received))));
  const step=Math.ceil(d.series.length/12);
  const grid=[0,.25,.5,.75,1].map(f=>`<div style="top:${(1-f)*100}%"><span>${compact(max*f)}</span></div>`).join('');
  const cols=d.series.map((s,i)=>`<div class="rcol" title="${esc(s.title)}&#10;Invoiced: ${money(s.invoiced)}&#10;Received: ${money(s.received)}"><div class="cb">
    <span class="a" style="height:${s.invoiced/max*100}%"></span><span class="b" style="height:${s.received/max*100}%"></span></div><small>${i%step===0?esc(s.label):''}</small></div>`).join('');
  // status donut
  const stTotal=d.status.reduce((a,s)=>a+s.amount,0);
  const R=54,C=2*Math.PI*R;let off=0;
  const segs=d.status.map(s=>{const len=stTotal?s.amount/stTotal*C:0;const el=`<circle r="${R}" cx="70" cy="70" fill="none" stroke="${STATUS_COLOR[s.status]||'#94a3b8'}" stroke-width="18" stroke-dasharray="${len} ${C-len}" stroke-dashoffset="${-off}"/>`;off+=len;return el}).join('');
  const donut=stTotal?`<div class="donut"><svg width="140" height="140" viewBox="0 0 140 140" style="transform:rotate(-90deg);flex-shrink:0"><circle r="${R}" cx="70" cy="70" fill="none" stroke="var(--line-2)" stroke-width="18"/>${segs}</svg>
      <div class="lg">${d.status.map(s=>`<div><i style="background:${STATUS_COLOR[s.status]}"></i>${STATUS_NAME[s.status]||s.status} <span class="muted">(${s.count})</span><b>${money(s.amount)}</b></div>`).join('')}
      <div style="border-top:1px solid var(--line-2);padding-top:9px">Collected <b>${rate}%</b></div></div></div>`:'<div class="muted" style="padding:20px 0">No invoices in this period.</div>';
  const hbars=(list,val,label,sub,empty)=>{const m=Math.max(1,...list.map(val));return list.length?list.map(x=>`<div class="hbar"><div class="t"><span>${esc(label(x))}</span><b>${money(val(x))}</b></div><div class="s">${sub(x)}</div><div class="track"><i style="width:${val(x)/m*100}%"></i></div></div>`).join(''):`<div class="muted" style="padding:20px 0">${empty}</div>`};
  $('#rBody').innerHTML=`
    <div class="stats">
      ${kpi('file','var(--blue-soft)','var(--blue)','Invoiced',money(t.invoiced),deltaHtml(t.invoiced,t.prev_invoiced)+`<div class="d">${t.count} invoice${t.count===1?'':'s'} · avg ${money(t.avg)}</div>`)}
      ${kpi('trend','var(--green-soft)','var(--green)','Received',money(t.received),deltaHtml(t.received,t.prev_received)+`<div class="d">Payments dated in this period</div>`)}
      ${kpi('wallet','var(--amber-soft)','var(--amber)','Still unpaid',money(t.outstanding),`<div class="d" style="margin-top:4px">From invoices issued in this period</div>`)}
      ${kpi('chart','var(--accent-soft)','var(--accent)','Tax collected',money(t.tax),`<div class="d" style="margin-top:4px">${esc(S.tax_label||'Tax')} · discounts given ${money(t.discount)}</div>`)}
    </div>
    <div class="card" style="margin-top:16px"><div class="card-h"><h3>Invoiced vs received <span class="muted" style="font-weight:500;font-size:13px">· by ${d.range.granularity}</span></h3>
      <div class="legend"><span><i style="background:color-mix(in srgb,var(--accent) 24%,#fff)"></i>Invoiced</span><span><i style="background:var(--accent)"></i>Received</span></div></div>
      <div class="card-b"><div class="rchart"><div class="rgrid">${grid}</div><div class="rcols">${cols}</div></div></div></div>
    <div class="grid-eq">
      <div class="card"><div class="card-h"><h3>Invoice status</h3></div><div class="card-b">${donut}</div></div>
      <div class="card"><div class="card-h"><h3>Top customers</h3></div><div class="card-b" style="padding-top:8px">
        ${hbars(d.customers,x=>x.invoiced,x=>x.name,x=>`${x.count} invoice${x.count===1?'':'s'}${x.balance?` · <span style="color:var(--amber)">${money(x.balance)} unpaid</span>`:''}`,'No customers billed in this period.')}</div></div>
      <div class="card"><div class="card-h"><h3>Top items</h3></div><div class="card-b" style="padding-top:8px">
        ${hbars(d.items,x=>x.amount,x=>x.description,x=>`Qty ${+(+x.qty).toFixed(2)} · on ${x.invoices} invoice${x.invoices===1?'':'s'}`,'No items sold in this period.')}</div></div>
      <div class="card"><div class="card-h"><h3>Payments by method</h3></div><div class="card-b" style="padding-top:8px">
        ${hbars(d.methods,x=>x.amount,x=>x.method,x=>`${x.count} payment${x.count===1?'':'s'}`,'No payments received in this period.')}</div></div>
    </div>
    <div class="card" style="margin-top:16px"><div class="card-h" style="padding-bottom:14px"><h3>Invoices in this period</h3><span class="muted" style="font-size:13px">Drafts and void invoices are not counted</span></div>
      ${d.invoices.length?'<div id="rList"></div>':emptyState('chart','No invoices in this period','Pick another month or year, or choose a custom date range.')}</div>`;
  if($('#rList')){const all=d.invoices.slice().reverse();const draw=p=>{const pg=paged(all,p);$('#rList').innerHTML=invTable(pg.rows)+pg.html;bindRows();bindPager($('#rList'),draw)};draw(1)}
}

/* ------------------------------------------------------------------ items */
function productModal(p){
  p=p||{};
  modal({title:p.id?'Edit item':'New item',ok:p.id?'Save changes':'Add item',body:`
    ${field('Name','name',p.name,{req:1,ph:'e.g. Website design'})}
    ${field('Description','description',p.description,{type:'textarea',ph:'Shown under the item name on invoices (optional)'})}
    <div class="row c2">${field('Price ('+S.currency_symbol+')','price',fromCents(p.price||0),{attrs:'inputmode="decimal"'})}${field('Unit','unit',p.unit,{ph:'e.g. hour, pcs, month'})}</div>
    ${S.einvoice_enabled==='1'?field('e-Invoice classification code','class_code',p.class_code||'',{ph:S.default_class_code||'022',hint:'LHDN classification (3 digits). Leave empty to use '+esc(S.default_class_code||'022')+'.'})
      :`<input type="hidden" name="class_code" value="${esc(p.class_code||'')}">`}`,
    onOk:async el=>{const f=formData(el);f.price=toCents(f.price);await api(p.id?'PUT':'POST',p.id?'/api/products/'+p.id:'/api/products',f);toast(p.id?'Item saved':'Item added');route()}});
}
async function pgItems(qs){
  const list=await api('GET','/api/products'),pg=paged(list,qs.get('p'));keepPlace('items',{p:pg.p});
  page('Items',`<button class="btn primary" id="addP">${ic('plus',16)} New item</button>`,`<div class="card">${!list.length?emptyState('box','No saved items yet','Save the products and services you sell often, then pick them while creating an invoice.',`<button class="btn primary" id="addP2">${ic('plus',16)} Add your first item</button>`):
   `<div class="tbl-wrap"><table class="tbl t-item"><thead><tr><th>Item</th><th>Unit</th><th class="r">Price</th><th class="r" style="width:110px"></th></tr></thead><tbody>
   ${pg.rows.map(p=>`<tr><td class="c-name"><div class="strong">${esc(p.name)}</div><div class="muted" style="font-size:12.5px;white-space:pre-line">${esc(p.description)}</div></td><td class="muted c-unit">${esc(p.unit||'—')}</td><td class="r strong c-price">${money(p.price)}</td>
   <td class="r c-act"><button class="icon-btn" data-edit="${p.id}" title="Edit">${ic('edit',16)}</button><button class="icon-btn del" data-del="${p.id}" title="Delete">${ic('trash',16)}</button></td></tr>`).join('')}</tbody></table></div>${pg.html}`}</div>`);
  bindPager($('#main'),x=>{keepPlace('items',{p:x});route()});
  [$('#addP'),$('#addP2')].forEach(b=>b&&(b.onclick=()=>productModal()));
  $$('[data-edit]').forEach(b=>b.onclick=()=>productModal(list.find(p=>p.id==b.dataset.edit)));
  $$('[data-del]').forEach(b=>b.onclick=async()=>{if(!await confirmBox('Delete item?','Existing invoices are not affected.'))return;
    try{await api('DELETE','/api/products/'+b.dataset.del);toast('Item deleted');route()}catch(e){fail(e)}});
}

/* ------------------------------------------------------------------ recurring invoices and reminders */
const EVERY={w1:'Every week',w2:'Every 2 weeks',m1:'Every month',m2:'Every 2 months',m3:'Every 3 months',m6:'Every 6 months',m12:'Every year'};
const STAGE=x=>x==='invoice'?'Invoice':x==='before'?'Before the due date':x==='due'?'On the due date':'Overdue reminder';
const fmtUtc=t=>{if(!t)return '';const d=new Date(t.replace(' ','T')+'Z');return `${fmtDate(iso(d))}, ${String(d.getHours()).padStart(2,'0')}:${String(d.getMinutes()).padStart(2,'0')}`};
const addMonths=(s,n)=>{const [y,m,d]=s.split('-').map(Number),t=new Date(y,m-1+n,1);return iso(new Date(t.getFullYear(),t.getMonth(),Math.min(d,lastDay(t.getFullYear(),t.getMonth()+1))))};
const FULL_MONTHS=[['January','February','March','April','May','June','July','August','September','October','November','December'],['Januari','Februari','Mac','April','Mei','Jun','Julai','Ogos','September','Oktober','November','Disember']];
// "Rent December 2026" on the invoice of that month becomes "Rent {month}", so that every new invoice names its own month
function monthToken(txt,d){
  if(!txt||!d)return txt||'';const [y,m]=d.split('-').map(Number);
  return [...FULL_MONTHS.map(l=>`${l[m-1]} ${y}`),`${y}年${m}月`].reduce((t,x)=>t.split(x).join('{month}'),txt);
}
async function copyText(txt){
  try{await navigator.clipboard.writeText(txt)}
  catch(e){const t=document.createElement('textarea');t.value=txt;t.style.cssText='position:fixed;opacity:0';(document.querySelector('.overlay')||document.body).appendChild(t);t.select();const ok=document.execCommand('copy');t.remove();if(!ok)throw new Error('Could not copy. Select the text and copy it yourself.')}
}
const hereNote=()=>`<div class="note-bar"><div><b>Automatic tasks are paused here</b><span>This data came from another computer or website. Turn it on here only if the other one no longer runs, otherwise customers get everything twice.</span></div><button class="btn sm" id="takeOver">Run here</button></div>`;
function bindHere(){const b=$('#takeOver');if(b)b.onclick=async()=>{try{await api('POST','/api/automation/here');toast('Automatic tasks now run here');route()}catch(e){fail(e)}}}
async function pgRecurring(){
  const d=await api('GET','/api/recurring'),list=d.rows;
  page('Recurring invoices',`<a class="btn primary" href="#/recurring/new">${ic('plus',16)} New recurring invoice</a>`,`${d.here||!list.length?'':hereNote()}<div class="card">${!list.length?emptyState('repeat','Nothing repeats yet','For rent, monthly fees and maintenance: set it up once, and the invoice is made on its date. It can be sent by e-mail too.',`<a class="btn primary" href="#/recurring/new">${ic('plus',16)} New recurring invoice</a>`):
   `<div class="tbl-wrap"><table class="tbl t-rec"><thead><tr><th>Customer</th><th>Repeats</th><th>Next invoice</th><th class="r">Amount</th><th>Status</th><th class="r" style="width:120px"></th></tr></thead><tbody>
   ${list.map(x=>`<tr class="click" data-go="#/recurring/${x.id}"><td class="c-name"><div class="strong cut">${esc(x.customer_name)}</div><div class="muted cut" style="font-size:12.5px">${esc(x.items[0].description)}</div></td>
     <td class="c-ev">${EVERY[x.every]}</td><td class="c-next muted">${x.ended?'':`<span class="ml">Next invoice</span> ${fmtDate(x.next_date)}`}</td><td class="r strong c-amt">${money(x.total)}</td>
     <td class="c-st">${x.ended?'<span class="chip s-draft">Ended</span>':x.active?`<span class="chip s-paid">${x.auto_send?'Sent automatically':'Saved as draft'}</span>`:'<span class="chip s-draft">Paused</span>'}</td>
     <td class="r c-act">${x.ended?'':`<button class="btn sm" data-pause="${x.id}">${x.active?'Pause':'Resume'}</button>`}<button class="icon-btn del" data-del="${x.id}" title="Delete">${ic('trash',16)}</button></td></tr>`).join('')}</tbody></table></div>`}</div>`);
  bindHere();bindRows();
  $$('[data-pause]').forEach(b=>b.onclick=async e=>{e.stopPropagation();const x=list.find(y=>y.id==b.dataset.pause);
    try{await api('POST',`/api/recurring/${x.id}/active`,{active:!x.active});toast(x.active?'Paused':'Resumed');route()}catch(err){fail(err)}});
  $$('[data-del]').forEach(b=>b.onclick=async e=>{e.stopPropagation();if(!await confirmBox('Delete this recurring invoice?','No new invoices are made. The ones already made stay.'))return;
    try{await api('DELETE','/api/recurring/'+b.dataset.del);toast('Recurring invoice deleted');route()}catch(err){fail(err)}});
}
// Settings: saved as soon as something is changed
function autoCard(sw){
  const sel=(name,opts)=>`<select class="in" data-auto="${name}">${opts.map(o=>`<option value="${o[0]}" ${o[0]===S[name]?'selected':''}>${o[1]}</option>`).join('')}</select>`;
  const days=n=>n===1?'1 day':n+' days';
  return `<div class="card set-sec" id="auto"><div class="card-h"><div><h3>Automatic reminders</h3><div class="desc">Customers who have not paid get a friendly e-mail with the invoice attached. You do not have to do anything.</div></div></div><div class="card-b">
    ${sw('remind_on',S.remind_on==='1','Send reminders automatically','Counts from the day you turn it on. Nothing is sent about older due dates, and reminders stop when you record the payment.')}
    <div id="remBox" ${S.remind_on==='1'?'':'hidden'}><div class="row c2">
      <div class="f"><label>Before the due date</label>${sel('remind_before',[['0','No reminder'],...[1,2,3,5,7,14].map(n=>[String(n),days(n)+' before'])])}</div>
      <div class="f"><label>On the due date</label>${sel('remind_due',[['1','Send a reminder'],['0','No reminder']])}</div>
      <div class="f"><label>When it is overdue</label>${sel('remind_every',[['0','No reminder'],...[3,5,7,14,30].map(n=>[String(n),'Every '+days(n)])])}</div>
      <div class="f"><label>Overdue reminders per invoice</label>${sel('remind_max',[1,2,3,4,5,8,10].map(n=>[String(n),'At most '+n]))}</div>
      <div class="f"><label>Send from</label>${sel('remind_hour',[7,8,9,10,11,12,14,16,18].map(n=>[String(n),String(n).padStart(2,'0')+':00']))}</div></div></div>
    ${WEB?sw('online_link',S.online_link==='1','Online page for each invoice','Messages to customers get a link. They can view the invoice on their phone, download the PDF and copy your payment details. Only people with the link can open it.'):''}
    <div id="autoInfo"></div></div></div>`;
}
async function drawAuto(){
  let d;try{d=await api('GET','/api/automation')}catch(e){return}
  const box=$('#autoInfo');if(!box)return;
  const line=(l,r)=>`<div class="kv"><span>${l}</span><b>${r}</b></div>`,who=x=>`<a href="#/invoices/${x.invoice_id}" data-raw>${esc(x.number)} · ${esc(x.customer_name)}</a>`;
  box.innerHTML=(d.here?'':hereNote())
    +(S.remind_on==='1'?`<div class="adv-t">Next 14 days</div>${d.next.length?d.next.map(x=>line(who(x),fmtDate(x.date))).join('')+(d.next_count>d.next.length?`<div class="muted" style="font-size:13px">and ${d.next_count-d.next.length} more</div>`:''):'<div class="muted" style="font-size:13px">No reminders planned.</div>'}
      ${d.no_email?`<div class="muted" style="font-size:13px;margin-top:6px">${d.no_email} more without a customer e-mail address: no reminder is sent.</div>`:''}`:'')
    +(d.log.length?`<div class="adv-t" style="margin-top:14px">Last automatic e-mails</div>${d.log.map(x=>line(who(x),x.status==='sent'?fmtUtc(x.updated_at):x.status==='failed'?'<span style="color:var(--red)">Failed</span>':'Waiting')).join('')}`:'')
    +(WEB?`<details class="mail-man" style="margin-top:8px" ${d.cron.last?'':'open'}><summary>${d.cron.last?'Runs on time':'Run on time, also when nobody opens the site'}</summary><div>
      <div class="muted" style="font-size:13px">${d.cron.last?`Last run: ${fmtUtc(new Date(d.cron.last*1000).toISOString().slice(0,19).replace('T',' '))}`:'Without this, reminders and recurring invoices wait until you open Eazy Invoice.'}</div>
      <div class="f"><label>One command for the terminal of your server</label><div class="copy-row"><input class="in" readonly id="cronCmd" value="${esc(cronCmd(d.cron.url))}"><button class="btn" type="button" id="cronCopy">${ic('copy',15)} Copy</button></div>
      <div class="hint">Or add a cron job in your hosting panel that opens this address every 15 minutes. Keep it private.</div><input class="in" readonly value="${esc(d.cron.url)}" onclick="this.select()"></div></div></details>`:`<div class="muted" style="font-size:13px;margin-top:10px">Reminders and recurring invoices run while Eazy Invoice is open on this computer.</div>`);
  bindHere();
  const c=$('#cronCopy');if(c)c.onclick=()=>copyText($('#cronCmd').value).then(()=>toast('Copied'),fail);
}
const cronCmd=u=>`(crontab -l 2>/dev/null | grep -vF '${u}'; echo '*/15 * * * * curl -fsS "${u}" >/dev/null 2>&1') | crontab -`;
function bindAuto(){
  const save=async(k,v)=>{try{S=await api('PUT','/api/settings',{[k]:v});toast('Settings saved');drawAuto()}catch(e){fail(e)}};
  $$('[data-auto]').forEach(x=>x.onchange=()=>save(x.dataset.auto,x.value));
  $('[name=remind_on]').onchange=async e=>{const on=e.target.checked;
    if(on&&!(S.smtp_host&&S.has_smtp_pass)){e.target.checked=false;toast('Connect your e-mail first, then turn on reminders.','err');$('#mail').scrollIntoView({behavior:'smooth'});return}
    await save('remind_on',on?'1':'0');$('#remBox').hidden=S.remind_on!=='1'};
  const o=$('[name=online_link]');if(o)o.onchange=()=>save('online_link',o.checked?'1':'0');
  drawAuto();
}

/* ------------------------------------------------------------------ settings */
const CURRENCIES=[['MYR','RM','Malaysian Ringgit'],['SGD','S$','Singapore Dollar'],['USD','$','US Dollar'],['EUR','€','Euro'],['GBP','£','British Pound'],['CNY','¥','Chinese Yuan'],
 ['HKD','HK$','Hong Kong Dollar'],['TWD','NT$','New Taiwan Dollar'],['AUD','A$','Australian Dollar'],['IDR','Rp','Indonesian Rupiah'],['THB','฿','Thai Baht'],['PHP','₱','Philippine Peso'],['JPY','¥','Japanese Yen'],['INR','₹','Indian Rupee']];
const ACCENTS=['#035e57','#5b5bd6','#2563eb','#0891b2','#059669','#65a30d','#d97706','#e11d48','#db2777','#7c3aed','#0f172a'];
function readLogo(file){
  return new Promise((res,rej)=>{
    if(!file)return res('');if(!file.type.startsWith('image/'))return rej(new Error('Please choose an image file.'));
    const fr=new FileReader();fr.onload=()=>{const img=new Image();img.onload=()=>{const m=600,k=Math.min(1,m/Math.max(img.width,img.height));
      const c=document.createElement('canvas');c.width=Math.round(img.width*k);c.height=Math.round(img.height*k);c.getContext('2d').drawImage(img,0,0,c.width,c.height);res(c.toDataURL('image/png'))};
      img.onerror=()=>rej(new Error('That image could not be read.'));img.src=fr.result};fr.readAsDataURL(file);
  });
}
const DOC_STYLE_LIST=[['classic','Classic'],['minimal','Minimal'],['bold','Bold']];
function styleCards(cur){return `<div class="st-pick">${DOC_STYLE_LIST.map(x=>`<button type="button" data-style="${x[0]}" class="${x[0]===(cur||'classic')?'on':''}"><span class="st-thumb ${x[0]}"><span class="h"><b></b><em></em></span><span class="p"></span><i style="width:80%"></i><i style="width:60%"></i><span class="t"></span></span>${x[1]}</button>`).join('')}</div>`}
function currencySelect(cur){return `<select class="in" name="currency">${CURRENCIES.map(c=>`<option value="${c[0]}" data-sym="${esc(c[1])}" ${c[0]===cur?'selected':''}>${c[0]} — ${c[2]}</option>`).join('')}${CURRENCIES.some(c=>c[0]===cur)?'':`<option value="${esc(cur)}" selected>${esc(cur)}</option>`}</select>`}
async function pgSettings(){
  S=await api('GET','/api/settings');let logo=S.logo;
  const ei=S.einvoice_enabled==='1';
  const sw=(name,on,title,desc)=>`<div class="opt"><div><b>${title}</b><span>${desc}</span></div><label class="switch"><input type="checkbox" name="${name}" ${on?'checked':''}><span></span></label></div>`;
  page('Settings','',`<div class="set-grid"><nav class="set-nav"><a href="javascript:void 0" data-to="biz">Business profile</a><a href="javascript:void 0" data-to="inv">Invoices &amp; numbering</a><a href="javascript:void 0" data-to="mail">E-mail sending</a><a href="javascript:void 0" data-to="lang">Language</a><a href="javascript:void 0" data-to="look">Appearance</a><a href="javascript:void 0" data-to="auto">Automatic reminders</a><a href="javascript:void 0" data-to="cos">Companies</a><a href="javascript:void 0" data-to="sec">Security</a><a href="javascript:void 0" data-to="data">Data &amp; export</a><a href="javascript:void 0" data-to="about">Updates &amp; help</a></nav>
  <div id="setForm">
   <div class="card set-sec" id="biz"><div class="card-h"><div><h3>Business profile</h3><div class="desc">Shown at the top of every invoice, receipt and delivery order.</div></div></div><div class="card-b">
     <div class="f"><label>Logo</label><div class="logo-drop"><div class="prev" id="logoPrev">${logo?`<img src="${esc(logo)}">`:ic('image',22)}</div>
       <div style="display:flex;gap:8px"><label class="btn sm" style="cursor:pointer">${ic('image',14)} Upload<input type="file" accept="image/*" id="logoIn" hidden></label><button class="btn sm ghost" id="logoRm" ${logo?'':'hidden'}>Remove</button></div></div></div>
     <div class="row c2">${field('Business name','company_name',S.company_name,{req:1})}${field('Registration no.','company_reg',S.company_reg,{ph:'e.g. SSM number'})}
     ${field('Email','company_email',S.company_email,{type:'email'})}${field('Phone','company_phone',S.company_phone)}
     ${field('Website','company_website',S.company_website)}${field(ei?'TIN (Tax Identification No.)':'Tax ID','company_tax_id',S.company_tax_id,{ph:ei?'e.g. C1234567890':'e.g. SST / GST number'})}</div>
     ${field('Address','company_address',S.company_address,{type:'textarea'})}
     ${sw('einvoice_enabled',ei,'LHDN e-Invoice details','Turn on if you need to issue e-Invoices in Malaysia. Adds the extra fields MyInvois asks for.')}
     <div class="adv-box" id="eiBox" ${ei?'':'hidden'}><div class="adv-t">${ic('shield',14)} e-Invoice details <span class="muted" style="font-weight:400">— Eazy Invoice collects these; it does not submit to MyInvois</span></div>
       <div class="row c2">${field('SST registration no.','company_sst_no',S.company_sst_no,{ph:'If registered'})}${field('MSIC code','company_msic',S.company_msic,{ph:'5 digits, e.g. 47190'})}
       ${field('Business activity description','company_activity',S.company_activity,{ph:'e.g. Retail sale of general goods'})}${field('Default classification code','default_class_code',S.default_class_code,{ph:'022',hint:'Used for items without their own code. 022 = Others.'})}</div></div>
   </div></div>
   <div class="card set-sec" id="inv"><div class="card-h"><div><h3>Invoices &amp; numbering</h3><div class="desc">Used when you create a new invoice. You can change them on each invoice.</div></div></div><div class="card-b">
     <div class="row c3"><div class="f"><label>Currency</label>${currencySelect(S.currency)}</div>${field('Currency symbol','currency_symbol',S.currency_symbol)}${field('Payment due (days)','default_due_days',S.default_due_days,{type:'number',attrs:'min="0"'})}
     ${field('Tax name','tax_label',S.tax_label,{ph:'SST, GST, VAT…'})}${field('Default tax rate (%)','default_tax_rate',S.default_tax_rate,{type:'number',attrs:'step="0.01" min="0"'})}<div></div></div>
     ${field('Payment details','payment_info',S.payment_info,{type:'textarea',ph:'Bank name, account name and number, DuitNow / PayNow…',hint:'Filled in on every new invoice. You can still change it on each invoice.'})}
     <div class="row c2">${field('Default notes','default_notes',S.default_notes,{type:'textarea'})}${field('Default terms','default_terms',S.default_terms,{type:'textarea'})}</div>
     <div class="adv-t" style="margin-top:4px">Numbering</div>
     <div class="row c3">${field('Invoice prefix','invoice_prefix',S.invoice_prefix,{hint:'INV- → INV-0001'})}${field('Next invoice no.','next_number',S.next_number,{type:'number',attrs:'min="1"'})}${field('Digits','number_padding',S.number_padding,{type:'number',attrs:'min="1" max="10"'})}
     ${field('Receipt prefix','receipt_prefix',S.receipt_prefix)}${field('Next receipt no.','next_receipt',S.next_receipt,{type:'number',attrs:'min="1"'})}<div></div>
     ${field('Delivery order prefix','do_prefix',S.do_prefix)}${field('Next delivery order no.','next_do',S.next_do,{type:'number',attrs:'min="1"'})}<div></div></div>
   </div></div>
   ${mailCard()}
   <div class="card set-sec" id="lang"><div class="card-h"><div><h3>Language · Bahasa · 语言</h3><div class="desc">The app and your documents can use different languages.</div></div></div><div class="card-b">
     <div class="row c2"><div class="f"><label>App language</label><select class="in" name="lang" data-raw>${LANGS.map(l=>`<option value="${l[0]}" ${l[0]===(S.lang||'en')?'selected':''}>${l[1]}</option>`).join('')}</select></div>
       <div class="f"><label>Documents &amp; messages to customers</label><select class="in" name="doc_lang" data-raw>${LANGS.map(l=>`<option value="${l[0]}" ${l[0]===(S.doc_lang||'en')?'selected':''}>${l[1]}</option>`).join('')}</select>
       <div class="hint">Invoices, receipts, delivery orders and e-mail messages.</div></div></div>
   </div></div>
   <div class="card set-sec" id="look"><div class="card-h"><div><h3>Appearance</h3><div class="desc">Invoice style and accent colour for the app and your documents.</div></div></div><div class="card-b">
     <div class="f"><label>Invoice style</label><div id="stSet">${styleCards(S.doc_style)}</div><input type="hidden" name="doc_style" value="${esc(S.doc_style||'classic')}"></div>
     <div class="f" style="margin-bottom:0"><label>Colour</label>
     <div class="swatches" id="sw">${ACCENTS.map(c=>`<button data-c="${c}" style="background:${c}" class="${c===S.accent?'on':''}" title="${c}"></button>`).join('')}
       <label class="btn sm" style="margin-left:6px">Custom <input type="color" id="customC" value="${esc(S.accent)}" style="width:22px;height:22px;border:0;padding:0;background:none"></label></div>
     <input type="hidden" name="accent" value="${esc(S.accent)}"></div>
   </div></div>
   <div class="save-row"><button class="btn primary" id="saveSet">${ic('check',16)} Save settings</button></div>
  </div>
   <div></div><div>
   ${autoCard(sw)}
   <div class="card set-sec" id="cos"><div class="card-h"><div><h3>Companies</h3><div class="desc">Each company has its own invoices, customers, numbering and settings. Switch from the bottom-left corner.</div></div>
     <button class="btn sm" id="coAdd">${ic('plus',14)} Add a company</button></div><div class="card-b"><div id="coList"><span class="spin"></span></div></div></div>
   <div class="card set-sec" id="sec"><div class="card-h"><div><h3>Security</h3><div class="desc">${WEB?'Your login for this website. Use a password that is hard to guess, because this page is on the internet.':S.has_password?'A password is required each time you open Eazy Invoice.':'No password — anyone using this computer can open Eazy Invoice.'}</div></div>${S.has_password?'<span class="chip s-paid">Protected</span>':'<span class="chip s-draft">Off</span>'}</div><div class="card-b">
     ${WEB?`<div class="kv" style="padding-top:0"><span>Username</span><b data-raw>${esc(S.username)}</b></div>`:''}
    <div style="display:flex;gap:8px;flex-wrap:wrap">${S.has_password?`<button class="btn" id="pwChange">${ic('lock',15)} Change password</button>${WEB?`<button class="btn" id="unChange">${ic('users',15)} Change username</button><button class="btn" id="setLogout">${ic('power',15)} Log out</button>`:'<button class="btn danger" id="pwRemove">Remove password</button>'}`:`<button class="btn" id="pwSet">${ic('shield',15)} Set a password</button>`}</div>
   </div></div>
   <div class="card set-sec" id="data"><div class="card-h"><div><h3>Data &amp; export</h3><div class="desc">${WEB?'Everything is stored on your own web hosting. Download a backup now and then and keep it on your computer.':'Everything is stored on this computer in one SQLite file.'}</div></div></div><div class="card-b">
     ${WEB?'':`<div class="f"><label>Data file</label><input class="in" readonly value="${esc(S.db_path)}" onclick="this.select()">
       <div class="hint">Kept in this folder no matter where the app is, so you can move or replace the app safely. A copy is also saved automatically every day (last 14 days) in the <b>backups</b> folder.</div></div>`}
     <div style="display:flex;gap:8px;flex-wrap:wrap"><button class="btn" id="bkBtn">${ic('db',15)} Download backup</button>
       <button class="btn" id="restoreBtn">${ic('undo',15)} Restore from backup…</button>${WEB?'':'<button class="btn ghost" id="openDir">Open data folder</button>'}
       ${WEB?`<button class="btn" id="craterBtn">${ic('download',15)} Import from Crater…</button>`:''}</div>
     ${WEB?`<div class="muted" style="font-size:12px;margin-top:10px">Stored in ${esc(S.storage)}. A backup is also saved on the server every day you use it (last 14 days). Backup files work in the Windows app too.</div>`:''}
     <div class="adv-t" style="margin-top:6px">Export to Excel (CSV)</div>
     <div style="display:flex;gap:8px;flex-wrap:wrap">${[['invoices','Invoices'],['items','Invoice lines'],['payments','Payments & receipts'],['customers','Customers']].map(x=>`<button class="btn sm" data-exp="${x[0]}">${ic('sheet',14)} ${x[1]}</button>`).join('')}</div>
   </div></div>
   <div class="card set-sec" id="about"><div class="card-h"><div><h3>Updates &amp; help</h3><div class="desc">Eazy Invoice ${esc(S.version)} · free and open source</div></div></div><div class="card-b">
     ${S.tray?sw('close_to_tray',S.close_to_tray!=='0','Keep running in the tray when I close the window','The close button hides Eazy Invoice next to the clock. Right-click its icon there and choose Quit to close it completely.'):''}
     ${sw('update_check',S.update_check!=='0','Check for updates automatically','Looks for a new version when the app opens. Your data is backed up before every update.')}
     <div style="display:flex;gap:8px;flex-wrap:wrap"><button class="btn" id="updBtn">${ic('refresh',15)} Check for updates now</button>
       ${S.guide_dismissed==='1'?`<button class="btn ghost" id="guideBack">${ic('help',15)} Show the Get-started checklist</button>`:''}</div>
   </div></div>
   <div class="card set-sec" id="reset"><div class="card-h"><div><h3>Reset Eazy Invoice</h3><div class="desc">Start again like a new install. Every company is moved to the deleted-companies folder (nothing is erased), and the set-up screen offers to bring it back.</div></div></div><div class="card-b">
     <div><button class="btn danger" id="resetBtn">${ic('undo',15)} Reset Eazy Invoice…</button></div></div></div></div></div>`);
  $$('[data-to]').forEach(a=>a.onclick=()=>document.getElementById(a.dataset.to).scrollIntoView({behavior:'smooth'}));
  const cur=$('[name=currency]');cur.onchange=()=>{$('[name=currency_symbol]').value=cur.selectedOptions[0].dataset.sym||cur.value};
  $('#logoIn').onchange=async e=>{try{logo=await readLogo(e.target.files[0]);$('#logoPrev').innerHTML=`<img src="${logo}">`;$('#logoRm').hidden=false}catch(err){fail(err)}};
  $('#logoRm').onclick=()=>{logo='';$('#logoPrev').innerHTML=ic('image',22);$('#logoRm').hidden=true};
  $('[name=einvoice_enabled]').onchange=e=>{$('#eiBox').hidden=!e.target.checked};
  const pick=c=>{$('[name=accent]').value=c;applyAccent(c);$$('#sw button').forEach(b=>b.classList.toggle('on',b.dataset.c===c))};
  $$('#sw button').forEach(b=>b.onclick=()=>pick(b.dataset.c));
  $$('#stSet [data-style]').forEach(b=>b.onclick=()=>{$('[name=doc_style]').value=b.dataset.style;$$('#stSet [data-style]').forEach(x=>x.classList.toggle('on',x===b))});
  $('#customC').oninput=e=>pick(e.target.value);
  const collect=()=>{const f=formData($('#setForm'));f.logo=logo;f.einvoice_enabled=f.einvoice_enabled?'1':'0';return f};
  const saveAll=async()=>{const f=collect();if(!f.company_name.trim())throw new Error('Business name is required.');S=await api('PUT','/api/settings',f);applyAccent()};
  $('#saveSet').onclick=async e=>{
    const btn=e.currentTarget;btn.disabled=true;
    const langBefore=S.lang||'en';
    try{await saveAll();if((S.lang||'en')!==langBefore){location.reload();return}toast('Settings saved');renderShell();route()}catch(err){fail(err)}finally{btn.disabled=false}
  };
  bindMail(saveAll);bindAuto();
  const ct=$('[name=close_to_tray]');if(ct)ct.onchange=async e=>{try{S=await api('PUT','/api/settings',{close_to_tray:e.target.checked?'1':'0'});toast(e.target.checked?'Closing the window keeps Eazy Invoice in the tray':'Closing the window quits Eazy Invoice')}catch(err){fail(err)}};
  $('[name=update_check]').onchange=async e=>{try{S=await api('PUT','/api/settings',{update_check:e.target.checked?'1':'0'});toast(e.target.checked?'Automatic update checks on':'Automatic update checks off')}catch(err){fail(err)}};
  $('#updBtn').onclick=e=>checkUpdatesNow(e.currentTarget);
  $('#coAdd').onclick=addCompany;companiesCard();$('#resetBtn').onclick=resetApp;
  {const qs=new URLSearchParams(location.hash.split('?')[1]||'');const sec=qs.get('sec');if(sec&&document.getElementById(sec))setTimeout(()=>document.getElementById(sec).scrollIntoView({behavior:'smooth'}),80)}
  const gb=$('#guideBack');if(gb)gb.onclick=async()=>{try{await api('POST','/api/guide',{dismissed:false});location.hash='#/dashboard'}catch(e){fail(e)}};
  $$('[data-exp]').forEach(b=>b.onclick=()=>exportCsv(b.dataset.exp));
  const pwModal=(mode)=>modal({title:mode==='set'?'Set a password':mode==='change'?'Change password':'Remove password',ok:mode==='remove'?'Remove password':'Save password',danger:mode==='remove',body:`
     ${mode!=='set'?field('Current password','current','',{type:'password'}):'<p>You will need this password every time you open Eazy Invoice. There is no way to recover it, so keep it somewhere safe.</p>'}
     ${mode!=='remove'?field('New password','new','',{type:'password',hint:WEB?'At least 8 characters':'At least 4 characters'})+field('Confirm new password','new2','',{type:'password'}):''}`,
     onOk:async el=>{const f=formData(el);if(mode!=='remove'&&f.new!==f.new2)throw new Error('The passwords do not match.');
       await api('POST','/api/password',{current:f.current||'',new:mode==='remove'?'':f.new});toast(mode==='remove'?'Password removed':'Password saved');S=await api('GET','/api/settings');renderShell();route()}});
  const un=$('#unChange');if(un)un.onclick=()=>modal({title:'Change username',ok:'Save username',body:
    field('Username','username',S.username,{attrs:'autocomplete="username" autocapitalize="off" maxlength="60"'})+field('Current password','current','',{type:'password',attrs:'autocomplete="current-password"'}),
    onOk:async el=>{await api('POST','/api/username',formData(el));S=await api('GET','/api/settings');toast('Username saved');route()}});
  const so=$('#setLogout');if(so)so.onclick=logOut;
  [['#pwSet','set'],['#pwChange','change'],['#pwRemove','remove']].forEach(([s,m])=>{const b=$(s);if(b)b.onclick=()=>pwModal(m)});
  $('#restoreBtn').onclick=()=>restoreBackup(true);
  if(WEB)$('#craterBtn').onclick=craterImport;
  $('#bkBtn').onclick=()=>{const d=new Date(),p=n=>String(n).padStart(2,'0');
    saveAs(`eazy-invoice-backup-${d.getFullYear()}${p(d.getMonth()+1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}.db`,'application/octet-stream','.db','Eazy Invoice backup',
      async()=>{const r=await fetch(U('/api/backup'));if(!r.ok)throw new Error('Could not create the backup.');return r.blob()}).catch(fail)};
  if(!WEB)$('#openDir').onclick=()=>api('POST','/api/open-data-folder').catch(fail);
}
// CSV export: ask where to save first (Windows "Save as"), then download.
function exportCsv(kind){
  const name=`eazy-invoice-${kind}-${today().replace(/-/g,'')}.csv`;
  return saveAs(name,'text/csv','.csv','CSV (opens in Excel)',async()=>{const r=await fetch(U('/api/export/'+kind));if(!r.ok)throw new Error('Export failed.');return r.blob()}).catch(fail);
}

/* ------------------------------------------------------------------ updates */
// Checks GitHub when the app opens, when its window is opened again and every hour (the server asks at most every 10 minutes).
// A new version pops up once per version per run; "Later" leaves the sidebar card. Never interrupts an open
// dialog or invoice editing: then it waits for the next page change.
let updInfo=null,updPopped='';
const askJobs=()=>api('POST','/api/jobs/run').catch(()=>{});  // reminders and recurring invoices that are due
if(WEB)setInterval(()=>{if(S&&S.version&&!document.hidden)askJobs()},900000);
async function autoUpdateCheck(){
  try{const u=await api('GET','/api/update/check?auto=1');if(u.available){updInfo=u;showUpdBadge();maybePopUpd()}}catch(e){}
}
function maybePopUpd(){
  if(!updInfo||updPopped===updInfo.latest||!$('#main')||$('.overlay'))return;
  if(/^#\/?invoices\/(new|\d+\/edit)/.test(location.hash))return;
  updPopped=updInfo.latest;updateModal(updInfo);
}
window.addEventListener('hashchange',()=>setTimeout(maybePopUpd,500));
setInterval(autoUpdateCheck,3600*1000);
document.addEventListener('visibilitychange',()=>{if(!document.hidden&&S.version&&$('#main'))autoUpdateCheck()});
function showUpdBadge(){
  if(!updInfo||!$('.side-foot')||$('#updCard'))return;
  const el=document.createElement('button');el.id='updCard';el.className='upd-card';
  el.innerHTML=`${ic('refresh',16)}<div><b>Update available</b><span>Version ${esc(updInfo.latest)} — click to install</span></div>`;
  el.onclick=()=>updateModal(updInfo);
  $('.side-foot').prepend(el);$('#tabMore').classList.add('dot');
}
function updateModal(u){
  modal({title:`Eazy Invoice ${u.latest} is available`,ok:u.can_install?`${ic('refresh',15)} Update now`:`${ic('download',15)} Download`,cancel:'Later',body:`
    <p style="margin-top:0">You have version ${esc(u.current)}. ${u.can_install?WEB?'The update downloads and installs by itself — about a minute. Your data is backed up first and stays exactly as it is.':'The update downloads, installs and restarts the app by itself — about a minute. Your data is backed up first and stays exactly as it is.':'Download the new version from GitHub and replace this copy. Your data stays where it is.'}</p>
    ${u.notes?`<div class="notes-box">${esc(u.notes)}</div>`:''}`,
    onOk:async()=>{
      if(!u.can_install){await openUrl(u.releases_page);return}
      const ov=document.createElement('div');ov.className='overlay';
      ov.innerHTML=`<div class="modal"><div class="m-body" style="text-align:center;padding:34px 26px"><span class="spin" style="width:28px;height:28px"></span>
        <h3 style="margin:16px 0 6px">Updating to ${esc(u.latest)}…</h3><p class="muted" id="updMsg" style="margin:0">Downloading. Please keep this window open.</p></div></div>`;
      document.body.appendChild(ov);stoppedShown=true;
      try{await api('POST','/api/update/install')}catch(e){ov.remove();stoppedShown=false;throw e}
      $('#updMsg').textContent='Installed. Restarting Eazy Invoice…';
      const t0=Date.now();
      const poll=async()=>{
        try{const r=await fetch(U('/api/ping'),{cache:'no-store'});const d=await r.json();if(d.version===u.latest){location.hash='#/dashboard';return location.reload()}}catch(e){}
        if(Date.now()-t0>120000){$('#updMsg').innerHTML='The update is installed. Please open <b>Eazy Invoice</b> again.';return}
        setTimeout(poll,1500);
      };
      setTimeout(poll,2500);
    }});
}

/* ------------------------------------------------------------------ restore */
function restoreBackup(hasData){
  const inp=document.createElement('input');inp.type='file';inp.accept='.db,.sqlite,application/octet-stream';
  inp.onchange=async()=>{
    const file=inp.files[0];if(!file)return;
    const msg=hasData?`All current data will be replaced with <b>${esc(file.name)}</b>. Your current data is first saved as a safety copy in the backups folder.`
                     :`Load your data from <b>${esc(file.name)}</b>?`;
    if(!await confirmBox('Restore from backup?',msg,'Restore',hasData))return;
    const t=toast('Restoring…');
    try{
      const r=await fetch(U('/api/restore'),{method:'POST',headers:{'X-Eazy':'1','Content-Type':'application/octet-stream'},body:file});
      const d=await r.json().catch(()=>({}));
      if(!r.ok)throw new Error(d.error||'Could not restore that file.');
      t.remove();toast(`Restored ${d.company_name||'your data'}`);
      setTimeout(()=>{location.hash='#/dashboard';location.reload()},900);
    }catch(e){t.remove();fail(e)}
  };
  inp.click();
}

/* ------------------------------------------------------------------ import from Crater (web version) */
function craterImport(){
  const cents=(c,v)=>`${esc(c.symbol)} ${(v/100).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2})}`;
  const table=(list,extra)=>list.map(c=>`<div class="cr-co"><b data-raw>${esc(c.name)}</b>
     ${[['Invoices',c.invoices],['Payments',c.payments],['Quotations',c.quotes],['Customers',c.customers],['Items',c.products],['Total invoiced',cents(c,c.total)],['Still to be paid',cents(c,c.due)]]
       .map(r=>`<div class="kv"><span>${r[0]}</span><b data-raw>${r[1]}</b></div>`).join('')}
     ${c.next?`<div class="kv"><span>Next invoice no.</span><b data-raw>${esc(c.next)}</b></div>`:''}${extra?extra(c):''}</div>`).join('');
  modal({title:'Import from Crater',ok:'Check',body:`
    <p>Customers, items, invoices, payments and estimates are copied here. Crater is only read, nothing in it changes.</p>
    <ol class="cr-steps"><li>Open Crater's folder in your hosting file manager.</li><li>Open the file named <b data-raw>.env</b> and copy everything in it.</li><li>Paste it here:</li></ol>
    <textarea class="in" name="env" rows="7" spellcheck="false" autocapitalize="off" style="font-family:monospace;font-size:13px" placeholder="DB_HOST=127.0.0.1&#10;DB_DATABASE=crater&#10;DB_USERNAME=crater&#10;DB_PASSWORD=…" data-raw></textarea>
    <div class="hint">Only the lines that start with DB_ are used, once, to read Crater. They are not saved.</div>`,
    onOk:async el=>{
      const env=$('[name=env]',el).value.split('\n').filter(l=>/^\s*(export\s+)?DB_/.test(l)).join('\n');
      const d=await api('POST','/api/crater/check',{env});
      modal({title:'Found in Crater',ok:'Import all',body:`${table(d.companies)}
        <p class="muted" style="font-size:13px">${d.into_open?'It goes into the company that is open now, which is still empty.':'It is added as a new company. What you have here now does not change.'}</p>`,
        onOk:async m=>{
          const b=$('[data-ok]',m);b.innerHTML='<span class="spin"></span> Importing…';
          let r;try{r=await api('POST','/api/crater/import',{env})}catch(e){b.textContent='Import all';throw e}
          const all=r.companies.every(c=>c.same),sum=k=>r.companies.reduce((a,c)=>a+(c.skipped[k]||0),0),un=r.companies.reduce((a,c)=>a+c.unlinked,0);
          const names=k=>r.companies.flatMap(c=>c[k]).map(esc),few=l=>l.slice(0,30).join(', ')+(l.length>30?' …':'');
          const li=(t,l)=>l.length?`<li><span>${t}</span> <span data-raw>${few(l)}</span></li>`:'';
          const notes=li('These numbers were used twice in Crater, so an ending was added:',names('renamed'))+li('Compare these with Crater, the amounts do not add up there:',names('check'))
            +(un?`<li>Payments without an invoice are written in the notes of the customer.</li>`:'')
            +(sum('expenses')?'<li>Expenses are not copied. Eazy Invoice does not have them.</li>':'')+(sum('recurring_invoices')?'<li>Recurring invoice schedules are not copied, the invoices they made are. Set up the schedules again under Recurring.</li>':'')
            +'<li>Add your logo and payment details in Settings.</li>';
          const go=()=>{location.hash='#/dashboard';location.reload()};
          const done=modal({title:all?'Import finished':'Import finished, please compare',ok:'Open Eazy Invoice',cancel:'',onOk:()=>{go();return false},
            body:`<div class="found"><div class="found-h">${ic(all?'check':'help',16)}<div><b>${all?'All totals are the same as in Crater.':'Some totals differ from Crater.'}</b></div></div></div>${table(r.companies)}<ul class="cr-steps">${notes}</ul>`});
          $$('[data-x]',done).forEach(x=>x.onclick=go);
        }});
    }});
}

/* ------------------------------------------------------------------ lock screen */
async function logOut(){try{await api('POST','/api/logout');location.reload()}catch(e){fail(e)}}
function renderLogin(st){  // web version: one login for the whole site, nothing about the business is shown before it
  const reset=!!(st&&st.can_reset);
  $('#root').innerHTML=`<div class="lock"><div class="lock-card"><div class="logo-mark">${LOGO}</div><h2>${reset?'Set a new password':'Welcome back'}</h2><p>${reset?`Your username is <b data-raw>${esc(st.username)}</b>`:'Log in to continue.'}</p>
    <form id="lf" style="display:flex;flex-direction:column;gap:12px"><input class="in" type="text" id="un" name="username" autocomplete="username" autocapitalize="off" spellcheck="false" placeholder="Username" value="${esc((st&&st.username)||'')}" ${reset?'hidden':''} style="height:46px;text-align:center;font-size:16px">
    <input class="in" type="password" id="pw" placeholder="${reset?'New password':'Password'}" autocomplete="${reset?'new-password':'current-password'}" style="height:46px;text-align:center;font-size:16px">
    ${!reset&&st&&st.username?'<div class="muted" style="font-size:12.5px;line-height:1.5">New: you now log in with a username too. It is <b data-raw>admin</b> until you change it in Settings. Your password is the same.</div>':''}
    ${reset?'<div class="muted" style="font-size:12px">At least 8 characters</div>':''}
    <button class="btn primary" style="height:46px">${ic('lock',16)} ${reset?'Save password':'Log in'}</button></form>
    ${reset?'':`<button type="button" class="linkish" id="fgt" style="margin-top:16px">Forgot your username or password?</button>
    <div class="muted" id="fgtBox" hidden style="margin-top:10px;font-size:13px;line-height:1.6;text-align:left">Open the file manager of your web hosting. In the <b>data</b> folder of Eazy Invoice, create an empty file named <b data-raw>reset-password.txt</b>, then reload this page. It shows your username and lets you set a new password. Your invoices are not touched.</div>`}
    </div></div>`;
  setTimeout(()=>{const u=$('#un'),p=$('#pw');if(p)(u.value?p:u).focus()},50);
  const fg=$('#fgt');if(fg)fg.onclick=()=>{$('#fgtBox').hidden=!$('#fgtBox').hidden};
  $('#lf').onsubmit=async e=>{e.preventDefault();const b=$('#lf button');b.disabled=true;
    try{await api('POST',reset?'/api/password-reset':'/api/login',{username:$('#un').value,password:$('#pw').value});boot()}catch(err){if(!(err instanceof Locked))toast(err.message,'err');const p=$('#pw');p&&p.select()}finally{b.disabled=false}};
}
function renderLock(st){
  if(WEB)return renderLogin(st);
  $('#root').innerHTML=`<div class="lock"><div class="lock-card"><div class="logo-mark">${LOGO}</div><h2>Welcome back</h2><p>${esc((st&&st.company_name)||S.company_name||'Eazy Invoice')} is locked.</p>
    <form id="lf" style="display:flex;flex-direction:column;gap:12px"><input class="in" type="password" id="pw" placeholder="Password" autofocus style="height:46px;text-align:center;font-size:15px">
    <button class="btn primary" style="height:46px">${ic('lock',16)} Unlock</button></form>
    <div id="lockCos"></div></div></div>`;
  setTimeout(()=>$('#pw').focus(),50);
  api('GET','/api/companies').then(d=>{const others=d.companies.filter(c=>c.onboarded&&!c.active);if(!others.length||!$('#lockCos'))return;
    $('#lockCos').innerHTML=`<div class="lock-cos"><span>Open another company</span>${others.map(c=>`<button class="btn sm ghost" data-co="${c.id}">${coAvatar(c)}<span data-raw>${esc(c.name)}</span></button>`).join('')}</div>`;
    $$('#lockCos [data-co]').forEach(b=>b.onclick=()=>switchCompany(b.dataset.co))}).catch(()=>{});
  $('#lf').onsubmit=async e=>{e.preventDefault();const b=$('#lf button');b.disabled=true;
    try{await api('POST','/api/login',{password:$('#pw').value});boot()}catch(err){toast(err.message,'err');$('#pw').select()}finally{b.disabled=false}};
}

/* ------------------------------------------------------------------ onboarding */
// Only the business name is needed to start. Everything else has sensible defaults and is asked for later,
// at the moment it matters (the "Get started" checklist on the dashboard).
function renderOnboarding(st){
  const o={company_name:'',company_address:'',company_phone:'',company_email:'',logo:'',currency:'MYR',currency_symbol:'RM',doc_style:'classic',accent:'#035e57',lang:LANG};
  applyAccent(o.accent);
  const adding=!!(st&&st.companies>1);  // a company added next to existing ones
  let found=[],shortcutDone=false;  // found = company data kept after a delete or a reset (can be brought back)
  api('GET','/api/found-data').then(d=>{found=d.found||[];if(found.length&&step===0)draw()}).catch(()=>{});
  const foundBox=()=>found.length?`<div class="found"><div class="found-h">${ic('db',16)}<div><b>${WEB?'Earlier data found':'Earlier data found on this computer'}</b><span>Bring a company back with all its invoices and customers, or start fresh below.</span></div></div>
      ${found.map(f=>`<div class="found-r"><div class="co-n"><b data-raw>${esc(f.name)}</b><small>${f.invoices} invoices · ${f.customers} customers · kept ${esc(f.date)}${f.has_password?' · Password protected':''}</small></div>
        <button type="button" class="btn sm primary" data-found="${esc(f.folder)}">${ic('undo',14)} Bring back</button></div>`).join('')}</div>`:'';
  let step=0;
  const contact=()=>[o.company_address.replace(/\s*\n\s*/g,', ').trim(),o.company_phone.trim(),o.company_email.trim()].filter(Boolean).join(' · ');
  const preview=()=>`<div class="ob-prev pv-${o.doc_style}"><div class="pv-top"><div>${o.logo?`<img src="${o.logo}" alt="">`:''}<b>${esc(o.company_name)||'<span class="muted">Your business name</span>'}</b>${contact()?`<small data-raw>${esc(contact())}</small>`:'<small>Address · phone · e-mail</small>'}</div>
      <div class="pv-title">INVOICE<small># INV-0001</small></div></div>
      <div class="pv-lines"><i style="width:70%"></i><i style="width:52%"></i><i style="width:60%"></i></div>
      <div class="pv-total"><span>Total</span><b>${esc(o.currency_symbol)} 1,250.00</b></div></div>`;
  const draw=()=>{
    const body=step===0?`
        ${adding?'':`<div class="lang-pick" data-raw>${LANGS.map(l=>`<button type="button" data-lang="${l[0]}" class="${l[0]===o.lang?'on':''}">${l[1]}</button>`).join('')}</div>`}
        ${foundBox()}
        <h2>${adding?'Add a new company':"Let's make your first invoice"}</h2>
        <p class="lead">${adding?'It gets its own invoices, customers, numbering and settings. Start with its name — the rest can come later.':"These details appear on every invoice. Only the name is required — you can change everything later in Settings."}</p>
        ${field('Business name','company_name',o.company_name,{req:1,ph:'e.g. Maju Trading',attrs:'autocomplete="organization" id="obName" data-ob'})}
        ${field('Address','company_address',o.company_address,{type:'textarea',ph:'Street, postcode, city',attrs:'rows="2" data-ob'})}
        <div class="row c2">${field('Phone','company_phone',o.company_phone,{type:'tel',ph:'e.g. 012-345 6789',attrs:'autocomplete="tel" data-ob'})}${field('E-mail','company_email',o.company_email,{type:'email',ph:'you@business.com',attrs:'autocomplete="email" data-ob'})}</div>
        <div class="row c2" style="align-items:start">
          <div class="f"><label>Logo <span class="muted" style="font-weight:400">(optional)</span></label><div class="logo-drop"><div class="prev" id="obPrev">${o.logo?`<img src="${o.logo}">`:ic('image',22)}</div>
            <label class="btn sm" style="cursor:pointer">${ic('image',14)} ${o.logo?'Change':'Upload'}<input type="file" accept="image/*" id="obLogo" hidden></label></div></div>
          <div class="f"><label>Currency</label>${currencySelect(o.currency)}</div>
        </div>
        <div class="row c2" style="align-items:start">
          <div class="f"><label>Invoice style</label>${styleCards(o.doc_style)}</div>
          <div class="f"><label>Colour</label><div class="swatches" id="obSw">${ACCENTS.map(c=>`<button type="button" data-c="${c}" style="background:${c}" class="${c===o.accent?'on':''}" title="${c}"></button>`).join('')}</div></div>
        </div>
        ${preview()}
        <button type="button" class="linkish" id="obRestore">${ic('undo',14)} Moving from another computer? Restore a backup instead</button>
        ${WEB?`<button type="button" class="linkish" id="obCrater">${ic('download',14)} Using Crater now? Bring all your invoices over</button>`:''}`
      :`<div class="done-ill">${ic('check',40)}</div><h2>You're ready${o.company_name?', '+esc(o.company_name):''}!</h2>
        <p class="lead">Your first invoice takes about a minute. A short checklist on the dashboard shows what's next — nothing is required up front.</p>
        <div class="feat">
          <div><i>${ic('file',18)}</i><b>Create</b><span>Pick a customer, add what you sold.</span></div>
          <div><i>${ic('send',18)}</i><b>Send</b><span>By e-mail or as a PDF.</span></div>
          <div><i>${ic('wallet',18)}</i><b>Get paid</b><span>Record payments, send receipts.</span></div>
          <div><i>${ic('shield',18)}</i><b>Private</b><span>${WEB?'Everything stays on your own hosting.':'Everything stays on this computer.'}</span></div>
        </div>
        ${st&&st.can_shortcut?`<button type="button" class="btn" id="obShortcut" ${shortcutDone?'disabled':''}>${shortcutDone?ic('check',15)+' Shortcut on the desktop':ic('plus',15)+' Add a shortcut to the desktop'}</button>`:''}`;
    $('#root').innerHTML=`<div class="ob"><div class="ob-card">
      <div class="ob-side"><div class="logo" style="padding:0"><div class="logo-mark">${LOGO}</div><div><b style="font-size:17px">Eazy Invoice</b><small style="color:rgba(255,255,255,.75)">Simple invoicing</small></div></div>
        <div class="ob-steps">${['Your business','Start invoicing'].map((s,i)=>`<div class="${i===step?'on':i<step?'done':''}"><i>${i<step?ic('check',14):i+1}</i>${s}</div>`).join('')}</div>
        <div class="note"><div class="my-badge"><a href="mailto:support@eazy.my" class="made-by" data-raw>Made by eazy.my</a></div>${WEB?'RM, SST, LHDN e-Invoice details and DuitNow built in. Your data stays on your own hosting.':'RM, SST, LHDN e-Invoice details and DuitNow built in. No account, no cloud — your data stays on this computer.'}</div></div>
      <div class="ob-main"><div class="ob-body" id="obBody">${body}</div>
        <div class="ob-nav">${step===1?`<button class="btn ghost" id="obDash">Go to dashboard</button>`:adding?`<button class="btn ghost" id="obCancel">${ic('back',15)} Cancel</button>`:'<span></span>'}
          <button class="btn primary" id="obNext" style="height:44px;padding:0 22px">${step===0?'Continue':'Create my first invoice'} ${ic('right',16)}</button></div></div>
    </div></div>`;
    const rb=$('#obRestore');if(rb)rb.onclick=()=>restoreBackup(false);
    const cr=$('#obCrater');if(cr)cr.onclick=craterImport;
    $$('[data-found]').forEach(b=>b.onclick=async()=>{b.disabled=true;
      try{const r=await api('POST','/api/found-data/import',{folder:b.dataset.found});sessionStorage.removeItem('ezPrevCo');
        history.replaceState(null,'','#/dashboard');await boot();if(!r.locked)toast(`Welcome back, ${r.company_name}`)}catch(e){b.disabled=false;fail(e)}});
    const sc=$('#obShortcut');if(sc)sc.onclick=async()=>{sc.disabled=true;
      try{await api('POST','/api/shortcut',{});shortcutDone=true;toast('Shortcut added to the desktop');draw()}catch(e){sc.disabled=false;fail(e)}};
    const cx=$('#obCancel');if(cx)cx.onclick=async()=>{let prev=sessionStorage.getItem('ezPrevCo');
      try{if(!prev){const d=await api('GET','/api/companies');const c=d.companies.find(c=>c.onboarded&&!c.active);prev=c&&c.id}
        if(prev)await switchCompany(prev)}catch(e){fail(e)}};
    $$('[data-lang]').forEach(b=>b.onclick=()=>{o.lang=b.dataset.lang;setLang(o.lang);draw()});
    const rp=()=>{const p=$('.ob-prev');if(p)p.outerHTML=preview()};
    $$('[data-ob]').forEach(i=>i.oninput=()=>{o[i.name]=i.value;rp()});
    $$('[data-style]').forEach(b=>b.onclick=()=>{o.doc_style=b.dataset.style;$$('[data-style]').forEach(x=>x.classList.toggle('on',x===b));rp()});
    $$('#obSw button').forEach(b=>b.onclick=()=>{o.accent=b.dataset.c;applyAccent(o.accent);$$('#obSw button').forEach(x=>x.classList.toggle('on',x===b))});
    const nm=$('#obName');if(nm){setTimeout(()=>nm.focus(),40);
      nm.onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();$('#obNext').click()}}}
    const lg=$('#obLogo');if(lg)lg.onchange=async e=>{try{o.logo=await readLogo(e.target.files[0]);draw()}catch(err){fail(err)}};
    const cur=$('[name=currency]');if(cur)cur.onchange=()=>{o.currency=cur.value;o.currency_symbol=cur.selectedOptions[0].dataset.sym||cur.value;rp()};
    const dash=$('#obDash');if(dash)dash.onclick=()=>{location.hash='#/dashboard';boot()};
    $('#obNext').onclick=async e=>{
      if(step===1){location.hash='#/invoices/new';return boot()}
      o.company_name=($('#obName').value||'').trim();
      if(!o.company_name){toast('Please enter your business name.','err');$('#obName').focus();return}
      const b=e.currentTarget;b.disabled=true;
      try{await api('POST','/api/onboard',{...o})}catch(err){b.disabled=false;return fail(err)}
      step=1;draw();
    };
  };
  draw();
}

/* ------------------------------------------------------------------ translations (Bahasa Melayu, 中文) */
// Key = the English text exactly as it appears on screen. To fix or add a translation, edit these tables.
Object.assign(TR.ms,{"Keep running in the tray when I close the window":"Terus berjalan di dulang sistem bila tetingkap ditutup","The close button hides Eazy Invoice next to the clock. Right-click its icon there and choose Quit to close it completely.":"Butang tutup menyembunyikan Eazy Invoice di sebelah jam. Klik kanan ikonnya di situ dan pilih Keluar untuk menutupnya sepenuhnya.","Closing the window keeps Eazy Invoice in the tray":"Menutup tetingkap akan mengekalkan Eazy Invoice di dulang sistem","Closing the window quits Eazy Invoice":"Menutup tetingkap akan menamatkan Eazy Invoice","Could not read the file.":"Fail tidak dapat dibaca.","Could not create the backup.":"Sandaran tidak dapat dicipta.","Download backup":"Muat turun sandaran"});
Object.assign(TR.ms,{
"Dashboard": "Papan pemuka",
"Invoices": "Invois",
"Customers": "Pelanggan",
"Items": "Item",
"Reports": "Laporan",
"Settings": "Tetapan",
"Workspace": "Ruang kerja",
"Quit": "Keluar",
"Lock": "Kunci",
"Simple invoicing": "Invois mudah",
"🇲🇾 Made for Malaysia": "🇲🇾 Dibuat untuk Malaysia",
"Eazy Invoice": "Eazy Invoice",
"Good morning 👋": "Selamat pagi 👋",
"Good afternoon 👋": "Selamat petang 👋",
"Good evening 👋": "Selamat malam 👋",
"New invoice": "Invois baharu",
"View all": "Lihat semua",
"More": "Lagi",
"Let's make your first invoice": "Jom buat invois pertama anda",
"Start with your business name. That's all — you can add the rest later, when you need it.": "Mulakan dengan nama perniagaan anda. Itu sahaja — butiran lain boleh ditambah kemudian, bila perlu.",
"Business name": "Nama perniagaan",
"e.g. Maju Trading": "cth. Maju Trading",
"Logo": "Logo",
"(optional)": "(pilihan)",
"Upload": "Muat naik",
"Change": "Tukar",
"Currency": "Mata wang",
"Your business name": "Nama perniagaan anda",
"Address · phone · e-mail": "Alamat · telefon · e-mel",
"INVOICE": "INVOIS",
"Total": "Jumlah",
"Moving from another computer? Restore a backup instead": "Berpindah dari komputer lain? Pulihkan sandaran",
"Continue": "Teruskan",
"Your business": "Perniagaan anda",
"Start invoicing": "Mula membuat invois",
"Made for Malaysia": "Dibuat untuk Malaysia",
"🇲🇾 Made for Malaysia ": "🇲🇾 Dibuat untuk Malaysia ",
"RM, SST, LHDN e-Invoice details, DuitNow and WhatsApp built in. No account, no cloud — your data stays on this computer.": "RM, SST, butiran e-Invois LHDN, DuitNow dan WhatsApp sedia ada. Tiada akaun, tiada awan — data anda kekal dalam komputer ini.",
"Your first invoice takes about a minute. A short checklist on the dashboard shows what's next — nothing is required up front.": "Invois pertama anda hanya mengambil kira-kira seminit. Senarai semak ringkas di papan pemuka menunjukkan langkah seterusnya — tiada yang wajib sekarang.",
"Create": "Cipta",
"Pick a customer, add what you sold.": "Pilih pelanggan, tambah apa yang dijual.",
"Send": "Hantar",
"By WhatsApp, e-mail or as a PDF.": "Melalui WhatsApp, e-mel atau PDF.",
"Get paid": "Terima bayaran",
"Record payments, send receipts.": "Rekod bayaran, hantar resit.",
"Private": "Peribadi",
"Everything stays on this computer.": "Semuanya kekal dalam komputer ini.",
"Go to dashboard": "Ke papan pemuka",
"Create my first invoice": "Cipta invois pertama saya",
"Please enter your business name.": "Sila masukkan nama perniagaan anda.",
"You're ready!": "Anda sudah sedia!",
"Get started with Eazy Invoice": "Mula dengan Eazy Invoice",
"Six small steps. Do them in any order.": "Enam langkah kecil. Buat ikut mana-mana urutan.",
"Hide this checklist": "Sembunyikan senarai semak",
"Done": "Selesai",
"Add your business details": "Tambah butiran perniagaan",
"Address and phone number appear at the top of every invoice.": "Alamat dan nombor telefon dipaparkan di atas setiap invois.",
"Add details": "Tambah butiran",
"Tell customers how to pay you": "Beritahu pelanggan cara membayar",
"Your bank account or DuitNow ID, printed on each invoice.": "Akaun bank atau ID DuitNow anda, dicetak pada setiap invois.",
"Add payment details": "Tambah butiran pembayaran",
"Add your first customer": "Tambah pelanggan pertama",
"Save their details once; they fill in automatically after that.": "Simpan butiran sekali sahaja; selepas itu ia diisi secara automatik.",
"Add customer": "Tambah pelanggan",
"Create your first invoice": "Cipta invois pertama",
"Pick the customer, add what you sold. About a minute.": "Pilih pelanggan, tambah apa yang dijual. Kira-kira seminit.",
"Send it by WhatsApp or e-mail": "Hantar melalui WhatsApp atau e-mel",
"Open the invoice and press Send. The PDF is ready in one click.": "Buka invois dan tekan Hantar. PDF sedia dengan satu klik.",
"Send invoice": "Hantar invois",
"Record a payment": "Rekod bayaran",
"Mark it paid when the money comes in. A receipt is created for you.": "Tandakan sebagai dibayar bila wang diterima. Resit dicipta untuk anda.",
"Record payment": "Rekod bayaran",
"Hide the checklist?": "Sembunyikan senarai semak?",
"You can bring it back any time in Settings → Help.": "Anda boleh paparkannya semula bila-bila masa di Tetapan → Bantuan.",
"Hide": "Sembunyikan",
"Your business details": "Butiran perniagaan anda",
"These appear at the top of every invoice, receipt and delivery order.": "Ini dipaparkan di atas setiap invois, resit dan nota penghantaran.",
"Address": "Alamat",
"Street, postcode, city": "Jalan, poskod, bandar",
"Phone": "Telefon",
"E-mail": "E-mel",
"Email": "E-mel",
"e.g. 012-345 6789": "cth. 012-345 6789",
"you@business.com": "anda@perniagaan.com",
"Registration no.": "No. pendaftaran",
"SSM no. (optional)": "No. SSM (pilihan)",
"Website": "Laman web",
"Optional": "Pilihan",
"Save": "Simpan",
"Cancel": "Batal",
"Add at least your address and phone number.": "Tambah sekurang-kurangnya alamat dan nombor telefon.",
"Business details saved": "Butiran perniagaan disimpan",
"How customers pay you": "Cara pelanggan membayar anda",
"Printed on every new invoice and added to WhatsApp / e-mail messages.": "Dicetak pada setiap invois baharu dan ditambah ke mesej WhatsApp / e-mel.",
"Payment details": "Butiran pembayaran",
"Tip: bank name, account name and number is enough. You can still change it on each invoice.": "Tip: nama bank, nama akaun dan nombor sudah memadai. Anda masih boleh mengubahnya pada setiap invois.",
"Enter your bank or payment details.": "Masukkan butiran bank atau pembayaran anda.",
"Payment details saved": "Butiran pembayaran disimpan",
"Your numbers will show up here": "Angka anda akan dipaparkan di sini",
"Once you create invoices you will see what is outstanding, overdue and paid — all in one place.": "Selepas anda mencipta invois, anda boleh melihat yang belum dibayar, lewat dan sudah dibayar — semuanya di satu tempat.",
"Outstanding": "Belum dibayar",
"Overdue": "Lewat",
"Received this month": "Diterima bulan ini",
"Invoiced this year": "Diinvois tahun ini",
"Last 6 months": "6 bulan lepas",
"Invoiced": "Diinvois",
"Received": "Diterima",
"Needs attention": "Perlu perhatian",
"All caught up": "Semua beres",
"No overdue invoices right now.": "Tiada invois lewat buat masa ini.",
"Recent invoices": "Invois terkini",
"No invoices yet": "Belum ada invois",
"Your latest invoices will show up here.": "Invois terkini anda akan dipaparkan di sini.",
"Draft": "Draf",
"Sent": "Dihantar",
"Partially paid": "Dibayar sebahagian",
"Paid": "Dibayar",
"Void": "Batal",
"Invoice": "Invois",
"Customer": "Pelanggan",
"Issued": "Dikeluarkan",
"Due": "Tarikh akhir",
"Amount": "Amaun",
"Balance": "Baki",
"Status": "Status",
"All": "Semua",
"Unpaid": "Belum dibayar",
"Export": "Eksport",
"Export all invoices to Excel (CSV)": "Eksport semua invois ke Excel (CSV)",
"Search number or customer…": "Cari nombor atau pelanggan…",
"Nothing found": "Tiada hasil",
"Try another filter or search term.": "Cuba penapis atau kata carian lain.",
"Create your first invoice — it only takes a minute.": "Cipta invois pertama anda — hanya seminit.",
"Select a customer…": "Pilih pelanggan…",
"No customers yet — add one": "Belum ada pelanggan — tambah satu",
"＋ Add a new customer…": "＋ Tambah pelanggan baharu…",
"New": "Baharu",
"New customer": "Pelanggan baharu",
"Invoice number": "Nombor invois",
"Issue date": "Tarikh invois",
"Due date": "Tarikh akhir",
"Payment due in": "Bayaran dalam tempoh",
"Choose…": "Pilih…",
"On receipt": "Semasa terima",
"7 days": "7 hari",
"14 days": "14 hari",
"30 days": "30 hari",
"60 days": "60 hari",
"Tip: start typing to pick a saved item": "Tip: mula menaip untuk memilih item tersimpan",
"Description": "Perihal",
"Qty": "Kuantiti",
"Price": "Harga",
"Item or service": "Item atau perkhidmatan",
"Details (optional)": "Butiran (pilihan)",
"Remove": "Buang",
"Add line": "Tambah baris",
"Bank name, account name & number, DuitNow / PayNow…": "Nama bank, nama & nombor akaun, DuitNow / PayNow…",
"Bank name, account name and number, DuitNow / PayNow…": "Nama bank, nama dan nombor akaun, DuitNow / PayNow…",
"Terms & conditions": "Terma & syarat",
"Payment terms, late fees, etc.": "Terma bayaran, caj lewat, dsb.",
"Notes": "Catatan",
"Shown on the invoice, e.g. a thank-you note": "Dipaparkan pada invois, cth. ucapan terima kasih",
"Save as default": "Simpan sebagai lalai",
"Saved as default for new invoices": "Disimpan sebagai lalai untuk invois baharu",
"Subtotal": "Jumlah kecil",
"Discount": "Diskaun",
"Tax name": "Nama cukai",
"Tax rate": "Kadar cukai",
"Save as draft": "Simpan sebagai draf",
"Save & mark as sent": "Simpan & tanda sebagai dihantar",
"Save changes": "Simpan perubahan",
"Invoice created": "Invois dicipta",
"Invoice saved": "Invois disimpan",
"Please choose a customer.": "Sila pilih pelanggan.",
"Invoice number is required.": "Nombor invois diperlukan.",
"Every line item needs a description.": "Setiap baris perlu ada perihal.",
"Add at least one line item.": "Tambah sekurang-kurangnya satu baris.",
"Who is this invoice for?": "Invois ini untuk siapa?",
"Add your customer once. Next time, just pick them from the list.": "Tambah pelanggan sekali sahaja. Lain kali, pilih sahaja dari senarai.",
"Name": "Nama",
"Company": "Syarikat",
"Person or business name": "Nama individu atau perniagaan",
"For sending by e-mail": "Untuk dihantar melalui e-mel",
"For WhatsApp, e.g. 012-345 6789": "Untuk WhatsApp, cth. 012-345 6789",
"Billing address": "Alamat bil",
"Tax / Registration no.": "No. cukai / pendaftaran",
"Private notes": "Nota peribadi",
"Only you can see this": "Hanya anda boleh melihat ini",
"Customer added": "Pelanggan ditambah",
"Customer saved": "Pelanggan disimpan",
"Customer name is required.": "Nama pelanggan diperlukan.",
"Edit": "Sunting",
"Print": "Cetak",
"PDF": "PDF",
"Send reminder": "Hantar peringatan",
"Send balance": "Hantar baki",
"Mark as sent": "Tanda sebagai dihantar",
"Back to draft": "Kembali ke draf",
"Delivery order (PDF)": "Nota penghantaran (PDF)",
"Duplicate": "Salin",
"Mark as void": "Tanda sebagai batal",
"Restore invoice": "Pulihkan invois",
"Delete invoice": "Padam invois",
"Ready to send?": "Sedia untuk dihantar?",
"Send it by WhatsApp or e-mail — it's marked as sent automatically.": "Hantar melalui WhatsApp atau e-mel — ia ditanda sebagai dihantar secara automatik.",
"Balance due": "Baki perlu dibayar",
"Fully paid — thank you!": "Dibayar sepenuhnya — terima kasih!",
"This invoice is void": "Invois ini dibatalkan",
"Payments & receipts": "Bayaran & resit",
"Add": "Tambah",
"Download receipt (PDF)": "Muat turun resit (PDF)",
"Send receipt": "Hantar resit",
"Remove payment": "Buang bayaran",
"No payments yet. When the customer pays, record it here and a receipt is created.": "Belum ada bayaran. Bila pelanggan membayar, rekodkan di sini dan resit akan dicipta.",
"LHDN e-Invoice": "e-Invois LHDN",
"Details missing": "Butiran belum lengkap",
"Details complete": "Butiran lengkap",
"All the details MyInvois asks for are filled in.": "Semua butiran yang diperlukan MyInvois telah diisi.",
"Eazy Invoice collects these details for you. It does not submit to MyInvois.": "Eazy Invoice mengumpul butiran ini untuk anda. Ia tidak menghantar ke MyInvois.",
"Delivery order": "Nota penghantaran",
"Date": "Tarikh",
"Method": "Kaedah",
"Note": "Nota",
"Bank transfer": "Pindahan bank",
"DuitNow / QR": "DuitNow / QR",
"Cash": "Tunai",
"Card": "Kad",
"E-wallet": "E-dompet",
"Cheque": "Cek",
"Other": "Lain-lain",
"Reference number, etc. (optional)": "Nombor rujukan, dsb. (pilihan)",
"A receipt is created automatically. You can send it right after.": "Resit dicipta secara automatik. Anda boleh menghantarnya selepas itu.",
"Save payment": "Simpan bayaran",
"Payment recorded": "Bayaran direkodkan",
"Payment removed": "Bayaran dibuang",
"Not now": "Bukan sekarang",
"Send it to your customer now? You can also find it under Payments & receipts.": "Hantar kepada pelanggan sekarang? Anda juga boleh menemuinya di bawah Bayaran & resit.",
"Remove payment?": "Buang bayaran?",
"The invoice balance will go back up by this amount. Its receipt number will not be reused.": "Baki invois akan bertambah semula sebanyak amaun ini. Nombor resitnya tidak akan digunakan semula.",
"Marked as sent": "Ditanda sebagai dihantar",
"Moved back to draft": "Dikembalikan ke draf",
"Mark as void?": "Tanda sebagai batal?",
"Use this when an invoice was issued by mistake. It stays in your records but no longer counts as money owed.": "Gunakan ini jika invois dikeluarkan secara silap. Ia kekal dalam rekod tetapi tidak lagi dikira sebagai hutang.",
"Invoice voided": "Invois dibatalkan",
"Copy created as draft": "Salinan dicipta sebagai draf",
"Delete this invoice?": "Padam invois ini?",
"Delete": "Padam",
"Invoice deleted": "Invois dipadam",
"Creating PDF…": "Mencipta PDF…",
"The PDF could not be created. Please try again.": "PDF tidak dapat dicipta. Sila cuba lagi.",
"Could not create the PDF.": "PDF tidak dapat dicipta.",
"WhatsApp": "WhatsApp",
"Save the PDF": "Simpan PDF",
"Save PDF": "Simpan PDF",
"Open WhatsApp with the message": "Buka WhatsApp bersama mesej",
"Then attach the PDF in the chat (drag it in, or tap the paperclip).": "Kemudian lampirkan PDF dalam sembang (seret masuk, atau tekan ikon klip kertas).",
"Open WhatsApp": "Buka WhatsApp",
"WhatsApp number": "Nombor WhatsApp",
"Empty = choose the chat in WhatsApp": "Kosong = pilih sembang dalam WhatsApp",
"Message": "Mesej",
"To": "Kepada",
"customer@email.com": "pelanggan@emel.com",
"Subject": "Subjek",
"Send e-mail": "Hantar e-mel",
"Sending…": "Menghantar…",
"Opens your e-mail app — attach the saved PDF there.": "Membuka aplikasi e-mel anda — lampirkan PDF yang disimpan di sana.",
"Send directly with the PDF attached →": "Hantar terus dengan PDF dilampirkan →",
"Open e-mail app": "Buka aplikasi e-mel",
"WhatsApp is opening…": "WhatsApp sedang dibuka…",
"Your e-mail app is opening…": "Aplikasi e-mel anda sedang dibuka…",
"E-mail sent": "E-mel dihantar",
"Send a reminder": "Hantar peringatan",
"Payment recorded ": "Bayaran direkodkan ",
"Search customers…": "Cari pelanggan…",
"Contact": "Hubungan",
"Edit customer": "Sunting pelanggan",
"No customers yet": "Belum ada pelanggan",
"Add the people and businesses you bill. Their details are filled in automatically on each invoice.": "Tambah individu dan perniagaan yang anda bilkan. Butiran mereka diisi secara automatik pada setiap invois.",
"Delete customer?": "Padam pelanggan?",
"Customer deleted": "Pelanggan dipadam",
"New item": "Item baharu",
"Edit item": "Sunting item",
"Item": "Item",
"Unit": "Unit",
"No saved items yet": "Belum ada item tersimpan",
"Save the products and services you sell often, then pick them while creating an invoice.": "Simpan produk dan perkhidmatan yang kerap dijual, kemudian pilihnya semasa mencipta invois.",
"Add your first item": "Tambah item pertama",
"Add item": "Tambah item",
"e.g. Website design": "cth. Reka bentuk laman web",
"Shown under the item name on invoices (optional)": "Dipaparkan di bawah nama item pada invois (pilihan)",
"e.g. hour, pcs, month": "cth. jam, unit, bulan",
"Item added": "Item ditambah",
"Item saved": "Item disimpan",
"Delete item?": "Padam item?",
"Existing invoices are not affected.": "Invois sedia ada tidak terjejas.",
"Item deleted": "Item dipadam",
"Item name is required.": "Nama item diperlukan.",
"e-Invoice classification code": "Kod klasifikasi e-Invois",
"LHDN e-Invoice details": "Butiran e-Invois LHDN",
"TIN (Tax Identification No.)": "TIN (No. Pengenalan Cukai)",
"SST registration no.": "No. pendaftaran SST",
"ID type": "Jenis ID",
"ID number": "Nombor ID",
"Business reg. no. (BRN)": "No. pendaftaran perniagaan (BRN)",
"MyKad / NRIC": "MyKad / NRIC",
"Passport": "Pasport",
"Army / police ID": "ID tentera / polis",
"If registered": "Jika berdaftar",
"e.g. C1234567890 or IG…": "cth. C1234567890 atau IG…",
"e.g. 202401012345": "cth. 202401012345",
"Turn on if you need to issue e-Invoices in Malaysia. Adds the extra fields MyInvois asks for.": "Hidupkan jika anda perlu mengeluarkan e-Invois di Malaysia. Menambah medan tambahan yang diperlukan MyInvois.",
"e-Invoice details": "Butiran e-Invois",
"— Eazy Invoice collects these; it does not submit to MyInvois": "— Eazy Invoice mengumpul butiran ini; ia tidak menghantar ke MyInvois",
"MSIC code": "Kod MSIC",
"5 digits, e.g. 47190": "5 digit, cth. 47190",
"Business activity description": "Penerangan aktiviti perniagaan",
"e.g. Retail sale of general goods": "cth. Jualan runcit barangan am",
"Default classification code": "Kod klasifikasi lalai",
"Used for items without their own code. 022 = Others.": "Digunakan untuk item tanpa kod sendiri. 022 = Lain-lain.",
"e.g. C1234567890": "cth. C1234567890",
"Business profile": "Profil perniagaan",
"Shown at the top of every invoice, receipt and delivery order.": "Dipaparkan di atas setiap invois, resit dan nota penghantaran.",
"Tax ID": "No. cukai",
"e.g. SSM number": "cth. nombor SSM",
"e.g. SST / GST number": "cth. nombor SST / GST",
"Invoices & numbering": "Invois & penomboran",
"Used when you create a new invoice. You can change them on each invoice.": "Digunakan semasa mencipta invois baharu. Anda boleh mengubahnya pada setiap invois.",
"Currency symbol": "Simbol mata wang",
"Payment due (days)": "Tempoh bayaran (hari)",
"SST, GST, VAT…": "SST, GST, VAT…",
"Default tax rate (%)": "Kadar cukai lalai (%)",
"Filled in on every new invoice. You can still change it on each invoice.": "Diisi pada setiap invois baharu. Anda masih boleh mengubahnya pada setiap invois.",
"Default notes": "Catatan lalai",
"Default terms": "Terma lalai",
"Numbering": "Penomboran",
"Invoice prefix": "Awalan invois",
"INV- → INV-0001": "INV- → INV-0001",
"Next invoice no.": "No. invois seterusnya",
"Digits": "Digit",
"Receipt prefix": "Awalan resit",
"Next receipt no.": "No. resit seterusnya",
"Delivery order prefix": "Awalan nota penghantaran",
"Next delivery order no.": "No. nota penghantaran seterusnya",
"E-mail sending": "Penghantaran e-mel",
"— optional": "— pilihan",
"Send invoices and receipts straight from Eazy Invoice, with the PDF attached. Without this, your e-mail app opens instead.": "Hantar invois dan resit terus dari Eazy Invoice, dengan PDF dilampirkan. Tanpa ini, aplikasi e-mel anda akan dibuka.",
"Ready": "Sedia",
"Off": "Mati",
"Gmail": "Gmail",
"Outlook / Microsoft 365": "Outlook / Microsoft 365",
"Yahoo": "Yahoo",
"Your e-mail address": "Alamat e-mel anda",
"App password": "Kata laluan aplikasi",
"App Password": "App Password",
"Mail server (SMTP)": "Pelayan mel (SMTP)",
"Port": "Port",
"587 (most) or 465": "587 (kebanyakan) atau 465",
"Sender name": "Nama pengirim",
"Send a test e-mail": "Hantar e-mel ujian",
"Remove password": "Buang kata laluan",
"Connected": "Disambungkan",
"Disconnect": "Putuskan",
"Connect another address": "Sambung alamat lain",
"Where is your e-mail?": "Di mana e-mel anda?",
"My own hosting": "Hosting sendiri",
"Make an app password": "Cipta kata laluan aplikasi",
"Open the page": "Buka halaman",
"Paste it here": "Tampal di sini",
"Sign in with your mailbox": "Log masuk dengan peti mel anda",
"E-mail password": "Kata laluan e-mel",
"Connect and send a test": "Sambung dan hantar ujian",
"The right server is found for you. A test e-mail goes to your own address, and nothing is saved unless it works.": "Pelayan yang betul dicari untuk anda. E-mel ujian dihantar ke alamat anda sendiri, dan tiada apa disimpan jika tidak berjaya.",
"Manual settings": "Tetapan manual",
"Save and send a test": "Simpan dan hantar ujian",
"The name your customers see.": "Nama yang dilihat pelanggan anda.",
"Connecting…": "Menyambung…",
"E-mail disconnected": "E-mel diputuskan",
"Security → App Passwords → Generate New Password": "Security → App Passwords → Generate New Password",
"Zoho’s free plan may not let other apps send e-mail. Paid plans can.": "Pelan percuma Zoho mungkin tidak membenarkan aplikasi lain menghantar e-mel. Pelan berbayar boleh.",
"Type a name, then press Create": "Taip nama, kemudian tekan Create",
"Turn on 2-Step Verification in your Google account first, otherwise this page is not available.": "Hidupkan Pengesahan 2 Langkah dalam akaun Google anda dahulu, jika tidak halaman ini tidak tersedia.",
"For work addresses. Your Microsoft 365 admin must have Authenticated SMTP turned on. Personal Outlook and Hotmail addresses no longer work.": "Untuk alamat kerja. Pentadbir Microsoft 365 anda mesti menghidupkan Authenticated SMTP. Alamat peribadi Outlook dan Hotmail tidak lagi boleh digunakan.",
"Generate app password": "Generate app password",
"Sign-In and Security → App-Specific Passwords": "Sign-In and Security → App-Specific Passwords",
"Turn on two-factor authentication for your Apple Account first.": "Hidupkan pengesahan dua faktor untuk Akaun Apple anda dahulu.",
"For e-mail that came with your website, such as cPanel. The mail server is found from your address.": "Untuk e-mel yang datang bersama laman web anda, seperti cPanel. Pelayan mel dicari daripada alamat anda.",
"Choose your e-mail provider.": "Pilih penyedia e-mel anda.",
"Enter the password.": "Masukkan kata laluan.",
"The password was not accepted. Use an app password made for Eazy Invoice, not the password you sign in with.": "Kata laluan tidak diterima. Gunakan kata laluan aplikasi yang dicipta untuk Eazy Invoice, bukan kata laluan log masuk anda.",
"The password was not accepted. Check the e-mail address and the password.": "Kata laluan tidak diterima. Semak alamat e-mel dan kata laluan.",
"Microsoft has sending by password switched off for this mailbox. Ask your Microsoft 365 admin to turn on Authenticated SMTP for it.": "Microsoft telah mematikan penghantaran dengan kata laluan untuk peti mel ini. Minta pentadbir Microsoft 365 anda menghidupkan Authenticated SMTP.",
"Microsoft no longer lets apps send from personal Outlook and Hotmail addresses with a password. Use another address, such as Gmail or Zoho.": "Microsoft tidak lagi membenarkan aplikasi menghantar daripada alamat peribadi Outlook dan Hotmail dengan kata laluan. Gunakan alamat lain, seperti Gmail atau Zoho.",
"No mail server found for this address. Ask your hosting company for the mail server name and fill it in under Manual settings.": "Pelayan mel tidak ditemui untuk alamat ini. Tanya syarikat hosting anda nama pelayan mel dan isikan di Tetapan manual.",
"The mail server could not be reached. Sending ports 465 and 587 may be blocked here: ask your hosting or internet company to open them.": "Pelayan mel tidak dapat dihubungi. Port penghantaran 465 dan 587 mungkin disekat: minta syarikat hosting atau internet anda membukanya.",
"Language · Bahasa · 语言": "Language · Bahasa · 语言",
"Language": "Bahasa",
"The app and your documents can use different languages.": "Aplikasi dan dokumen anda boleh menggunakan bahasa yang berbeza.",
"App language": "Bahasa aplikasi",
"Documents & messages to customers": "Dokumen & mesej kepada pelanggan",
"Invoices, receipts, delivery orders, WhatsApp and e-mail messages.": "Invois, resit, nota penghantaran, mesej WhatsApp dan e-mel.",
"Appearance": "Penampilan",
"These details appear on every invoice. Only the name is required — you can change everything later in Settings.": "Butiran ini dipaparkan pada setiap invois. Hanya nama yang wajib — semuanya boleh diubah kemudian di Tetapan.",
"Invoice style": "Gaya invois",
"Colour": "Warna",
"Classic": "Klasik",
"Minimal": "Minimalis",
"Bold": "Menonjol",
"Invoice style and accent colour for the app and your documents.": "Gaya invois dan warna utama untuk aplikasi dan dokumen anda.",
"Accent colour for the app and your documents.": "Warna utama untuk aplikasi dan dokumen anda.",
"Custom": "Pilihan sendiri",
"Save settings": "Simpan tetapan",
"Settings saved": "Tetapan disimpan",
"Security": "Keselamatan",
"No password — anyone using this computer can open Eazy Invoice.": "Tiada kata laluan — sesiapa yang menggunakan komputer ini boleh membuka Eazy Invoice.",
"A password is required each time you open Eazy Invoice.": "Kata laluan diperlukan setiap kali anda membuka Eazy Invoice.",
"Protected": "Dilindungi",
"Set a password": "Tetapkan kata laluan",
"Change password": "Tukar kata laluan",
"Data & export": "Data & eksport",
"Everything is stored on this computer in one SQLite file.": "Semuanya disimpan dalam komputer ini dalam satu fail SQLite.",
"Data file": "Fail data",
"Kept in this folder no matter where the app is, so you can move or replace the app safely. A copy is also saved automatically every day (last 14 days) in the": "Disimpan dalam folder ini walau di mana aplikasi berada, jadi anda boleh memindahkan atau menggantikan aplikasi dengan selamat. Salinan juga disimpan secara automatik setiap hari (14 hari terakhir) dalam folder",
"backups": "backups",
"folder.": "",
"Download backup": "Muat turun sandaran",
"Restore from backup…": "Pulihkan daripada sandaran…",
"Open data folder": "Buka folder data",
"Export to Excel (CSV)": "Eksport ke Excel (CSV)",
"Invoice lines": "Baris invois",
"Updates & help": "Kemas kini & bantuan",
"Check for updates automatically": "Semak kemas kini secara automatik",
"Looks for a new version when the app opens. Your data is backed up before every update.": "Mencari versi baharu bila aplikasi dibuka. Data anda disandarkan sebelum setiap kemas kini.",
"Check for updates now": "Semak kemas kini sekarang",
"Checking…": "Menyemak…",
"Show the Get-started checklist": "Paparkan senarai semak Mula",
"Automatic update checks on": "Semakan kemas kini automatik dihidupkan",
"Automatic update checks off": "Semakan kemas kini automatik dimatikan",
"Business name is required.": "Nama perniagaan diperlukan.",
"Current password": "Kata laluan semasa",
"New password": "Kata laluan baharu",
"Confirm new password": "Sahkan kata laluan baharu",
"At least 4 characters": "Sekurang-kurangnya 4 aksara",
"Save password": "Simpan kata laluan",
"Password saved": "Kata laluan disimpan",
"Password removed": "Kata laluan dibuang",
"You will need this password every time you open Eazy Invoice. There is no way to recover it, so keep it somewhere safe.": "Anda memerlukan kata laluan ini setiap kali membuka Eazy Invoice. Ia tidak boleh dipulihkan, jadi simpan di tempat yang selamat.",
"The passwords do not match.": "Kata laluan tidak sepadan.",
"Current password is incorrect.": "Kata laluan semasa tidak betul.",
"Use at least 4 characters.": "Gunakan sekurang-kurangnya 4 aksara.",
"Restore from backup?": "Pulihkan daripada sandaran?",
"Restore": "Pulihkan",
"Restoring…": "Memulihkan…",
"Could not restore that file.": "Fail itu tidak dapat dipulihkan.",
"Export failed.": "Eksport gagal.",
"Update available": "Kemas kini tersedia",
"Later": "Kemudian",
"Update now": "Kemas kini sekarang",
"Download": "Muat turun",
"Downloading. Please keep this window open.": "Sedang memuat turun. Sila biarkan tetingkap ini terbuka.",
"Installed. Restarting Eazy Invoice…": "Telah dipasang. Memulakan semula Eazy Invoice…",
"The update is installed. Please open": "Kemas kini telah dipasang. Sila buka",
"again.": "semula.",
"Welcome back": "Selamat kembali",
"Password": "Kata laluan",
"Unlock": "Buka kunci",
"Wrong password. Please try again.": "Kata laluan salah. Sila cuba lagi.",
"Quit Eazy Invoice?": "Keluar dari Eazy Invoice?",
"The app will stop running. Your data is already saved. Open Eazy Invoice again whenever you need it.": "Aplikasi akan berhenti. Data anda sudah disimpan. Buka Eazy Invoice semula bila perlu.",
"See you next time": "Jumpa lagi",
"Eazy Invoice has stopped. You can close this window.": "Eazy Invoice telah berhenti. Anda boleh menutup tetingkap ini.",
"Eazy Invoice has stopped": "Eazy Invoice telah berhenti",
"The app is no longer running, so changes can't be saved. Open": "Aplikasi tidak lagi berjalan, jadi perubahan tidak dapat disimpan. Buka",
"again, then reload this window.": "semula, kemudian muat semula tetingkap ini.",
"Reload": "Muat semula",
"Eazy Invoice is not running.": "Eazy Invoice tidak berjalan.",
"Something went wrong.": "Ada masalah berlaku.",
"This month": "Bulan ini",
"This year": "Tahun ini",
"Last 7 days": "7 hari lepas",
"Last 30 days": "30 hari lepas",
"Last 90 days": "90 hari lepas",
"Monthly": "Bulanan",
"Yearly": "Tahunan",
"to": "hingga",
"Previous month": "Bulan sebelumnya",
"Next month": "Bulan seterusnya",
"Invoiced vs received": "Diinvois vs diterima",
"Collected": "Dikutip",
"Invoices in this period": "Invois dalam tempoh ini",
"Drafts and void invoices are not counted": "Draf dan invois batal tidak dikira",
"From invoices issued in this period": "Daripada invois yang dikeluarkan dalam tempoh ini",
"Payments dated in this period": "Bayaran bertarikh dalam tempoh ini",
"Previous": "Sebelum",
"Next": "Seterusnya",
"Go to page": "Pergi ke halaman",
"New vs previous period": "Baharu vs tempoh sebelumnya",
"Unpaid (not due)": "Belum dibayar (belum tamat)",
"No change vs previous period": "Tiada perubahan berbanding tempoh sebelumnya",
"Same as previous period": "Sama seperti tempoh sebelumnya",
"Invoice status": "Status invois",
"Payments by method": "Bayaran mengikut kaedah",
"Top customers": "Pelanggan utama",
"Top items": "Item utama",
"Still unpaid": "Masih belum dibayar",
"Tax collected": "Cukai dikutip",
"Export CSV": "Eksport CSV",
"No invoices in this period.": "Tiada invois dalam tempoh ini.",
"No invoices in this period": "Tiada invois dalam tempoh ini",
"No invoices in this period to export.": "Tiada invois dalam tempoh ini untuk dieksport.",
"No customers billed in this period.": "Tiada pelanggan dibilkan dalam tempoh ini.",
"No items sold in this period.": "Tiada item dijual dalam tempoh ini.",
"No payments received in this period.": "Tiada bayaran diterima dalam tempoh ini.",
"Pick another month or year, or choose a custom date range.": "Pilih bulan atau tahun lain, atau pilih julat tarikh sendiri.",
"· by day": "· mengikut hari",
"· by month": "· mengikut bulan",
"MYR — Malaysian Ringgit": "MYR — Ringgit Malaysia",
"SGD — Singapore Dollar": "SGD — Dolar Singapura",
"USD — US Dollar": "USD — Dolar AS",
"EUR — Euro": "EUR — Euro",
"GBP — British Pound": "GBP — Paun British",
"CNY — Chinese Yuan": "CNY — Yuan China",
"HKD — Hong Kong Dollar": "HKD — Dolar Hong Kong",
"TWD — New Taiwan Dollar": "TWD — Dolar Taiwan",
"AUD — Australian Dollar": "AUD — Dolar Australia",
"IDR — Indonesian Rupiah": "IDR — Rupiah Indonesia",
"THB — Thai Baht": "THB — Baht Thailand",
"PHP — Philippine Peso": "PHP — Peso Filipina",
"JPY — Japanese Yen": "JPY — Yen Jepun",
"INR — Indian Rupee": "INR — Rupee India",
"Mar": "Mac",
"May": "Mei",
"Aug": "Ogo",
"Oct": "Okt",
"Dec": "Dis",
"Jan": "Jan",
"Feb": "Feb",
"Apr": "Apr",
"Jun": "Jun",
"Jul": "Jul",
"Sep": "Sep",
"Nov": "Nov",
"Set up e-mail sending in Settings first.": "Sediakan penghantaran e-mel di Tetapan dahulu.",
"Enter a valid e-mail address.": "Masukkan alamat e-mel yang sah.",
"Payment amount must be more than zero.": "Amaun bayaran mesti lebih daripada sifar.",
"This invoice is void.": "Invois ini dibatalkan.",
"Invoice not found.": "Invois tidak dijumpai.",
"Payment not found.": "Bayaran tidak dijumpai.",
"Choose a backup file.": "Pilih fail sandaran.",
"That file is too large.": "Fail itu terlalu besar.",
"Please choose an image file.": "Sila pilih fail imej.",
"That image could not be read.": "Imej itu tidak dapat dibaca.",
"Choose a date range.": "Pilih julat tarikh.",
"You already have the latest version.": "Anda sudah menggunakan versi terkini.",
"Updates are turned off in this copy.": "Kemas kini dimatikan dalam salinan ini.",
"The update information on the server is not valid.": "Maklumat kemas kini di pelayan tidak sah.",
"The downloaded file failed the safety check (checksum mismatch). Update cancelled.": "Fail yang dimuat turun gagal semakan keselamatan (checksum tidak sepadan). Kemas kini dibatalkan.",
"Automatic install only works in the Windows app. Download the new version from GitHub.": "Pemasangan automatik hanya berfungsi dalam aplikasi Windows. Muat turun versi baharu dari GitHub.",
"Could not replace the app file. Update cancelled; nothing was changed.": "Fail aplikasi tidak dapat diganti. Kemas kini dibatalkan; tiada perubahan dibuat.",
"This link cannot be opened.": "Pautan ini tidak dapat dibuka.",
"Welcome to Eazy Invoice! Your Tommy Invoice data was moved over automatically.": "Selamat datang ke Eazy Invoice! Data Tommy Invoice anda telah dipindahkan secara automatik.",
"Receipts and delivery orders need the fpdf2 package: run  pip install fpdf2 pillow": "Resit dan nota penghantaran memerlukan pakej fpdf2: jalankan  pip install fpdf2 pillow"
});
Object.assign(TR.zh,{"Keep running in the tray when I close the window":"关闭窗口时缩小到右下角托盘继续运行","The close button hides Eazy Invoice next to the clock. Right-click its icon there and choose Quit to close it completely.":"点关闭按钮时，Eazy Invoice 会缩小到时钟旁边。在那里右键点击图标，选择“退出”才会完全关闭。","Closing the window keeps Eazy Invoice in the tray":"关闭窗口时会缩小到托盘","Closing the window quits Eazy Invoice":"关闭窗口时会直接退出","Could not read the file.":"无法读取文件。","Could not create the backup.":"无法建立备份。","Download backup":"下载备份"});
Object.assign(TR.zh,{
"Dashboard": "首页",
"Invoices": "发票",
"Customers": "客户",
"Items": "商品",
"Reports": "报表",
"Settings": "设置",
"Workspace": "工作区",
"Quit": "退出",
"Lock": "锁定",
"Simple invoicing": "简单开发票",
"🇲🇾 Made for Malaysia": "🇲🇾 专为马来西亚设计",
"Eazy Invoice": "Eazy Invoice",
"Good morning 👋": "早上好 👋",
"Good afternoon 👋": "下午好 👋",
"Good evening 👋": "晚上好 👋",
"New invoice": "新建发票",
"View all": "查看全部",
"More": "更多",
"Let's make your first invoice": "来开第一张发票吧",
"Start with your business name. That's all — you can add the rest later, when you need it.": "先填写商家名称就可以了，其余资料需要时再补充。",
"Business name": "商家名称",
"e.g. Maju Trading": "例如：Maju Trading",
"Logo": "Logo",
"(optional)": "（可选）",
"Upload": "上传",
"Change": "更换",
"Currency": "货币",
"Your business name": "您的商家名称",
"Address · phone · e-mail": "地址 · 电话 · 电邮",
"INVOICE": "发票",
"Total": "总计",
"Moving from another computer? Restore a backup instead": "换了新电脑？改为恢复备份",
"Continue": "继续",
"Your business": "您的商家",
"Start invoicing": "开始开发票",
"Made for Malaysia": "专为马来西亚设计",
"🇲🇾 Made for Malaysia ": "🇲🇾 专为马来西亚设计 ",
"RM, SST, LHDN e-Invoice details, DuitNow and WhatsApp built in. No account, no cloud — your data stays on this computer.": "内置 RM、SST、LHDN 电子发票资料、DuitNow 和 WhatsApp。无需注册、不上云，资料只保存在这台电脑。",
"Your first invoice takes about a minute. A short checklist on the dashboard shows what's next — nothing is required up front.": "第一张发票大约一分钟就能完成。首页的简短清单会告诉您下一步，现在什么都不用急着填。",
"Create": "开票",
"Pick a customer, add what you sold.": "选客户，填写卖了什么。",
"Send": "发送",
"By WhatsApp, e-mail or as a PDF.": "通过 WhatsApp、电邮或 PDF。",
"Get paid": "收款",
"Record payments, send receipts.": "记录收款，发送收据。",
"Private": "隐私",
"Everything stays on this computer.": "所有资料都留在这台电脑。",
"Go to dashboard": "进入首页",
"Create my first invoice": "开我的第一张发票",
"Please enter your business name.": "请输入商家名称。",
"You're ready!": "准备就绪！",
"Get started with Eazy Invoice": "开始使用 Eazy Invoice",
"Six small steps. Do them in any order.": "六个小步骤，顺序随意。",
"Hide this checklist": "隐藏清单",
"Done": "完成",
"Add your business details": "填写商家资料",
"Address and phone number appear at the top of every invoice.": "地址和电话会显示在每张发票顶部。",
"Add details": "填写资料",
"Tell customers how to pay you": "告诉客户如何付款",
"Your bank account or DuitNow ID, printed on each invoice.": "银行户口或 DuitNow ID，会印在每张发票上。",
"Add payment details": "填写付款方式",
"Add your first customer": "添加第一位客户",
"Save their details once; they fill in automatically after that.": "客户资料只需填一次，之后自动带入。",
"Add customer": "添加客户",
"Create your first invoice": "开第一张发票",
"Pick the customer, add what you sold. About a minute.": "选客户，填写卖了什么，大约一分钟。",
"Send it by WhatsApp or e-mail": "通过 WhatsApp 或电邮发送",
"Open the invoice and press Send. The PDF is ready in one click.": "打开发票按“发送”，一键生成 PDF。",
"Send invoice": "发送发票",
"Record a payment": "记录收款",
"Mark it paid when the money comes in. A receipt is created for you.": "收到钱后标记已付，系统自动生成收据。",
"Record payment": "记录收款",
"Hide the checklist?": "隐藏清单？",
"You can bring it back any time in Settings → Help.": "随时可以在 设置 → 帮助 重新显示。",
"Hide": "隐藏",
"Your business details": "商家资料",
"These appear at the top of every invoice, receipt and delivery order.": "会显示在每张发票、收据和送货单顶部。",
"Address": "地址",
"Street, postcode, city": "街道、邮编、城市",
"Phone": "电话",
"E-mail": "电邮",
"Email": "电邮",
"e.g. 012-345 6789": "例如：012-345 6789",
"you@business.com": "you@business.com",
"Registration no.": "注册号",
"SSM no. (optional)": "SSM 注册号（可选）",
"Website": "网站",
"Optional": "可选",
"Save": "保存",
"Cancel": "取消",
"Add at least your address and phone number.": "请至少填写地址和电话。",
"Business details saved": "商家资料已保存",
"How customers pay you": "客户付款方式",
"Printed on every new invoice and added to WhatsApp / e-mail messages.": "会印在每张新发票上，并加入 WhatsApp / 电邮信息。",
"Payment details": "付款方式",
"Tip: bank name, account name and number is enough. You can still change it on each invoice.": "提示：填写银行名称、户口名称和号码即可，每张发票仍可单独修改。",
"Enter your bank or payment details.": "请输入银行或付款资料。",
"Payment details saved": "付款方式已保存",
"Your numbers will show up here": "您的数据会显示在这里",
"Once you create invoices you will see what is outstanding, overdue and paid — all in one place.": "开了发票之后，未收、逾期和已付金额都会集中显示在这里。",
"Outstanding": "未收款",
"Overdue": "逾期",
"Received this month": "本月收款",
"Invoiced this year": "今年开票",
"Last 6 months": "近 6 个月",
"Invoiced": "开票",
"Received": "收款",
"Needs attention": "需要处理",
"All caught up": "全部处理好了",
"No overdue invoices right now.": "目前没有逾期发票。",
"Recent invoices": "最近的发票",
"No invoices yet": "还没有发票",
"Your latest invoices will show up here.": "最新发票会显示在这里。",
"Draft": "草稿",
"Sent": "已发送",
"Partially paid": "部分付款",
"Paid": "已付款",
"Void": "作废",
"Invoice": "发票",
"Customer": "客户",
"Issued": "开具",
"Due": "到期",
"Amount": "金额",
"Balance": "余额",
"Status": "状态",
"All": "全部",
"Unpaid": "未付",
"Export": "导出",
"Export all invoices to Excel (CSV)": "把所有发票导出为 Excel（CSV）",
"Search number or customer…": "搜索编号或客户…",
"Nothing found": "没有找到",
"Try another filter or search term.": "换个筛选或关键词试试。",
"Create your first invoice — it only takes a minute.": "开第一张发票吧，只需一分钟。",
"Select a customer…": "选择客户…",
"No customers yet — add one": "还没有客户——先添加一位",
"＋ Add a new customer…": "＋ 添加新客户…",
"New": "新增",
"New customer": "新客户",
"Invoice number": "发票号码",
"Issue date": "开具日期",
"Due date": "到期日",
"Payment due in": "付款期限",
"Choose…": "选择…",
"On receipt": "收到即付",
"7 days": "7 天",
"14 days": "14 天",
"30 days": "30 天",
"60 days": "60 天",
"Tip: start typing to pick a saved item": "提示：输入文字即可选择已保存的商品",
"Description": "项目",
"Qty": "数量",
"Price": "单价",
"Item or service": "商品或服务",
"Details (optional)": "详情（可选）",
"Remove": "移除",
"Add line": "添加一行",
"Bank name, account name & number, DuitNow / PayNow…": "银行名称、户口名称和号码、DuitNow / PayNow…",
"Bank name, account name and number, DuitNow / PayNow…": "银行名称、户口名称和号码、DuitNow / PayNow…",
"Terms & conditions": "条款与条件",
"Payment terms, late fees, etc.": "付款条款、逾期费用等",
"Notes": "备注",
"Shown on the invoice, e.g. a thank-you note": "显示在发票上，例如感谢语",
"Save as default": "设为默认",
"Saved as default for new invoices": "已设为新发票的默认值",
"Subtotal": "小计",
"Discount": "折扣",
"Tax name": "税种名称",
"Tax rate": "税率",
"Save as draft": "存为草稿",
"Save & mark as sent": "保存并标记为已发送",
"Save changes": "保存更改",
"Invoice created": "发票已建立",
"Invoice saved": "发票已保存",
"Please choose a customer.": "请选择客户。",
"Invoice number is required.": "请填写发票号码。",
"Every line item needs a description.": "每一行都需要填写项目名称。",
"Add at least one line item.": "请至少添加一行。",
"Who is this invoice for?": "这张发票开给谁？",
"Add your customer once. Next time, just pick them from the list.": "客户只需添加一次，下次直接从列表选择。",
"Name": "名称",
"Company": "公司",
"Person or business name": "个人或公司名称",
"For sending by e-mail": "用于电邮发送",
"For WhatsApp, e.g. 012-345 6789": "用于 WhatsApp，例如 012-345 6789",
"Billing address": "账单地址",
"Tax / Registration no.": "税号 / 注册号",
"Private notes": "私人备注",
"Only you can see this": "只有您看得到",
"Customer added": "客户已添加",
"Customer saved": "客户已保存",
"Customer name is required.": "请填写客户名称。",
"Edit": "编辑",
"Print": "打印",
"PDF": "PDF",
"Send reminder": "发送提醒",
"Send balance": "发送余额通知",
"Mark as sent": "标记为已发送",
"Back to draft": "退回草稿",
"Delivery order (PDF)": "送货单（PDF）",
"Duplicate": "复制",
"Mark as void": "标记为作废",
"Restore invoice": "恢复发票",
"Delete invoice": "删除发票",
"Ready to send?": "准备发送了吗？",
"Send it by WhatsApp or e-mail — it's marked as sent automatically.": "通过 WhatsApp 或电邮发送，会自动标记为已发送。",
"Balance due": "未付余额",
"Fully paid — thank you!": "已全额付款——谢谢！",
"This invoice is void": "此发票已作废",
"Payments & receipts": "收款与收据",
"Add": "添加",
"Download receipt (PDF)": "下载收据（PDF）",
"Send receipt": "发送收据",
"Remove payment": "删除收款",
"No payments yet. When the customer pays, record it here and a receipt is created.": "还没有收款。客户付款后在这里记录，系统会自动生成收据。",
"LHDN e-Invoice": "LHDN 电子发票",
"Details missing": "资料不完整",
"Details complete": "资料齐全",
"All the details MyInvois asks for are filled in.": "MyInvois 需要的资料都已填写。",
"Eazy Invoice collects these details for you. It does not submit to MyInvois.": "Eazy Invoice 帮您整理这些资料，但不会提交到 MyInvois。",
"Delivery order": "送货单",
"Date": "日期",
"Method": "方式",
"Note": "备注",
"Bank transfer": "银行转账",
"DuitNow / QR": "DuitNow / QR",
"Cash": "现金",
"Card": "刷卡",
"E-wallet": "电子钱包",
"Cheque": "支票",
"Other": "其他",
"Reference number, etc. (optional)": "参考号码等（可选）",
"A receipt is created automatically. You can send it right after.": "系统会自动生成收据，之后可以直接发送。",
"Save payment": "保存收款",
"Payment recorded": "收款已记录",
"Payment removed": "收款已删除",
"Not now": "稍后",
"Send it to your customer now? You can also find it under Payments & receipts.": "现在发给客户吗？之后也可以在“收款与收据”里找到。",
"Remove payment?": "删除这笔收款？",
"The invoice balance will go back up by this amount. Its receipt number will not be reused.": "发票余额会加回这笔金额，收据号码不会重复使用。",
"Marked as sent": "已标记为已发送",
"Moved back to draft": "已退回草稿",
"Mark as void?": "标记为作废？",
"Use this when an invoice was issued by mistake. It stays in your records but no longer counts as money owed.": "发票开错时使用。记录会保留，但不再计入应收款。",
"Invoice voided": "发票已作废",
"Copy created as draft": "已复制为草稿",
"Delete this invoice?": "删除这张发票？",
"Delete": "删除",
"Invoice deleted": "发票已删除",
"Creating PDF…": "正在生成 PDF…",
"The PDF could not be created. Please try again.": "PDF 生成失败，请再试一次。",
"Could not create the PDF.": "无法生成 PDF。",
"WhatsApp": "WhatsApp",
"Save the PDF": "保存 PDF",
"Save PDF": "保存 PDF",
"Open WhatsApp with the message": "打开 WhatsApp 并带入信息",
"Then attach the PDF in the chat (drag it in, or tap the paperclip).": "然后在聊天中附上 PDF（直接拖进去，或点回形针图标）。",
"Open WhatsApp": "打开 WhatsApp",
"WhatsApp number": "WhatsApp 号码",
"Empty = choose the chat in WhatsApp": "留空 = 在 WhatsApp 里选择聊天",
"Message": "信息",
"To": "收件人",
"customer@email.com": "customer@email.com",
"Subject": "主题",
"Send e-mail": "发送电邮",
"Sending…": "正在发送…",
"Opens your e-mail app — attach the saved PDF there.": "会打开您的电邮软件，请在那里附上已保存的 PDF。",
"Send directly with the PDF attached →": "直接发送并自动附上 PDF →",
"Open e-mail app": "打开电邮软件",
"WhatsApp is opening…": "正在打开 WhatsApp…",
"Your e-mail app is opening…": "正在打开电邮软件…",
"E-mail sent": "电邮已发送",
"Send a reminder": "发送提醒",
"Payment recorded ": "收款已记录 ",
"Search customers…": "搜索客户…",
"Contact": "联系方式",
"Edit customer": "编辑客户",
"No customers yet": "还没有客户",
"Add the people and businesses you bill. Their details are filled in automatically on each invoice.": "添加您要开票的个人或公司，资料会自动带入每张发票。",
"Delete customer?": "删除客户？",
"Customer deleted": "客户已删除",
"New item": "新商品",
"Edit item": "编辑商品",
"Item": "商品",
"Unit": "单位",
"No saved items yet": "还没有保存的商品",
"Save the products and services you sell often, then pick them while creating an invoice.": "保存常卖的商品和服务，开发票时直接选择。",
"Add your first item": "添加第一个商品",
"Add item": "添加商品",
"e.g. Website design": "例如：网站设计",
"Shown under the item name on invoices (optional)": "显示在发票的商品名称下方（可选）",
"e.g. hour, pcs, month": "例如：小时、件、月",
"Item added": "商品已添加",
"Item saved": "商品已保存",
"Delete item?": "删除商品？",
"Existing invoices are not affected.": "已开的发票不受影响。",
"Item deleted": "商品已删除",
"Item name is required.": "请填写商品名称。",
"e-Invoice classification code": "电子发票分类代码",
"LHDN e-Invoice details": "LHDN 电子发票资料",
"TIN (Tax Identification No.)": "TIN（税务识别号）",
"SST registration no.": "SST 注册号",
"ID type": "证件类型",
"ID number": "证件号码",
"Business reg. no. (BRN)": "公司注册号（BRN）",
"MyKad / NRIC": "身份证（MyKad）",
"Passport": "护照",
"Army / police ID": "军警证件",
"If registered": "如已注册",
"e.g. C1234567890 or IG…": "例如：C1234567890 或 IG…",
"e.g. 202401012345": "例如：202401012345",
"Turn on if you need to issue e-Invoices in Malaysia. Adds the extra fields MyInvois asks for.": "需要在马来西亚开电子发票时开启，会加上 MyInvois 需要的额外栏位。",
"e-Invoice details": "电子发票资料",
"— Eazy Invoice collects these; it does not submit to MyInvois": "—— Eazy Invoice 只整理资料，不会提交到 MyInvois",
"MSIC code": "MSIC 代码",
"5 digits, e.g. 47190": "5 位数，例如 47190",
"Business activity description": "业务活动描述",
"e.g. Retail sale of general goods": "例如：杂货零售",
"Default classification code": "默认分类代码",
"Used for items without their own code. 022 = Others.": "用于没有设定代码的商品。022 = 其他。",
"e.g. C1234567890": "例如：C1234567890",
"Business profile": "商家资料",
"Shown at the top of every invoice, receipt and delivery order.": "显示在每张发票、收据和送货单顶部。",
"Tax ID": "税号",
"e.g. SSM number": "例如：SSM 注册号",
"e.g. SST / GST number": "例如：SST / GST 号码",
"Invoices & numbering": "发票与编号",
"Used when you create a new invoice. You can change them on each invoice.": "新建发票时使用，每张发票仍可单独修改。",
"Currency symbol": "货币符号",
"Payment due (days)": "付款期限（天）",
"SST, GST, VAT…": "SST、GST、VAT…",
"Default tax rate (%)": "默认税率（%）",
"Filled in on every new invoice. You can still change it on each invoice.": "每张新发票都会自动填入，仍可单独修改。",
"Default notes": "默认备注",
"Default terms": "默认条款",
"Numbering": "编号",
"Invoice prefix": "发票前缀",
"INV- → INV-0001": "INV- → INV-0001",
"Next invoice no.": "下一个发票号",
"Digits": "位数",
"Receipt prefix": "收据前缀",
"Next receipt no.": "下一个收据号",
"Delivery order prefix": "送货单前缀",
"Next delivery order no.": "下一个送货单号",
"E-mail sending": "电邮发送",
"— optional": "—— 可选",
"Send invoices and receipts straight from Eazy Invoice, with the PDF attached. Without this, your e-mail app opens instead.": "直接从 Eazy Invoice 发送发票和收据并自动附上 PDF。未设定时会改为打开您的电邮软件。",
"Ready": "已就绪",
"Off": "关闭",
"Gmail": "Gmail",
"Outlook / Microsoft 365": "Outlook / Microsoft 365",
"Yahoo": "Yahoo",
"Your e-mail address": "您的电邮地址",
"App password": "应用专用密码",
"App Password": "App Password（应用专用密码）",
"Mail server (SMTP)": "邮件服务器（SMTP）",
"Port": "端口",
"587 (most) or 465": "587（大部分）或 465",
"Sender name": "发件人名称",
"Send a test e-mail": "发送测试电邮",
"Remove password": "移除密码",
"Connected": "已连接",
"Disconnect": "断开连接",
"Connect another address": "连接另一个邮箱",
"Where is your e-mail?": "您用的是哪家邮箱？",
"My own hosting": "自己的主机邮箱",
"Make an app password": "生成应用专用密码",
"Open the page": "打开设置页面",
"Paste it here": "粘贴到这里",
"Sign in with your mailbox": "填写邮箱账号",
"E-mail password": "邮箱密码",
"Connect and send a test": "连接并发送测试",
"The right server is found for you. A test e-mail goes to your own address, and nothing is saved unless it works.": "系统会自动找到正确的服务器，并发一封测试电邮给您自己。成功了才会保存。",
"Manual settings": "手动设置",
"Save and send a test": "保存并发送测试",
"The name your customers see.": "客户收到电邮时看到的名称。",
"Connecting…": "正在连接…",
"E-mail disconnected": "邮箱已断开",
"Security → App Passwords → Generate New Password": "在页面里点 Security → App Passwords → Generate New Password",
"Zoho’s free plan may not let other apps send e-mail. Paid plans can.": "Zoho 免费版可能不允许其他软件发信，付费版可以。",
"Type a name, then press Create": "输入一个名称，再点 Create",
"Turn on 2-Step Verification in your Google account first, otherwise this page is not available.": "请先在 Google 账号开启两步验证，否则打不开这个页面。",
"For work addresses. Your Microsoft 365 admin must have Authenticated SMTP turned on. Personal Outlook and Hotmail addresses no longer work.": "适用于公司邮箱，需要 Microsoft 365 管理员开启 Authenticated SMTP。个人的 Outlook 和 Hotmail 邮箱已经不能用。",
"Generate app password": "在页面里点 Generate app password",
"Sign-In and Security → App-Specific Passwords": "在页面里点 Sign-In and Security → App-Specific Passwords",
"Turn on two-factor authentication for your Apple Account first.": "请先为 Apple 账号开启双重认证。",
"For e-mail that came with your website, such as cPanel. The mail server is found from your address.": "适用于网站主机附带的邮箱，例如 cPanel。系统会根据您的邮箱地址找到服务器。",
"Choose your e-mail provider.": "请选择您的邮箱服务商。",
"Enter the password.": "请输入密码。",
"The password was not accepted. Use an app password made for Eazy Invoice, not the password you sign in with.": "密码不对。请使用为 Eazy Invoice 生成的应用专用密码，不是平时登录用的密码。",
"The password was not accepted. Check the e-mail address and the password.": "密码不对。请检查邮箱地址和密码。",
"Microsoft has sending by password switched off for this mailbox. Ask your Microsoft 365 admin to turn on Authenticated SMTP for it.": "Microsoft 关闭了这个邮箱的密码发信功能。请让 Microsoft 365 管理员为它开启 Authenticated SMTP。",
"Microsoft no longer lets apps send from personal Outlook and Hotmail addresses with a password. Use another address, such as Gmail or Zoho.": "Microsoft 不再允许软件用密码从个人 Outlook 和 Hotmail 邮箱发信。请改用其他邮箱，例如 Gmail 或 Zoho。",
"No mail server found for this address. Ask your hosting company for the mail server name and fill it in under Manual settings.": "找不到这个邮箱的服务器。请向主机商询问邮件服务器名称，再填到「手动设置」。",
"The mail server could not be reached. Sending ports 465 and 587 may be blocked here: ask your hosting or internet company to open them.": "连接不到邮件服务器。发信端口 465 和 587 可能被封锁，请让主机商或网络公司开放。",
"Language · Bahasa · 语言": "Language · Bahasa · 语言",
"Language": "语言",
"The app and your documents can use different languages.": "软件界面和单据可以使用不同语言。",
"App language": "界面语言",
"Documents & messages to customers": "单据及发给客户的信息",
"Invoices, receipts, delivery orders, WhatsApp and e-mail messages.": "发票、收据、送货单，以及 WhatsApp 和电邮信息。",
"Appearance": "外观",
"These details appear on every invoice. Only the name is required — you can change everything later in Settings.": "这些资料会显示在每张发票上。只有商家名称必填，其余以后都可以在设置里修改。",
"Invoice style": "发票风格",
"Colour": "颜色",
"Classic": "经典",
"Minimal": "简约",
"Bold": "醒目",
"Invoice style and accent colour for the app and your documents.": "发票风格，以及软件和单据的主题色。",
"Accent colour for the app and your documents.": "软件和单据的主题色。",
"Custom": "自定义",
"Save settings": "保存设置",
"Settings saved": "设置已保存",
"Security": "安全",
"No password — anyone using this computer can open Eazy Invoice.": "未设密码——任何使用这台电脑的人都能打开 Eazy Invoice。",
"A password is required each time you open Eazy Invoice.": "每次打开 Eazy Invoice 都需要输入密码。",
"Protected": "已保护",
"Set a password": "设置密码",
"Change password": "修改密码",
"Data & export": "资料与导出",
"Everything is stored on this computer in one SQLite file.": "所有资料都以一个 SQLite 文件保存在这台电脑。",
"Data file": "资料文件",
"Kept in this folder no matter where the app is, so you can move or replace the app safely. A copy is also saved automatically every day (last 14 days) in the": "无论软件放在哪里，资料都保存在这个文件夹，所以可以放心移动或替换软件。系统每天也会自动备份一份（保留最近 14 天），存放在",
"backups": "backups",
"folder.": "",
"Download backup": "下载备份",
"Restore from backup…": "从备份恢复…",
"Open data folder": "打开资料文件夹",
"Export to Excel (CSV)": "导出为 Excel（CSV）",
"Invoice lines": "发票明细",
"Updates & help": "更新与帮助",
"Check for updates automatically": "自动检查更新",
"Looks for a new version when the app opens. Your data is backed up before every update.": "打开软件时检查新版本，每次更新前都会先备份资料。",
"Check for updates now": "立即检查更新",
"Checking…": "正在检查…",
"Show the Get-started checklist": "重新显示新手清单",
"Automatic update checks on": "已开启自动检查更新",
"Automatic update checks off": "已关闭自动检查更新",
"Business name is required.": "请填写商家名称。",
"Current password": "当前密码",
"New password": "新密码",
"Confirm new password": "确认新密码",
"At least 4 characters": "至少 4 个字符",
"Save password": "保存密码",
"Password saved": "密码已保存",
"Password removed": "密码已移除",
"You will need this password every time you open Eazy Invoice. There is no way to recover it, so keep it somewhere safe.": "每次打开 Eazy Invoice 都需要这个密码，忘记了无法找回，请妥善保管。",
"The passwords do not match.": "两次输入的密码不一致。",
"Current password is incorrect.": "当前密码不正确。",
"Use at least 4 characters.": "请至少使用 4 个字符。",
"Restore from backup?": "从备份恢复？",
"Restore": "恢复",
"Restoring…": "正在恢复…",
"Could not restore that file.": "无法恢复这个文件。",
"Export failed.": "导出失败。",
"Update available": "有新版本",
"Later": "稍后",
"Update now": "立即更新",
"Download": "下载",
"Downloading. Please keep this window open.": "正在下载，请不要关闭这个窗口。",
"Installed. Restarting Eazy Invoice…": "已安装，正在重新启动 Eazy Invoice…",
"The update is installed. Please open": "更新已安装，请重新打开",
"again.": "。",
"Welcome back": "欢迎回来",
"Password": "密码",
"Unlock": "解锁",
"Wrong password. Please try again.": "密码错误，请再试一次。",
"Quit Eazy Invoice?": "退出 Eazy Invoice？",
"The app will stop running. Your data is already saved. Open Eazy Invoice again whenever you need it.": "软件将停止运行，资料已保存。需要时再打开 Eazy Invoice 即可。",
"See you next time": "下次见",
"Eazy Invoice has stopped. You can close this window.": "Eazy Invoice 已停止，可以关闭这个窗口。",
"Eazy Invoice has stopped": "Eazy Invoice 已停止",
"The app is no longer running, so changes can't be saved. Open": "软件已停止运行，更改无法保存。请重新打开",
"again, then reload this window.": "，然后重新载入这个窗口。",
"Reload": "重新载入",
"Eazy Invoice is not running.": "Eazy Invoice 没有在运行。",
"Something went wrong.": "出了点问题。",
"This month": "本月",
"This year": "今年",
"Last 7 days": "近 7 天",
"Last 30 days": "近 30 天",
"Last 90 days": "近 90 天",
"Monthly": "按月",
"Yearly": "按年",
"to": "至",
"Previous month": "上个月",
"Next month": "下个月",
"Invoiced vs received": "开票 vs 收款",
"Collected": "已收",
"Invoices in this period": "本期发票",
"Drafts and void invoices are not counted": "不计草稿和作废发票",
"From invoices issued in this period": "来自本期开出的发票",
"Payments dated in this period": "本期日期的收款",
"Previous": "上一页",
"Next": "下一页",
"Go to page": "跳到",
"New vs previous period": "本期新增",
"Unpaid (not due)": "未付（未到期）",
"No change vs previous period": "与上期持平",
"Same as previous period": "与上期相同",
"Invoice status": "发票状态",
"Payments by method": "按方式统计收款",
"Top customers": "主要客户",
"Top items": "热销商品",
"Still unpaid": "仍未付",
"Tax collected": "已收税款",
"Export CSV": "导出 CSV",
"No invoices in this period.": "本期没有发票。",
"No invoices in this period": "本期没有发票",
"No invoices in this period to export.": "本期没有可导出的发票。",
"No customers billed in this period.": "本期没有向客户开票。",
"No items sold in this period.": "本期没有卖出商品。",
"No payments received in this period.": "本期没有收到付款。",
"Pick another month or year, or choose a custom date range.": "请选择其他月份或年份，或自定日期范围。",
"· by day": "· 按日",
"· by month": "· 按月",
"MYR — Malaysian Ringgit": "MYR — 马来西亚令吉",
"SGD — Singapore Dollar": "SGD — 新加坡元",
"USD — US Dollar": "USD — 美元",
"EUR — Euro": "EUR — 欧元",
"GBP — British Pound": "GBP — 英镑",
"CNY — Chinese Yuan": "CNY — 人民币",
"HKD — Hong Kong Dollar": "HKD — 港币",
"TWD — New Taiwan Dollar": "TWD — 新台币",
"AUD — Australian Dollar": "AUD — 澳元",
"IDR — Indonesian Rupiah": "IDR — 印尼盾",
"THB — Thai Baht": "THB — 泰铢",
"PHP — Philippine Peso": "PHP — 菲律宾比索",
"JPY — Japanese Yen": "JPY — 日元",
"INR — Indian Rupee": "INR — 印度卢比",
"Mar": "3月",
"May": "5月",
"Aug": "8月",
"Oct": "10月",
"Dec": "12月",
"Jan": "1月",
"Feb": "2月",
"Apr": "4月",
"Jun": "6月",
"Jul": "7月",
"Sep": "9月",
"Nov": "11月",
"Set up e-mail sending in Settings first.": "请先在设置中设定电邮发送。",
"Enter a valid e-mail address.": "请输入有效的电邮地址。",
"Payment amount must be more than zero.": "收款金额必须大于零。",
"This invoice is void.": "此发票已作废。",
"Invoice not found.": "找不到这张发票。",
"Payment not found.": "找不到这笔收款。",
"Choose a backup file.": "请选择备份文件。",
"That file is too large.": "文件太大。",
"Please choose an image file.": "请选择图片文件。",
"That image could not be read.": "无法读取这张图片。",
"Choose a date range.": "请选择日期范围。",
"You already have the latest version.": "您已经是最新版本。",
"Updates are turned off in this copy.": "此版本已关闭更新。",
"The update information on the server is not valid.": "服务器上的更新资料无效。",
"The downloaded file failed the safety check (checksum mismatch). Update cancelled.": "下载的文件未通过安全检查（校验码不符），已取消更新。",
"Automatic install only works in the Windows app. Download the new version from GitHub.": "自动安装只适用于 Windows 版，请到 GitHub 下载新版本。",
"Could not replace the app file. Update cancelled; nothing was changed.": "无法替换软件文件，已取消更新，没有任何改动。",
"This link cannot be opened.": "无法打开这个链接。",
"Welcome to Eazy Invoice! Your Tommy Invoice data was moved over automatically.": "欢迎使用 Eazy Invoice！您的 Tommy Invoice 资料已自动迁移过来。",
"Receipts and delivery orders need the fpdf2 package: run  pip install fpdf2 pillow": "收据和送货单需要 fpdf2：请执行  pip install fpdf2 pillow"
});
TRX.ms.push([/^(\d+) of (\d+) done — nice!$/,"$1 daripada $2 selesai — bagus!"],
[/^Due (.+)$/,"Tarikh akhir $1"],
[/^(\d+) days overdue$/,"Lewat $1 hari"],
[/^(\d+) past due date$/,"$1 melepasi tarikh akhir"],
[/^(\d+) unpaid invoices?$/,"$1 invois belum dibayar"],
[/^(\d+) invoices? · (\d+) customers?$/,"$1 invois · $2 pelanggan"],
[/^(\d+) invoices? · avg (.+)$/,"$1 invois · purata $2"],
[/^(\d+) invoices? ·$/,"$1 invois ·"],
[/^(\d+) invoices?$/,"$1 invois"],
[/^(\d+) customers?$/,"$1 pelanggan"],
[/^(\d+) payments?$/,"$1 bayaran"],
[/^Receipt (\S+) is ready\.$/,"Resit $1 sudah sedia."],
[/^Receipt (\S+)$/,"Resit $1"],
[/^Send invoice (.+)$/,"Hantar invois $1"],
[/^Send receipt (.+)$/,"Hantar resit $1"],
[/^Edit (\S*\d\S*)$/,"Sunting $1"],
[/^You're ready, (.+)!$/,"Anda sudah sedia, $1!"],
[/^(.+) is locked\.$/,"$1 dikunci."],
[/^(.+) will be removed permanently\.$/,"$1 akan dipadam secara kekal."],
[/^(.+) and its payments will be permanently deleted\. This cannot be undone\.$/,"$1 dan bayarannya akan dipadam secara kekal. Tindakan ini tidak boleh dibatalkan."],
[/^Add the TIN of (.+)$/,"Tambah TIN bagi $1"],
[/^Add the BRN \/ NRIC \/ passport no\. of (.+)$/,"Tambah no. BRN / MyKad / pasport bagi $1"],
[/^Add the address of (.+)$/,"Tambah alamat bagi $1"],
[/^Add the phone number of (.+)$/,"Tambah nombor telefon bagi $1"],
[/^Add your TIN \(Settings → Business profile\)$/,"Tambah TIN anda (Tetapan → Profil perniagaan)"],
[/^Add your registration no\. \(BRN\)$/,"Tambah no. pendaftaran anda (BRN)"],
[/^Add your MSIC code$/,"Tambah kod MSIC anda"],
[/^Add your business activity description$/,"Tambah penerangan aktiviti perniagaan anda"],
[/^Add your business address$/,"Tambah alamat perniagaan anda"],
[/^Add your phone number$/,"Tambah nombor telefon anda"],
[/^Eazy Invoice (\S+) · free and open source$/,"Eazy Invoice $1 · percuma dan sumber terbuka"],
[/^Eazy Invoice (\S+) is available$/,"Eazy Invoice $1 kini tersedia"],
[/^Version (\S+) — click to install$/,"Versi $1 — klik untuk pasang"],
[/^You have version (\S+)\. The update downloads, installs and restarts the app by itself — about a minute\. Your data is backed up first and stays exactly as it is\.$/,"Anda menggunakan versi $1. Kemas kini dimuat turun, dipasang dan aplikasi dimulakan semula secara automatik — kira-kira seminit. Data anda disandarkan dahulu dan kekal seperti sedia ada."],
[/^You have version (\S+)\. Download the new version from GitHub and replace this copy\. Your data stays where it is\.$/,"Anda menggunakan versi $1. Muat turun versi baharu dari GitHub dan gantikan salinan ini. Data anda kekal di tempatnya."],
[/^Updating to (\S+)…$/,"Mengemas kini ke $1…"],
[/^Updated to Eazy Invoice (\S+)$/,"Dikemas kini ke Eazy Invoice $1"],
[/^You have the latest version \((\S+)\)$/,"Anda menggunakan versi terkini ($1)"],
[/^Saved (.+) to Downloads$/,"$1 disimpan ke folder Downloads"],
[/^Saved (.+)$/,"Disimpan: $1"],
[/^Test e-mail sent to (.+)$/,"E-mel ujian dihantar kepada $1"],
[/^Connected\. Test e-mail sent to (.+)$/,"Disambungkan. E-mel ujian dihantar kepada $1"],
[/^The security certificate of (.+) does not match its name\..*$/,"Sijil keselamatan $1 tidak sepadan dengan namanya. Tanya syarikat hosting anda nama pelayan mel yang betul dan isikan di Tetapan manual."],
[/^Restored (.+)$/,"Dipulihkan: $1"],
[/^Amount \((.+)\)$/,"Amaun ($1)"],
[/^Price \((.+)\)$/,"Harga ($1)"],
[/^Invoiced (.*\d.*)$/,"Diinvois $1"],
[/^Received (.*\d.*)$/,"Diterima $1"],
[/^(.+) unpaid$/,"$1 belum dibayar"],
[/^(.+) · discounts given (.+)$/,"$1 · diskaun diberi $2"],
[/^Qty (\S+) · on (\d+) invoices?$/,"Kuantiti $1 · dalam $2 invois"],
[/^([^\n]*)\nInvoiced: ([^\n]*)\nReceived: ([^\n]*)$/,"$1\nDiinvois: $2\nDiterima: $3"],
[/^Invoice number (.+) is already used\.$/,"Nombor invois $1 sudah digunakan."],
[/^This customer has (\d+) invoice\(s\)\. Delete those invoices first\.$/,"Pelanggan ini mempunyai $1 invois. Padam invois tersebut dahulu."],
[/^Could not check for updates \((.+)\)\. Check your internet connection\.$/,"Tidak dapat menyemak kemas kini ($1). Semak sambungan internet anda."],
[/^Could not send the e-mail: (.+)$/,"E-mel tidak dapat dihantar: $1"],
[/^E-mail login failed\..*$/,"Log masuk e-mel gagal. Semak alamat e-mel dan kata laluan di Tetapan (Gmail dan Outlook memerlukan App Password, bukan kata laluan biasa)."],
[/^Download failed \((.+)\)\. Please try again\.$/,"Muat turun gagal ($1). Sila cuba lagi."],
[/^Eazy Invoice cannot write to (.+?)\. .*$/,"Eazy Invoice tidak dapat menulis ke $1. Pindahkan aplikasi ke folder milik anda (contohnya Desktop atau Documents), atau muat turun versi baharu dari GitHub."],
[/^All current data will be replaced with$/,"Semua data semasa akan digantikan dengan"],
[/^\. Your current data is first saved as a safety copy in the backups folder\.$/,". Data semasa anda disimpan dahulu sebagai salinan keselamatan dalam folder backups."],
[/^Load your data from$/,"Muatkan data anda daripada"]);
TRX.zh.push([/^(\d+) of (\d+) done — nice!$/,"已完成 $1/$2，很好！"],
[/^Due (.+)$/,"$1 到期"],
[/^(\d+) days overdue$/,"逾期 $1 天"],
[/^(\d+) past due date$/,"$1 张已逾期"],
[/^(\d+) unpaid invoices?$/,"$1 张未付发票"],
[/^(\d+) invoices? · (\d+) customers?$/,"$1 张发票 · $2 位客户"],
[/^(\d+) invoices? · avg (.+)$/,"$1 张发票 · 平均 $2"],
[/^(\d+) invoices? ·$/,"$1 张发票 ·"],
[/^(\d+) invoices?$/,"$1 张发票"],
[/^(\d+) customers?$/,"$1 位客户"],
[/^(\d+) payments?$/,"$1 笔付款"],
[/^Receipt (\S+) is ready\.$/,"收据 $1 已生成。"],
[/^Receipt (\S+)$/,"收据 $1"],
[/^Send invoice (.+)$/,"发送发票 $1"],
[/^Send receipt (.+)$/,"发送收据 $1"],
[/^Edit (\S*\d\S*)$/,"编辑 $1"],
[/^You're ready, (.+)!$/,"$1，准备就绪！"],
[/^(.+) is locked\.$/,"$1 已锁定。"],
[/^(.+) will be removed permanently\.$/,"$1 将被永久删除。"],
[/^(.+) and its payments will be permanently deleted\. This cannot be undone\.$/,"$1 及其收款记录将被永久删除，且无法恢复。"],
[/^Add the TIN of (.+)$/,"添加 $1 的 TIN"],
[/^Add the BRN \/ NRIC \/ passport no\. of (.+)$/,"添加 $1 的 BRN / 身份证 / 护照号码"],
[/^Add the address of (.+)$/,"添加 $1 的地址"],
[/^Add the phone number of (.+)$/,"添加 $1 的电话号码"],
[/^Add your TIN \(Settings → Business profile\)$/,"添加您的 TIN（设置 → 商家资料）"],
[/^Add your registration no\. \(BRN\)$/,"添加您的注册号（BRN）"],
[/^Add your MSIC code$/,"添加您的 MSIC 代码"],
[/^Add your business activity description$/,"添加您的业务活动描述"],
[/^Add your business address$/,"添加您的商家地址"],
[/^Add your phone number$/,"添加您的电话号码"],
[/^Eazy Invoice (\S+) · free and open source$/,"Eazy Invoice $1 · 免费开源"],
[/^Eazy Invoice (\S+) is available$/,"Eazy Invoice $1 已推出"],
[/^Version (\S+) — click to install$/,"版本 $1 · 点击安装"],
[/^You have version (\S+)\. The update downloads, installs and restarts the app by itself — about a minute\. Your data is backed up first and stays exactly as it is\.$/,"您目前是 $1 版。更新会自动下载、安装并重启软件，大约一分钟。资料会先备份，完全不受影响。"],
[/^You have version (\S+)\. Download the new version from GitHub and replace this copy\. Your data stays where it is\.$/,"您目前是 $1 版。请到 GitHub 下载新版本替换这个文件，资料不受影响。"],
[/^Updating to (\S+)…$/,"正在更新到 $1…"],
[/^Updated to Eazy Invoice (\S+)$/,"已更新到 Eazy Invoice $1"],
[/^You have the latest version \((\S+)\)$/,"已经是最新版本（$1）"],
[/^Saved (.+) to Downloads$/,"已保存 $1 到“下载”文件夹"],
[/^Saved (.+)$/,"已保存 $1"],
[/^Test e-mail sent to (.+)$/,"测试电邮已发送到 $1"],
[/^Connected\. Test e-mail sent to (.+)$/,"已连接，测试电邮已发送到 $1"],
[/^The security certificate of (.+) does not match its name\..*$/,"$1 的安全证书和名称不符。请向主机商询问正确的邮件服务器名称，再填到「手动设置」。"],
[/^Restored (.+)$/,"已恢复 $1"],
[/^Amount \((.+)\)$/,"金额（$1）"],
[/^Price \((.+)\)$/,"单价（$1）"],
[/^Invoiced (.*\d.*)$/,"开票 $1"],
[/^Received (.*\d.*)$/,"收款 $1"],
[/^(.+) unpaid$/,"$1 未付"],
[/^(.+) · discounts given (.+)$/,"$1 · 已给折扣 $2"],
[/^Qty (\S+) · on (\d+) invoices?$/,"数量 $1 · 共 $2 张发票"],
[/^([^\n]*)\nInvoiced: ([^\n]*)\nReceived: ([^\n]*)$/,"$1\n开票：$2\n收款：$3"],
[/^Invoice number (.+) is already used\.$/,"发票号码 $1 已被使用。"],
[/^This customer has (\d+) invoice\(s\)\. Delete those invoices first\.$/,"这位客户有 $1 张发票，请先删除这些发票。"],
[/^Could not check for updates \((.+)\)\. Check your internet connection\.$/,"无法检查更新（$1），请检查网络连接。"],
[/^Could not send the e-mail: (.+)$/,"电邮发送失败：$1"],
[/^E-mail login failed\..*$/,"电邮登录失败。请检查设置中的电邮地址和密码（Gmail 和 Outlook 需要使用应用专用密码，而不是普通密码）。"],
[/^Download failed \((.+)\)\. Please try again\.$/,"下载失败（$1），请再试一次。"],
[/^Eazy Invoice cannot write to (.+?)\. .*$/,"Eazy Invoice 无法写入 $1。请把软件移到您自己的文件夹（例如桌面或“文档”），或到 GitHub 下载新版本。"],
[/^All current data will be replaced with$/,"当前所有资料将被替换为"],
[/^\. Your current data is first saved as a safety copy in the backups folder\.$/,"。当前资料会先在 backups 文件夹保存一份安全备份。"],
[/^Load your data from$/,"从这个文件载入资料："]);
Object.assign(TR.ms,{"Switch company": "Tukar syarikat", "Your companies": "Syarikat anda", "New company": "Syarikat baharu", "Add a company": "Tambah syarikat", "Manage companies": "Urus syarikat", "Companies": "Syarikat", "Each company has its own invoices, customers, numbering and settings. Switch from the bottom-left corner.": "Setiap syarikat ada invois, pelanggan, penomboran dan tetapan sendiri. Tukar dari sudut kiri bawah.", "Open now": "Sedang dibuka", "Open": "Buka", "Delete company": "Padam syarikat", "Only one company. Add another to switch between them from the bottom-left corner.": "Hanya satu syarikat. Tambah satu lagi untuk bertukar antara syarikat dari sudut kiri bawah.", "Delete this company?": "Padam syarikat ini?", "All its invoices, customers, items and settings will be removed from Eazy Invoice. A copy of the data file is kept in the deleted-companies folder.": "Semua invois, pelanggan, item dan tetapannya akan dibuang daripada Eazy Invoice. Satu salinan fail data disimpan dalam folder deleted-companies.", "Type the company name to delete": "Taip nama syarikat untuk memadam", "To confirm, type the company name below:": "Untuk mengesahkan, taip nama syarikat di bawah:", "Company name": "Nama syarikat", "That company's password": "Kata laluan syarikat itu", "This company is protected by a password.": "Syarikat ini dilindungi kata laluan.", "The company name does not match. Type it exactly as shown.": "Nama syarikat tidak sepadan. Taip tepat seperti yang ditunjukkan.", "Wrong password for that company.": "Kata laluan salah untuk syarikat itu.", "Open another company first. The company you are using cannot be deleted.": "Buka syarikat lain dahulu. Syarikat yang sedang digunakan tidak boleh dipadam.", "This is your only company.": "Ini satu-satunya syarikat anda.", "That company was not found.": "Syarikat itu tidak dijumpai.", "Open another company": "Buka syarikat lain", "Add a new company": "Tambah syarikat baharu", "It gets its own invoices, customers, numbering and settings. Start with its name — the rest can come later.": "Ia ada invois, pelanggan, penomboran dan tetapan sendiri. Mulakan dengan namanya — yang lain boleh kemudian.", "Password protected": "Dilindungi kata laluan"});
Object.assign(TR.zh,{"Switch company": "切换公司", "Your companies": "你的公司", "New company": "新公司", "Add a company": "添加公司", "Manage companies": "管理公司", "Companies": "公司", "Each company has its own invoices, customers, numbering and settings. Switch from the bottom-left corner.": "每家公司有自己的发票、客户、编号和设置。在左下角切换。", "Open now": "使用中", "Open": "打开", "Delete company": "删除公司", "Only one company. Add another to switch between them from the bottom-left corner.": "目前只有一家公司。添加另一家后，就能在左下角切换。", "Delete this company?": "删除这家公司？", "All its invoices, customers, items and settings will be removed from Eazy Invoice. A copy of the data file is kept in the deleted-companies folder.": "它的所有发票、客户、商品和设置都会从 Eazy Invoice 移除。资料文件会另存一份在 deleted-companies 文件夹里。", "Type the company name to delete": "输入公司名称来删除", "To confirm, type the company name below:": "请在下面输入公司名称来确认：", "Company name": "公司名称", "That company's password": "这家公司的密码", "This company is protected by a password.": "这家公司设了密码。", "The company name does not match. Type it exactly as shown.": "公司名称不一致，请照上面显示的输入。", "Wrong password for that company.": "这家公司的密码不对。", "Open another company first. The company you are using cannot be deleted.": "请先打开另一家公司。正在使用的公司不能删除。", "This is your only company.": "这是你唯一的公司。", "That company was not found.": "找不到这家公司。", "Open another company": "打开另一家公司", "Add a new company": "添加新公司", "It gets its own invoices, customers, numbering and settings. Start with its name — the rest can come later.": "它会有自己的发票、客户、编号和设置。先填公司名称，其他的以后再补。", "Password protected": "已设密码"});
TRX.ms.push([/^([\d,]+–[\d,]+) of ([\d,]+)$/,"$1 daripada $2"],[/^Page (\d+) of (\d+)$/,"Halaman $1 / $2"],[/^([▲▼]) (\d+)% vs previous period$/,"$1 $2% berbanding tempoh sebelumnya"],[/^Switched to (.+)$/,"Ditukar ke $1"],[/^(.+) deleted$/,"$1 dipadam"],[/^v(\d\S*) · Check for updates$/,"v$1 · Semak kemas kini"],[/^(.*) · Password protected$/,"$1 · Dilindungi kata laluan"]);
TRX.zh.push([/^([\d,]+–[\d,]+) of ([\d,]+)$/,"第 $1 条，共 $2 条"],[/^Page (\d+) of (\d+)$/,"第 $1 / $2 页"],[/^([▲▼]) (\d+)% vs previous period$/,"比上期 $1 $2%"],[/^Switched to (.+)$/,"已切换到 $1"],[/^(.+) deleted$/,"已删除 $1"],[/^v(\d\S*) · Check for updates$/,"版本 $1 · 检查更新"],[/^(.*) · Password protected$/,"$1 · 已设密码"]);
Object.assign(TR.ms,{"This is the company you are using. Eazy Invoice opens your other company first.": "Ini syarikat yang sedang digunakan. Eazy Invoice akan membuka syarikat lain dahulu.", "This is your only company. Eazy Invoice then starts with the set-up screen.": "Ini satu-satunya syarikat anda. Eazy Invoice kemudian bermula dengan skrin persediaan.", "Shortcut added to the desktop": "Pintasan ditambah ke desktop", "On the desktop": "Di desktop", "Reset Eazy Invoice?": "Set semula Eazy Invoice?", "Eazy Invoice starts again like a new install. Every company is moved to the deleted-companies folder — nothing is erased, and the set-up screen offers to bring it back.": "Eazy Invoice bermula semula seperti baru dipasang. Setiap syarikat dipindahkan ke folder deleted-companies — tiada yang dipadam, dan skrin persediaan menawarkan untuk membawanya kembali.", "Type RESET to confirm": "Taip RESET untuk mengesahkan", "To confirm, type RESET below.": "Untuk mengesahkan, taip RESET di bawah.", "Confirm": "Sahkan", "Reset Eazy Invoice": "Set semula Eazy Invoice", "Reset Eazy Invoice…": "Set semula Eazy Invoice…", "Start again like a new install. Every company is moved to the deleted-companies folder (nothing is erased), and the set-up screen offers to bring it back.": "Mula semula seperti baru dipasang. Setiap syarikat dipindahkan ke folder deleted-companies (tiada yang dipadam), dan skrin persediaan menawarkan untuk membawanya kembali.", "Type RESET to confirm.": "Taip RESET untuk mengesahkan.", "Desktop shortcut": "Pintasan desktop", "Add a desktop shortcut": "Tambah pintasan desktop", "Earlier data found on this computer": "Data lama dijumpai di komputer ini", "Bring a company back with all its invoices and customers, or start fresh below.": "Bawa kembali syarikat dengan semua invois dan pelanggannya, atau mula baharu di bawah.", "Bring back": "Bawa kembali", "Shortcut on the desktop": "Pintasan di desktop", "Add a shortcut to the desktop": "Tambah pintasan ke desktop", "Data can only be brought back into a new, empty company.": "Data hanya boleh dibawa kembali ke syarikat baharu yang kosong.", "That data was not found.": "Data itu tidak dijumpai.", "Desktop shortcuts can be made by the Windows app only.": "Pintasan desktop hanya boleh dibuat oleh aplikasi Windows.", "Could not make the shortcut on the desktop.": "Pintasan tidak dapat dibuat di desktop."});
Object.assign(TR.zh,{"This is the company you are using. Eazy Invoice opens your other company first.": "这是你正在使用的公司。Eazy Invoice 会先打开你的另一家公司。", "This is your only company. Eazy Invoice then starts with the set-up screen.": "这是你唯一的公司。删除后 Eazy Invoice 会回到初始设置页面。", "Shortcut added to the desktop": "已在桌面添加快捷方式", "On the desktop": "已在桌面", "Reset Eazy Invoice?": "重置 Eazy Invoice？", "Eazy Invoice starts again like a new install. Every company is moved to the deleted-companies folder — nothing is erased, and the set-up screen offers to bring it back.": "Eazy Invoice 会像刚安装时一样重新开始。所有公司都会移到 deleted-companies 文件夹——资料不会被删掉，设置页面会询问你要不要导入回来。", "Type RESET to confirm": "输入 RESET 来确认", "To confirm, type RESET below.": "请在下面输入 RESET 来确认。", "Confirm": "确认", "Reset Eazy Invoice": "重置 Eazy Invoice", "Reset Eazy Invoice…": "重置 Eazy Invoice…", "Start again like a new install. Every company is moved to the deleted-companies folder (nothing is erased), and the set-up screen offers to bring it back.": "像刚安装时一样重新开始。所有公司都会移到 deleted-companies 文件夹（资料不会被删掉），设置页面会询问你要不要导入回来。", "Type RESET to confirm.": "请输入 RESET 来确认。", "Desktop shortcut": "桌面快捷方式", "Add a desktop shortcut": "添加桌面快捷方式", "Earlier data found on this computer": "在这台电脑上找到以前的资料", "Bring a company back with all its invoices and customers, or start fresh below.": "可以把公司连同发票和客户一起导入回来，或在下面重新开始。", "Bring back": "导入", "Shortcut on the desktop": "已在桌面添加快捷方式", "Add a shortcut to the desktop": "在桌面添加快捷方式", "Data can only be brought back into a new, empty company.": "资料只能导入到新的空白公司。", "That data was not found.": "找不到这份资料。", "Desktop shortcuts can be made by the Windows app only.": "只有 Windows 版可以建立桌面快捷方式。", "Could not make the shortcut on the desktop.": "无法在桌面建立快捷方式。"});
TRX.ms.push([/^Welcome back, (.+)$/,"Selamat kembali, $1"],[/^(\d+) invoices · (\d+) customers · kept (\S+)( · Password protected)?$/,(m,a,b,c,d)=>`${a} invois · ${b} pelanggan · disimpan ${c}${d?' · Dilindungi kata laluan':''}`]);
TRX.zh.push([/^Welcome back, (.+)$/,"欢迎回来，$1"],[/^(\d+) invoices · (\d+) customers · kept (\S+)( · Password protected)?$/,(m,a,b,c,d)=>`${a} 张发票 · ${b} 位客户 · 保存于 ${c}${d?' · 已设密码':''}`]);
Object.assign(TR.ms,{"Quotations": "Sebut harga", "Quotation": "Sebut harga", "New quotation": "Sebut harga baharu", "Quotation number": "No. sebut harga", "Valid until": "Sah sehingga", "Valid for": "Sah selama", "90 days": "90 hari", "Deposit, delivery time, what is included, etc.": "Deposit, tempoh penghantaran, apa yang termasuk, dsb.", "Quotation saved": "Sebut harga disimpan", "Quotation created": "Sebut harga dicipta", "From quotation": "Daripada sebut harga", "Waiting for reply": "Menunggu jawapan", "Declined / expired": "Ditolak / tamat tempoh", "Accepted": "Diterima", "Declined": "Ditolak", "Expired": "Tamat tempoh", "Invoiced": "Sudah diinvois", "No quotations yet": "Belum ada sebut harga", "Send your price first. When the customer agrees, turn the quotation into an invoice with one click.": "Hantar harga anda dahulu. Bila pelanggan setuju, tukar sebut harga kepada invois dengan satu klik.", "Convert to invoice": "Tukar kepada invois", "Open invoice": "Buka invois", "Mark as accepted": "Tanda sebagai diterima", "Mark as declined": "Tanda sebagai ditolak", "Delete quotation": "Padam sebut harga", "Customer said yes?": "Pelanggan setuju?", "Click Convert to invoice. The items and prices are copied into a new draft invoice.": "Klik Tukar kepada invois. Item dan harga disalin ke invois draf baharu.", "Quotation total": "Jumlah sebut harga", "Accepted — convert it to an invoice when you are ready.": "Diterima — tukar kepada invois bila anda sudah sedia.", "The customer declined this quotation.": "Pelanggan menolak sebut harga ini.", "This quotation already has an invoice": "Sebut harga ini sudah ada invois", "Invoice created as a draft — check it, then send": "Invois dicipta sebagai draf — semak, kemudian hantar", "Marked as accepted": "Ditanda sebagai diterima", "Marked as declined": "Ditanda sebagai ditolak", "Delete this quotation?": "Padam sebut harga ini?", "Quotation deleted": "Sebut harga dipadam", "Close": "Tutup", "Quotation not found.": "Sebut harga tidak dijumpai.", "Quotation number is required.": "No. sebut harga diperlukan.", "Feedback": "Maklum balas", "Report a problem or suggest an idea": "Laporkan masalah atau cadangkan idea", "Send feedback": "Hantar maklum balas", "Found a problem, or have an idea to make Eazy Invoice better? Tell us. Every message is read.": "Jumpa masalah, atau ada idea untuk jadikan Eazy Invoice lebih baik? Beritahu kami. Setiap mesej dibaca.", "Your message": "Mesej anda", "What happened, or what would you like Eazy Invoice to do?": "Apa yang berlaku, atau apa yang anda mahu Eazy Invoice buat?", "Send with WhatsApp": "Hantar melalui WhatsApp", "Send with E-mail": "Hantar melalui e-mel", "Send with GitHub": "Hantar melalui GitHub", "Chat with us directly.": "Bersembang terus dengan kami.", "Post it on our public page. Needs a free GitHub account.": "Siarkan di halaman awam kami. Perlu akaun GitHub percuma.", "Only your message and the app version are sent — never your invoices or customers.": "Hanya mesej anda dan versi aplikasi dihantar — bukan invois atau pelanggan anda.", "Please write your message first.": "Sila tulis mesej anda dahulu.", "Opening… thank you for your feedback!": "Sedang dibuka… terima kasih atas maklum balas anda!"});
Object.assign(TR.zh,{"Quotations": "报价单", "Quotation": "报价单", "New quotation": "新建报价单", "Quotation number": "报价单号", "Valid until": "有效期至", "Valid for": "有效期", "90 days": "90 天", "Deposit, delivery time, what is included, etc.": "订金、交货时间、包含哪些内容等", "Quotation saved": "报价单已保存", "Quotation created": "报价单已创建", "From quotation": "来自报价单", "Waiting for reply": "等待回复", "Declined / expired": "已拒绝 / 已过期", "Accepted": "已接受", "Declined": "已拒绝", "Expired": "已过期", "Invoiced": "已开发票", "No quotations yet": "还没有报价单", "Send your price first. When the customer agrees, turn the quotation into an invoice with one click.": "先把价格报给客户。客户同意后，一键把报价单转成发票。", "Convert to invoice": "转成发票", "Open invoice": "打开发票", "Mark as accepted": "标记为已接受", "Mark as declined": "标记为已拒绝", "Delete quotation": "删除报价单", "Customer said yes?": "客户同意了？", "Click Convert to invoice. The items and prices are copied into a new draft invoice.": "点「转成发票」，项目和价格会复制到一张新的草稿发票。", "Quotation total": "报价总额", "Accepted — convert it to an invoice when you are ready.": "已接受——准备好了就转成发票。", "The customer declined this quotation.": "客户拒绝了这张报价单。", "This quotation already has an invoice": "这张报价单已经开过发票", "Invoice created as a draft — check it, then send": "已生成草稿发票——检查一下再发送", "Marked as accepted": "已标记为已接受", "Marked as declined": "已标记为已拒绝", "Delete this quotation?": "删除这张报价单？", "Quotation deleted": "报价单已删除", "Close": "关闭", "Quotation not found.": "找不到这张报价单。", "Quotation number is required.": "请填写报价单号。", "Feedback": "意见反馈", "Report a problem or suggest an idea": "报告问题或提建议", "Send feedback": "意见反馈", "Found a problem, or have an idea to make Eazy Invoice better? Tell us. Every message is read.": "遇到问题，或有让 Eazy Invoice 更好用的点子？告诉我们，每条信息我们都会看。", "Your message": "你的意见", "What happened, or what would you like Eazy Invoice to do?": "发生了什么事，或你希望 Eazy Invoice 能做什么？", "Send with WhatsApp": "用 WhatsApp 发送", "Send with E-mail": "用电邮发送", "Send with GitHub": "用 GitHub 发送", "Chat with us directly.": "直接和我们聊。", "Post it on our public page. Needs a free GitHub account.": "发到我们的公开页面，需要一个免费的 GitHub 账号。", "Only your message and the app version are sent — never your invoices or customers.": "只会发送你写的内容和软件版本，不会发送发票或客户资料。", "Please write your message first.": "请先写下你的意见。", "Opening… thank you for your feedback!": "正在打开……谢谢你的反馈！"});
TRX.ms.push([/^Turned into invoice (.+)$/,"Sudah ditukar kepada invois $1"],[/^Expired on (.+)$/,"Tamat tempoh pada $1"],[/^Valid until (.+)$/,"Sah sehingga $1"],
  [/^Send quotation (.+)$/,"Hantar sebut harga $1"],[/^Quotation number (.+) is already used\.$/,"No. sebut harga $1 sudah digunakan."],
  [/^This customer has (\d+) quotation\(s\)\. Delete those quotations first\.$/,"Pelanggan ini mempunyai $1 sebut harga. Padam sebut harga tersebut dahulu."],
  [/^(.+) will be permanently deleted\. This cannot be undone\.( Its invoice stays\.)?$/,(m,a,b)=>`${a} akan dipadam secara kekal. Tindakan ini tidak boleh dibatalkan.${b?' Invoisnya kekal.':''}`]);
TRX.zh.push([/^Turned into invoice (.+)$/,"已转成发票 $1"],[/^Expired on (.+)$/,"已于 $1 过期"],[/^Valid until (.+)$/,"有效期至 $1"],
  [/^Send quotation (.+)$/,"发送报价单 $1"],[/^Quotation number (.+) is already used\.$/,"报价单号 $1 已被使用。"],
  [/^This customer has (\d+) quotation\(s\)\. Delete those quotations first\.$/,"这位客户有 $1 张报价单，请先删除这些报价单。"],
  [/^(.+) will be permanently deleted\. This cannot be undone\.( Its invoice stays\.)?$/,(m,a,b)=>`${a} 将被永久删除，无法恢复。${b?'它的发票会保留。':''}`]);
Object.assign(TR.ms,{"To do today": "Perlu dibuat hari ini", "Nothing to chase today. Nice!": "Tiada yang perlu dikejar hari ini. Bagus!", "Remind": "Ingatkan", "Follow up": "Susulan", "1 day overdue": "Lewat 1 hari", "Due today": "Perlu dibayar hari ini", "Due tomorrow": "Perlu dibayar esok", "Quotation expires today": "Sebut harga tamat hari ini", "Quotation expires tomorrow": "Sebut harga tamat esok", "Draft, not sent yet": "Draf, belum dihantar", "Send a reminder": "Hantar peringatan", "Statement": "Penyata", "Send this customer a list of their unpaid invoices": "Hantar senarai invois belum dibayar kepada pelanggan ini", "This customer has no unpaid invoices.": "Pelanggan ini tiada invois belum dibayar.", "Customer not found.": "Pelanggan tidak dijumpai."});
Object.assign(TR.zh,{"To do today": "今天要做的事", "Nothing to chase today. Nice!": "今天没有要追的账，很好！", "Remind": "提醒", "Follow up": "跟进", "1 day overdue": "逾期 1 天", "Due today": "今天到期", "Due tomorrow": "明天到期", "Quotation expires today": "报价单今天过期", "Quotation expires tomorrow": "报价单明天过期", "Draft, not sent yet": "草稿，还没发送", "Send a reminder": "发送提醒", "Statement": "对账单", "Send this customer a list of their unpaid invoices": "把这位客户所有未付的发票整理成一张对账单发给他", "This customer has no unpaid invoices.": "这位客户没有未付的发票。", "Customer not found.": "找不到这位客户。"});
TRX.ms.push([/^Due in (\d+) days$/,"Perlu dibayar dalam $1 hari"],[/^Quotation expires in (\d+) days$/,"Sebut harga tamat dalam $1 hari"],
  [/^Follow up on (.+)$/,"Susulan $1"],[/^Statement for (.+)$/,"Penyata untuk $1"]);
TRX.zh.push([/^Due in (\d+) days$/,"$1 天后到期"],[/^Quotation expires in (\d+) days$/,"报价单 $1 天后过期"],
  [/^Follow up on (.+)$/,"跟进 $1"],[/^Statement for (.+)$/,"$1 的对账单"]);
Object.assign(TR.ms,{"Opening…": "Sedang dibuka…", "Open WhatsApp": "Buka WhatsApp", "The PDF is attached. Then press Enter to send.": "PDF dilampirkan. Kemudian tekan Enter untuk hantar.", "Ctrl+V did not work?": "Ctrl+V tidak berfungsi?", "Save the PDF": "Simpan PDF", "and drag it into the chat.": "dan seret ke dalam sembang.", "In the chat, press": "Dalam sembang, tekan", "Could not copy the PDF. Save the PDF and drag it into the chat.": "PDF tidak dapat disalin. Simpan PDF dan seret ke dalam sembang.", "PDF copied — press Ctrl+V in the WhatsApp chat": "PDF disalin — tekan Ctrl+V dalam sembang WhatsApp", "Could not copy the PDF. Save the PDF and attach it in the chat instead.": "PDF tidak dapat disalin. Simpan PDF dan lampirkan dalam sembang.", "Copying the PDF works in the Windows app only.": "Menyalin PDF hanya berfungsi dalam aplikasi Windows."});
Object.assign(TR.zh,{"Opening…": "正在打开…", "Open WhatsApp": "打开 WhatsApp", "The PDF is attached. Then press Enter to send.": "PDF 就附上了，再按 Enter 发送。", "Ctrl+V did not work?": "Ctrl+V 没反应？", "Save the PDF": "保存 PDF", "and drag it into the chat.": "，再拖进聊天窗口。", "In the chat, press": "在聊天窗口按", "Could not copy the PDF. Save the PDF and drag it into the chat.": "无法复制 PDF。请保存 PDF，再拖进聊天窗口。", "PDF copied — press Ctrl+V in the WhatsApp chat": "PDF 已复制——在 WhatsApp 聊天窗口按 Ctrl+V", "Could not copy the PDF. Save the PDF and attach it in the chat instead.": "无法复制 PDF。请保存 PDF，再在聊天里附上。", "Copying the PDF works in the Windows app only.": "只有 Windows 版可以复制 PDF。"});
TRX.ms.push([/^The message is filled in and (.+) is copied for you\.$/,"Mesej sudah diisi dan $1 sudah disalin untuk anda."]);
TRX.zh.push([/^The message is filled in and (.+) is copied for you\.$/,"信息已填好，$1 也已经帮你复制好。"]);
Object.assign(TR.ms,{"Send it by e-mail": "Hantar melalui e-mel", "Printed on every new invoice and added to e-mail messages.": "Dicetak pada setiap invois baharu dan ditambah dalam mesej e-mel.", "Send it by e-mail — it's marked as sent automatically.": "Hantar melalui e-mel — ia ditanda sebagai dihantar secara automatik.", "e.g. 012-345 6789": "cth. 012-345 6789", "Invoices, receipts, delivery orders and e-mail messages.": "Invois, resit, nota penghantaran dan mesej e-mel.", "By e-mail or as a PDF.": "Melalui e-mel atau sebagai PDF.", "RM, SST, LHDN e-Invoice details and DuitNow built in. No account, no cloud — your data stays on this computer.": "RM, SST, butiran e-Invois LHDN dan DuitNow tersedia. Tiada akaun, tiada awan — data anda kekal di komputer ini."});
Object.assign(TR.zh,{"Send it by e-mail": "用电邮发送", "Printed on every new invoice and added to e-mail messages.": "会印在每张新发票上，也会加进电邮信息里。", "Send it by e-mail — it's marked as sent automatically.": "用电邮发送——发送后会自动标记为已发送。", "e.g. 012-345 6789": "例如 012-345 6789", "Invoices, receipts, delivery orders and e-mail messages.": "发票、收据、送货单和电邮信息。", "By e-mail or as a PDF.": "用电邮发送，或存成 PDF。", "RM, SST, LHDN e-Invoice details and DuitNow built in. No account, no cloud — your data stays on this computer.": "内置 RM、SST、LHDN 电子发票资料和 DuitNow。不用注册账号，不用云端——资料只存在这台电脑里。"});
Object.assign(TR.ms,{"Payments": "Bayaran", "Import from Crater…": "Import dari Crater…", "Import from Crater": "Import dari Crater", "Using Crater now? Bring all your invoices over": "Guna Crater sekarang? Bawa semua invois anda ke sini", "Check": "Semak", "Customers, items, invoices, payments and estimates are copied here. Crater is only read, nothing in it changes.": "Pelanggan, item, invois, bayaran dan sebut harga disalin ke sini. Crater hanya dibaca, tiada apa-apa di dalamnya berubah.", "Open Crater's folder in your hosting file manager.": "Buka folder Crater dalam pengurus fail hosting anda.", "Open the file named": "Buka fail bernama", "and copy everything in it.": "dan salin semua isinya.", "Paste it here:": "Tampal di sini:", "Only the lines that start with DB_ are used, once, to read Crater. They are not saved.": "Hanya baris yang bermula dengan DB_ digunakan, sekali sahaja, untuk membaca Crater. Ia tidak disimpan.", "Found in Crater": "Dijumpai dalam Crater", "Import all": "Import semua", "Importing…": "Sedang mengimport…", "It goes into the company that is open now, which is still empty.": "Ia masuk ke syarikat yang sedang dibuka, yang masih kosong.", "It is added as a new company. What you have here now does not change.": "Ia ditambah sebagai syarikat baharu. Data sedia ada di sini tidak berubah.", "Total invoiced": "Jumlah diinvois", "Still to be paid": "Belum dibayar", "These numbers were used twice in Crater, so an ending was added:": "Nombor ini digunakan dua kali dalam Crater, jadi hujungnya ditambah:", "Compare these with Crater, the amounts do not add up there:": "Bandingkan ini dengan Crater, jumlahnya tidak sepadan di sana:", "Payments without an invoice are written in the notes of the customer.": "Bayaran tanpa invois ditulis dalam nota pelanggan.", "Expenses are not copied. Eazy Invoice does not have them.": "Perbelanjaan tidak disalin. Eazy Invoice tiada fungsi itu.", "Recurring invoice schedules are not copied, the invoices they made are. Set up the schedules again under Recurring.": "Jadual invois berulang tidak disalin, tetapi invois yang telah dibuat disalin. Tetapkan semula jadual di bawah Berulang.", "Add your logo and payment details in Settings.": "Tambah logo dan butiran bayaran anda di Tetapan.", "Import finished": "Import selesai", "Import finished, please compare": "Import selesai, sila bandingkan", "Open Eazy Invoice": "Buka Eazy Invoice", "All totals are the same as in Crater.": "Semua jumlah sama seperti dalam Crater.", "Some totals differ from Crater.": "Sebahagian jumlah berbeza daripada Crater.", "DB_DATABASE and DB_USERNAME were not found. Copy the whole .env file of Crater.": "DB_DATABASE dan DB_USERNAME tidak dijumpai. Salin keseluruhan fail .env Crater.", "Only Crater with a MySQL or MariaDB database can be imported.": "Hanya Crater dengan pangkalan data MySQL atau MariaDB boleh diimport.", "This needs the PHP extension \"pdo_mysql\". Turn it on in your hosting control panel.": "Ini memerlukan sambungan PHP \"pdo_mysql\". Hidupkannya di panel kawalan hosting anda.", "This Crater is too old. Update it to version 6 first, then try again.": "Crater ini terlalu lama. Kemas kini ke versi 6 dahulu, kemudian cuba lagi.", "This is not a Crater database.": "Ini bukan pangkalan data Crater.", "There is nothing to bring over: this Crater has no customers and no invoices.": "Tiada apa-apa untuk dibawa: Crater ini tiada pelanggan dan tiada invois."});
Object.assign(TR.zh,{"Payments": "收款", "Import from Crater…": "从 Crater 导入…", "Import from Crater": "从 Crater 导入", "Using Crater now? Bring all your invoices over": "现在用 Crater？把旧发票全部搬过来", "Check": "检查", "Customers, items, invoices, payments and estimates are copied here. Crater is only read, nothing in it changes.": "客户、产品、发票、收款和报价单都会复制过来。只读取 Crater，不会改动里面任何东西。", "Open Crater's folder in your hosting file manager.": "在主机的文件管理器打开 Crater 的文件夹。", "Open the file named": "打开这个文件：", "and copy everything in it.": "，复制里面的全部内容。", "Paste it here:": "贴在这里：", "Only the lines that start with DB_ are used, once, to read Crater. They are not saved.": "只会用到 DB_ 开头的几行，用来读取 Crater，用完不保存。", "Found in Crater": "在 Crater 找到的资料", "Import all": "全部导入", "Importing…": "正在导入…", "It goes into the company that is open now, which is still empty.": "会放进现在打开的公司（里面还没有资料）。", "It is added as a new company. What you have here now does not change.": "会加成一家新公司，你现在这里的资料不会变。", "Total invoiced": "发票总额", "Still to be paid": "还没收的", "These numbers were used twice in Crater, so an ending was added:": "这些号码在 Crater 里重复了，所以后面加了编号：", "Compare these with Crater, the amounts do not add up there:": "这几张请和 Crater 对一下，那边的金额本身加起来不对：", "Payments without an invoice are written in the notes of the customer.": "没有对应发票的收款，已写进该客户的备注。", "Expenses are not copied. Eazy Invoice does not have them.": "支出记录没有搬过来，Eazy Invoice 没有这个功能。", "Recurring invoice schedules are not copied, the invoices they made are. Set up the schedules again under Recurring.": "定期发票的设定没有搬过来，但已经开出的发票都在。请到「定期发票」重新设置。", "Add your logo and payment details in Settings.": "请到设置里加上 Logo 和收款资料。", "Import finished": "导入完成", "Import finished, please compare": "导入完成，请核对", "Open Eazy Invoice": "打开 Eazy Invoice", "All totals are the same as in Crater.": "所有总额都和 Crater 一样。", "Some totals differ from Crater.": "有些总额和 Crater 不一样。", "DB_DATABASE and DB_USERNAME were not found. Copy the whole .env file of Crater.": "找不到 DB_DATABASE 和 DB_USERNAME，请复制 Crater 的整个 .env 文件。", "Only Crater with a MySQL or MariaDB database can be imported.": "只支持使用 MySQL 或 MariaDB 数据库的 Crater。", "This needs the PHP extension \"pdo_mysql\". Turn it on in your hosting control panel.": "需要 PHP 扩展 “pdo_mysql”，请在主机控制面板打开它。", "This Crater is too old. Update it to version 6 first, then try again.": "这个 Crater 版本太旧，请先更新到第 6 版再试。", "This is not a Crater database.": "这不是 Crater 的数据库。", "There is nothing to bring over: this Crater has no customers and no invoices.": "没有东西可以搬：这个 Crater 里没有客户，也没有发票。"});
TRX.ms.push([/^Cannot open Crater's database\. (.+)$/,"Tidak dapat membuka pangkalan data Crater. $1"]);
TRX.zh.push([/^Cannot open Crater's database\. (.+)$/,"打不开 Crater 的数据库。$1"]);
Object.assign(TR.ms,{"Username": "Nama pengguna", "Change username": "Tukar nama pengguna", "Save username": "Simpan nama pengguna", "Username saved": "Nama pengguna disimpan", "Your username is": "Nama pengguna anda ialah", "Log in to continue.": "Log masuk untuk meneruskan.", "New: you now log in with a username too. It is": "Baharu: anda kini log masuk dengan nama pengguna juga. Ia ialah", "until you change it in Settings. Your password is the same.": "sehingga anda menukarnya di Tetapan. Kata laluan anda sama.", "Forgot your username or password?": "Lupa nama pengguna atau kata laluan?", "Wrong username or password. Please try again.": "Nama pengguna atau kata laluan salah. Cuba lagi.", "The username can only have letters, numbers and . _ @ + - (no spaces).": "Nama pengguna hanya boleh ada huruf, nombor dan . _ @ + - (tanpa ruang).", "Your login for this website. Use a password that is hard to guess, because this page is on the internet.": "Log masuk anda untuk laman ini. Guna kata laluan yang sukar diteka kerana halaman ini berada di internet."});
Object.assign(TR.zh,{"Username": "用户名", "Change username": "更改用户名", "Save username": "保存用户名", "Username saved": "用户名已保存", "Your username is": "你的用户名是", "Log in to continue.": "请登录。", "New: you now log in with a username too. It is": "新：现在登录也要填用户名，默认是", "until you change it in Settings. Your password is the same.": "，之后可以在设置里更改。密码不变。", "Forgot your username or password?": "忘记用户名或密码？", "Wrong username or password. Please try again.": "用户名或密码不对，请再试一次。", "The username can only have letters, numbers and . _ @ + - (no spaces).": "用户名只能用字母、文字、数字和 . _ @ + -，不能有空格。", "Your login for this website. Use a password that is hard to guess, because this page is on the internet.": "这个网站的登录资料。页面在网上，请用别人不容易猜到的密码。"});
Object.assign(TR.ms,{"Cannot reach the server. Check your internet connection and try again.": "Tidak dapat menghubungi pelayan. Semak sambungan internet anda dan cuba lagi.", "Log out": "Log keluar", "Log in": "Log masuk", "You log in with this password. Use one that is hard to guess, because this page is on the internet.": "Anda log masuk dengan kata laluan ini. Guna yang sukar diteka kerana halaman ini berada di internet.", "At least 8 characters": "Sekurang-kurangnya 8 aksara", "Use at least 8 characters.": "Gunakan sekurang-kurangnya 8 aksara.", "Everything is stored on your own web hosting. Download a backup now and then and keep it on your computer.": "Semuanya disimpan dalam hosting web anda sendiri. Muat turun sandaran sekali-sekala dan simpan dalam komputer anda.", "The update downloads and installs by itself — about a minute. Your data is backed up first and stays exactly as it is.": "Kemas kini dimuat turun dan dipasang sendiri — kira-kira seminit. Data anda disandarkan dahulu dan kekal seperti sedia ada.", "Earlier data found": "Data lama dijumpai", "Everything stays on your own hosting.": "Semuanya kekal dalam hosting anda sendiri.", "RM, SST, LHDN e-Invoice details and DuitNow built in. Your data stays on your own hosting.": "RM, SST, butiran e-Invois LHDN dan DuitNow sedia ada. Data anda kekal dalam hosting anda sendiri.", "Set a new password": "Tetapkan kata laluan baharu", "You can log in with it right away.": "Anda boleh terus log masuk dengannya.", "Enter your password to continue.": "Masukkan kata laluan anda untuk teruskan.", "Forgot your password?": "Lupa kata laluan?", "Open the file manager of your web hosting. In the": "Buka pengurus fail hosting web anda. Dalam folder", "folder of Eazy Invoice, create an empty file named": "Eazy Invoice, cipta fail kosong bernama", ", then reload this page. It shows your username and lets you set a new password. Your invoices are not touched.": ", kemudian muat semula halaman ini. Ia memaparkan nama pengguna anda dan anda boleh menetapkan kata laluan baharu. Invois anda tidak disentuh.", "Too many wrong passwords. Please wait 15 minutes and try again.": "Terlalu banyak kata laluan salah. Sila tunggu 15 minit dan cuba lagi."});
TRX.ms.push([/^Stored in (.+)\. A backup is also saved on the server every day you use it \(last 14 days\)\. Backup files work in the Windows app too\.$/,"Disimpan dalam $1. Sandaran juga disimpan di pelayan setiap hari anda menggunakannya (14 hari terakhir). Fail sandaran juga boleh digunakan dalam aplikasi Windows."]);
Object.assign(TR.zh,{"Cannot reach the server. Check your internet connection and try again.": "连不上服务器，请检查网络后再试。", "Log out": "登出", "Log in": "登录", "You log in with this password. Use one that is hard to guess, because this page is on the internet.": "用这个密码登录。这个页面在网上，请用不容易猜到的密码。", "At least 8 characters": "至少 8 个字符", "Use at least 8 characters.": "密码至少要 8 个字符。", "Everything is stored on your own web hosting. Download a backup now and then and keep it on your computer.": "所有资料都存在你自己的网站主机里。记得偶尔下载备份，存在电脑里。", "The update downloads and installs by itself — about a minute. Your data is backed up first and stays exactly as it is.": "更新会自动下载并安装，大约一分钟。会先备份你的资料，资料不会有任何改变。", "Earlier data found": "找到之前的资料", "Everything stays on your own hosting.": "所有资料都留在你自己的主机。", "RM, SST, LHDN e-Invoice details and DuitNow built in. Your data stays on your own hosting.": "内置 RM、SST、LHDN 电子发票资料和 DuitNow。资料只存在你自己的主机里。", "Set a new password": "设置新密码", "You can log in with it right away.": "设好后马上就能登录。", "Enter your password to continue.": "请输入密码继续。", "Forgot your password?": "忘记密码？", "Open the file manager of your web hosting. In the": "打开网站主机的文件管理器，在 Eazy Invoice 的", "folder of Eazy Invoice, create an empty file named": "文件夹里新建一个空文件，名字叫", ", then reload this page. It shows your username and lets you set a new password. Your invoices are not touched.": "，然后刷新这个页面，就会显示你的用户名，也能设置新密码。你的发票不受影响。", "Too many wrong passwords. Please wait 15 minutes and try again.": "密码输错太多次，请等 15 分钟再试。"});
TRX.zh.push([/^Stored in (.+)\. A backup is also saved on the server every day you use it \(last 14 days\)\. Backup files work in the Windows app too\.$/,"资料存放在 $1。使用当天会自动在服务器上多存一份备份（保留最近 14 天）。备份文件在 Windows 版也能用。"]);
Object.assign(TR.ms,{"Backups need the PHP extension \"pdo_sqlite\". Turn it on in your hosting control panel.": "Sandaran memerlukan sambungan PHP \"pdo_sqlite\". Hidupkannya dalam panel hosting anda.", "Could not keep a copy of this company, so nothing was deleted.": "Salinan syarikat ini tidak dapat disimpan, jadi tiada apa yang dipadam.", "Could not replace the app files. Update cancelled; nothing was changed.": "Fail aplikasi tidak dapat diganti. Kemas kini dibatalkan; tiada apa yang berubah.", "Could not unpack the update. The hosting space may be full. Nothing was changed.": "Kemas kini tidak dapat dibuka. Ruang hosting mungkin penuh. Tiada apa yang berubah.", "Could not write the backup. The hosting space may be full.": "Sandaran tidak dapat disimpan. Ruang hosting mungkin penuh.", "Could not write the data file. The hosting space may be full.": "Fail data tidak dapat disimpan. Ruang hosting mungkin penuh.", "That number is too long.": "Nombor itu terlalu panjang.", "The \"data\" folder is not writable. Check its permissions in your hosting file manager.": "Folder \"data\" tidak boleh ditulis. Semak kebenarannya dalam pengurus fail hosting anda.", "The database is busy. Please try again.": "Pangkalan data sedang sibuk. Sila cuba lagi.", "The upload did not arrive completely. Your hosting may limit the file size (upload limit / post_max_size).": "Muat naik tidak lengkap. Hosting anda mungkin mengehadkan saiz fail (had muat naik / post_max_size).", "This hosting does not let Eazy Invoice replace its own files. Download the new version from GitHub and upload it over the old one. Your data stays.": "Hosting ini tidak membenarkan Eazy Invoice mengganti failnya sendiri. Muat turun versi baharu dari GitHub dan muat naik menggantikan yang lama. Data anda kekal.", "Cannot connect to the database. Please try again in a moment.": "Tidak dapat menyambung ke pangkalan data. Sila cuba lagi sebentar.", "Something went wrong on the server. The details are in the error log of your hosting.": "Ada masalah pada pelayan. Butirannya ada dalam log ralat hosting anda.", "Request too large.": "Permintaan terlalu besar.", "Already set up.": "Sudah disediakan."});
Object.assign(TR.zh,{"Backups need the PHP extension \"pdo_sqlite\". Turn it on in your hosting control panel.": "备份需要 PHP 扩展“pdo_sqlite”，请在主机后台打开它。", "Could not keep a copy of this company, so nothing was deleted.": "没办法先保留这家公司的副本，所以没有删除任何资料。", "Could not replace the app files. Update cancelled; nothing was changed.": "无法替换程序文件。更新已取消，没有任何改变。", "Could not unpack the update. The hosting space may be full. Nothing was changed.": "无法解压更新，主机空间可能满了。没有任何改变。", "Could not write the backup. The hosting space may be full.": "无法写入备份，主机空间可能满了。", "Could not write the data file. The hosting space may be full.": "无法写入资料文件，主机空间可能满了。", "That number is too long.": "这个号码太长了。", "The \"data\" folder is not writable. Check its permissions in your hosting file manager.": "“data”文件夹不能写入，请在主机的文件管理器检查权限。", "The database is busy. Please try again.": "数据库正忙，请再试一次。", "The upload did not arrive completely. Your hosting may limit the file size (upload limit / post_max_size).": "文件没有完整上传，主机可能限制了文件大小（上传限制 / post_max_size）。", "This hosting does not let Eazy Invoice replace its own files. Download the new version from GitHub and upload it over the old one. Your data stays.": "这个主机不让 Eazy Invoice 替换自己的文件。请从 GitHub 下载新版本，上传覆盖旧的，资料不会受影响。", "Cannot connect to the database. Please try again in a moment.": "连不上数据库，请稍后再试。", "Something went wrong on the server. The details are in the error log of your hosting.": "服务器出了点问题，详细原因在主机的错误日志里。", "Request too large.": "内容太大了。", "Already set up.": "已经设置过了。"});
Object.assign(TR.ms,{"Recurring": "Berulang", "Recurring invoices": "Invois berulang", "Recurring invoice": "Invois berulang", "New recurring invoice": "Invois berulang baharu", "Edit recurring invoice": "Edit invois berulang", "Every week": "Setiap minggu", "Every 2 weeks": "Setiap 2 minggu", "Every month": "Setiap bulan", "Every 2 months": "Setiap 2 bulan", "Every 3 months": "Setiap 3 bulan", "Every 6 months": "Setiap 6 bulan", "Every year": "Setiap tahun", "Before the due date": "Sebelum tarikh akhir", "On the due date": "Pada tarikh akhir", "Overdue reminder": "Peringatan lewat bayar", "Automatic tasks are paused here": "Tugas automatik dijeda di sini", "This data came from another computer or website. Turn it on here only if the other one no longer runs, otherwise customers get everything twice.": "Data ini datang dari komputer atau laman web lain. Hidupkan di sini hanya jika yang satu lagi tidak digunakan, jika tidak pelanggan akan menerima semuanya dua kali.", "Run here": "Jalankan di sini", "Automatic tasks now run here": "Tugas automatik kini berjalan di sini", "Nothing repeats yet": "Belum ada yang berulang", "For rent, monthly fees and maintenance: set it up once, and the invoice is made on its date. It can be sent by e-mail too.": "Untuk sewa, yuran bulanan dan penyelenggaraan: tetapkan sekali, dan invois dibuat pada tarikhnya. Ia juga boleh dihantar melalui e-mel.", "Repeats": "Ulangan", "Next invoice": "Invois seterusnya", "Ended": "Tamat", "Sent automatically": "Dihantar automatik", "Saved as draft": "Disimpan sebagai draf", "Paused": "Dijeda", "Pause": "Jeda", "Resume": "Sambung", "Resumed": "Disambung semula", "Delete this recurring invoice?": "Padam invois berulang ini?", "No new invoices are made. The ones already made stay.": "Tiada invois baharu akan dibuat. Yang sudah dibuat kekal.", "Recurring invoice deleted": "Invois berulang dipadam", "Recurring invoice saved": "Invois berulang disimpan", "Recurring invoice not found.": "Invois berulang tidak dijumpai.", "Choose how often the invoice repeats.": "Pilih kekerapan invois berulang.", "Choose the date of the next invoice.": "Pilih tarikh invois seterusnya.", "The next invoice date cannot be in the past.": "Tarikh invois seterusnya tidak boleh pada masa lalu.", "The last date must be after the next invoice date.": "Tarikh akhir mesti selepas tarikh invois seterusnya.", "This customer has a recurring invoice. Delete that first.": "Pelanggan ini mempunyai invois berulang. Padam yang itu dahulu.", "Next invoice date": "Tarikh invois seterusnya", "Stop after (optional)": "Berhenti selepas (pilihan)", "Send by e-mail automatically": "Hantar melalui e-mel secara automatik", "Off: the new invoice waits as a draft, so you can check it first.": "Mati: invois baharu disimpan sebagai draf supaya anda boleh semak dahulu.", "Write {month} or {year}, and each invoice gets its own": "Tulis {month} atau {year}, dan setiap invois akan mengisi sendiri", "Connect your e-mail in Settings first, or turn off automatic sending.": "Sambungkan e-mel anda di Tetapan dahulu, atau matikan penghantaran automatik.", "Automatic reminders": "Peringatan automatik", "Customers who have not paid get a friendly e-mail with the invoice attached. You do not have to do anything.": "Pelanggan yang belum membayar menerima e-mel mesra dengan invois dilampirkan. Anda tidak perlu buat apa-apa.", "Send reminders automatically": "Hantar peringatan secara automatik", "Counts from the day you turn it on. Nothing is sent about older due dates, and reminders stop when you record the payment.": "Dikira dari hari anda menghidupkannya. Tiada apa dihantar untuk tarikh peringatan yang sudah lepas, dan peringatan berhenti apabila anda merekod bayaran.", "No reminder": "Tiada peringatan", "When it is overdue": "Apabila lewat bayar", "Overdue reminders per invoice": "Peringatan lewat bayar setiap invois", "Send from": "Hantar mulai", "Online page for each invoice": "Halaman dalam talian untuk setiap invois", "Messages to customers get a link. They can view the invoice on their phone, download the PDF and copy your payment details. Only people with the link can open it.": "Mesej kepada pelanggan disertakan pautan. Mereka boleh melihat invois di telefon, memuat turun PDF dan menyalin butiran bayaran anda. Hanya orang yang ada pautan boleh membukanya.", "Next 14 days": "14 hari akan datang", "No reminders planned.": "Tiada peringatan dirancang.", "Last automatic e-mails": "E-mel automatik terkini", "Failed": "Gagal", "Waiting": "Menunggu", "Not sent": "Tidak dihantar", "Runs on time": "Berjalan tepat pada masanya", "Run on time, also when nobody opens the site": "Berjalan tepat pada masanya, walaupun tiada sesiapa membuka laman", "Without this, reminders and recurring invoices wait until you open Eazy Invoice.": "Tanpa ini, peringatan dan invois berulang menunggu sehingga anda membuka Eazy Invoice.", "One command for the terminal of your server": "Satu arahan untuk terminal pelayan anda", "Or add a cron job in your hosting panel that opens this address every 15 minutes. Keep it private.": "Atau tambah cron job dalam panel hosting anda yang membuka alamat ini setiap 15 minit. Jangan kongsikan alamat ini.", "Reminders and recurring invoices run while Eazy Invoice is open on this computer.": "Peringatan dan invois berulang berjalan semasa Eazy Invoice dibuka di komputer ini.", "Copied": "Disalin", "Copy": "Salin", "Could not copy. Select the text and copy it yourself.": "Tidak dapat menyalin. Pilih teks dan salin sendiri.", "Connect your e-mail first, then turn on reminders.": "Sambungkan e-mel anda dahulu, kemudian hidupkan peringatan.", "Repeat this invoice…": "Ulang invois ini…", "Copy link for the customer": "Salin pautan untuk pelanggan", "Replace the link…": "Ganti pautan…", "Made by": "Dibuat oleh", "Follow-up": "Susulan", "Opened by the customer": "Dibuka oleh pelanggan", "This customer has no e-mail address, so no reminders are sent.": "Pelanggan ini tiada alamat e-mel, jadi tiada peringatan dihantar.", "Link copied": "Pautan disalin", "Replace the link?": "Ganti pautan?", "The old link stops working at once. Use this when it went to the wrong person.": "Pautan lama terus tidak berfungsi. Gunakan jika ia terhantar kepada orang yang salah.", "Replace": "Ganti", "The old link no longer works": "Pautan lama tidak lagi berfungsi", "Reminders on for this invoice": "Peringatan dihidupkan untuk invois ini", "Reminders off for this invoice": "Peringatan dimatikan untuk invois ini", "Send a link": "Hantar pautan", "Paste it in any chat. The customer sees the invoice on the phone and can download the PDF.": "Tampal dalam mana-mana sembang. Pelanggan melihat invois di telefon dan boleh memuat turun PDF.", "Share": "Kongsi", "or send an e-mail": "atau hantar e-mel", "Could not share. Copy the link instead.": "Tidak dapat berkongsi. Salin pautan sebagai ganti.", "1 automatic e-mail was not sent": "1 e-mel automatik tidak dihantar", "Check e-mail settings": "Semak tetapan e-mel", "Sending was interrupted. Ask the customer whether it arrived.": "Penghantaran terganggu. Tanya pelanggan sama ada ia sampai."});
Object.assign(TR.zh,{"Recurring": "定期发票", "Recurring invoices": "定期发票", "Recurring invoice": "定期发票", "New recurring invoice": "新建定期发票", "Edit recurring invoice": "编辑定期发票", "Every week": "每周", "Every 2 weeks": "每两周", "Every month": "每月", "Every 2 months": "每两个月", "Every 3 months": "每三个月", "Every 6 months": "每半年", "Every year": "每年", "Before the due date": "到期前", "On the due date": "到期当天", "Overdue reminder": "逾期提醒", "Automatic tasks are paused here": "这里的自动任务已暂停", "This data came from another computer or website. Turn it on here only if the other one no longer runs, otherwise customers get everything twice.": "这份资料来自另一台电脑或网站。确定那边不再使用了才在这里开启，不然客户会收到两份。", "Run here": "改在这里运行", "Automatic tasks now run here": "自动任务已改在这里运行", "Nothing repeats yet": "还没有定期发票", "For rent, monthly fees and maintenance: set it up once, and the invoice is made on its date. It can be sent by e-mail too.": "适合租金、月费和保养费：设置一次，到日子就自动开票，也可以自动用电邮发给客户。", "Repeats": "重复", "Next invoice": "下一张发票", "Ended": "已结束", "Sent automatically": "自动发送", "Saved as draft": "存为草稿", "Paused": "已暂停", "Pause": "暂停", "Resume": "继续", "Resumed": "已继续", "Delete this recurring invoice?": "删除这个定期发票？", "No new invoices are made. The ones already made stay.": "之后不会再自动开票，已经开出的发票会保留。", "Recurring invoice deleted": "定期发票已删除", "Recurring invoice saved": "定期发票已保存", "Recurring invoice not found.": "找不到这个定期发票。", "Choose how often the invoice repeats.": "请选择多久开一次发票。", "Choose the date of the next invoice.": "请选择下一张发票的日期。", "The next invoice date cannot be in the past.": "下一张发票的日期不能早于今天。", "The last date must be after the next invoice date.": "停止日期必须晚于下一张发票的日期。", "This customer has a recurring invoice. Delete that first.": "这位客户有定期发票，请先删除定期发票。", "Next invoice date": "下一张发票日期", "Stop after (optional)": "到哪天停止（选填）", "Send by e-mail automatically": "自动用电邮发送", "Off: the new invoice waits as a draft, so you can check it first.": "关闭时，新发票先存为草稿，让您检查后再发。", "Write {month} or {year}, and each invoice gets its own": "写 {month} 或 {year}，每张发票会自动填上当月或当年", "Connect your e-mail in Settings first, or turn off automatic sending.": "请先到设置里连接邮箱，或关闭自动发送。", "Automatic reminders": "自动催款", "Customers who have not paid get a friendly e-mail with the invoice attached. You do not have to do anything.": "客户还没付款，系统会自动发一封礼貌的提醒电邮，并附上发票，您什么都不用做。", "Send reminders automatically": "自动发送提醒", "Counts from the day you turn it on. Nothing is sent about older due dates, and reminders stop when you record the payment.": "从开启当天算起，已经过去的提醒日期不会补发；登记收款后就自动停止提醒。", "No reminder": "不提醒", "When it is overdue": "逾期后", "Overdue reminders per invoice": "每张发票的逾期提醒次数", "Send from": "几点开始发送", "Online page for each invoice": "每张发票都有在线页面", "Messages to customers get a link. They can view the invoice on their phone, download the PDF and copy your payment details. Only people with the link can open it.": "发给客户的信息会附上链接，客户用手机就能看发票、下载 PDF、复制您的收款资料。只有拿到链接的人才能打开。", "Next 14 days": "未来 14 天", "No reminders planned.": "暂时没有要发的提醒。", "Last automatic e-mails": "最近自动发出的电邮", "Failed": "失败", "Waiting": "等待发送", "Not sent": "未发出", "Runs on time": "会准时运行", "Run on time, also when nobody opens the site": "没人打开网站时也能准时运行", "Without this, reminders and recurring invoices wait until you open Eazy Invoice.": "不设置的话，催款和定期发票要等您打开 Eazy Invoice 才会运行。", "One command for the terminal of your server": "在服务器终端运行这一条命令", "Or add a cron job in your hosting panel that opens this address every 15 minutes. Keep it private.": "或者在主机面板添加计划任务，每 15 分钟访问一次这个网址。请不要公开这个网址。", "Reminders and recurring invoices run while Eazy Invoice is open on this computer.": "Eazy Invoice 在这台电脑上打开时，催款和定期发票才会运行。", "Copied": "已复制", "Copy": "复制", "Could not copy. Select the text and copy it yourself.": "无法自动复制，请选中文字后手动复制。", "Connect your e-mail first, then turn on reminders.": "请先连接邮箱，再开启自动催款。", "Repeat this invoice…": "设为定期发票…", "Copy link for the customer": "复制客户链接", "Replace the link…": "更换链接…", "Made by": "来自", "Follow-up": "跟进", "Opened by the customer": "客户已查看", "This customer has no e-mail address, so no reminders are sent.": "这位客户没有邮箱，所以不会发提醒。", "Link copied": "链接已复制", "Replace the link?": "更换链接？", "The old link stops working at once. Use this when it went to the wrong person.": "旧链接会马上失效。发错人时可以这样做。", "Replace": "更换", "The old link no longer works": "旧链接已失效", "Reminders on for this invoice": "这张发票会自动提醒", "Reminders off for this invoice": "这张发票不再自动提醒", "Send a link": "发送链接", "Paste it in any chat. The customer sees the invoice on the phone and can download the PDF.": "粘贴到任何聊天软件，客户用手机就能看发票，也可以下载 PDF。", "Share": "分享", "or send an e-mail": "或发送电邮", "Could not share. Copy the link instead.": "无法分享，请改用复制链接。", "1 automatic e-mail was not sent": "有 1 封自动电邮没有发出", "Check e-mail settings": "检查邮箱设置", "Sending was interrupted. Ask the customer whether it arrived.": "发送过程中断了，请问一下客户有没有收到。"});
TRX.ms.push([/^(.+) is attached automatically\.$/,"$1 dilampirkan secara automatik."],[/^(\d+) days? before$/,"$1 hari sebelumnya"],[/^Every (\d+) days$/,"Setiap $1 hari"],[/^At most (\d+)$/,"Paling banyak $1"],[/^and (\d+) more$/,"dan $1 lagi"],[/^(\d+) more without a customer e-mail address: no reminder is sent\.$/,"$1 lagi tiada alamat e-mel pelanggan: tiada peringatan dihantar."],[/^Last run: (.+)$/,"Kali terakhir berjalan: $1"],[/^(\d+) automatic e-mails were not sent$/,"$1 e-mel automatik tidak dihantar"]);
TRX.zh.push([/^(.+) is attached automatically\.$/,"会自动附上 $1。"],[/^(\d+) days? before$/,"提前 $1 天"],[/^Every (\d+) days$/,"每 $1 天"],[/^At most (\d+)$/,"最多 $1 次"],[/^and (\d+) more$/,"还有 $1 条"],[/^(\d+) more without a customer e-mail address: no reminder is sent\.$/,"另有 $1 张发票的客户没有邮箱，不会发提醒。"],[/^Last run: (.+)$/,"上次运行：$1"],[/^(\d+) automatic e-mails were not sent$/,"有 $1 封自动电邮没有发出"]);
TRX.ms.push([/^(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) (\d{4})$/,(m,a,b)=>TR.ms[a]+' '+b],
  [/^LHDN classification \(3 digits\)\. Leave empty to use (\S+)\.$/,'Klasifikasi LHDN (3 digit). Biarkan kosong untuk guna $1.']);
TRX.zh.push([/^(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) (\d{4})$/,(m,a,b)=>b+'年'+TR.zh[a]],
  [/^LHDN classification \(3 digits\)\. Leave empty to use (\S+)\.$/,'LHDN 分类代码（3 位数）。留空则使用 $1。']);
boot();
</script></body></html>"""


if __name__ == "__main__":
    main()
