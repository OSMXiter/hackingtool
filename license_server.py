#!/usr/bin/env python3
import argparse
import hashlib
import hmac
import html
import json
import os
import secrets
import sqlite3
import stat
import urllib.parse
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


PLANS = {
    "day": timedelta(days=1),
    "week": timedelta(days=7),
    "month": timedelta(days=30),
    "year": timedelta(days=365),
}


def utc_now():
    return datetime.now(timezone.utc)


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat()


def hash_value(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class LicenseDatabase:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path, check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS keys (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                key_hash TEXT UNIQUE NOT NULL,
                key_value TEXT,
                plan TEXT NOT NULL,
                duration_seconds INTEGER NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                banned INTEGER NOT NULL DEFAULT 0,
                activated_at TEXT,
                expires_at TEXT,
                max_devices INTEGER NOT NULL DEFAULT 1,
                owner TEXT,
                note TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS activations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                key_hash TEXT NOT NULL,
                install_id TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                first_seen TEXT NOT NULL,
                last_seen TEXT NOT NULL,
                FOREIGN KEY(key_hash) REFERENCES keys(key_hash)
            );
            CREATE UNIQUE INDEX IF NOT EXISTS activation_unique
                ON activations(key_hash, install_id);
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                key_hash TEXT NOT NULL,
                install_id TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                FOREIGN KEY(key_hash) REFERENCES keys(key_hash)
            );
            CREATE TABLE IF NOT EXISTS audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                actor TEXT,
                action TEXT NOT NULL,
                key_hash TEXT,
                detail TEXT
            );
            """
        )
        for statement in (
            "ALTER TABLE keys ADD COLUMN key_value TEXT",
            "ALTER TABLE keys ADD COLUMN banned INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE keys ADD COLUMN owner TEXT",
            "ALTER TABLE keys ADD COLUMN note TEXT",
        ):
            try:
                self.connection.execute(statement)
            except sqlite3.OperationalError:
                pass
        self.connection.commit()

    def create_key(self, plan, owner="", note=""):
        if plan not in PLANS:
            raise ValueError("invalid plan")
        key = f"HT-{secrets.token_hex(10).upper()}"
        key_hash = hash_value(key)
        duration = int(PLANS[plan].total_seconds())
        self.connection.execute(
            "INSERT INTO keys(key_hash, key_value, plan, duration_seconds, owner, note, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (key_hash, key, plan, duration, owner, note, iso(utc_now())),
        )
        self.connection.commit()
        self.audit("system", "key.create", key_hash, f"plan={plan}")
        return key

    def activate(self, key, install_id):
        if not install_id or len(install_id) > 128:
            raise ValueError("invalid install id")
        key_hash = hash_value(key)
        row = self.connection.execute(
            "SELECT * FROM keys WHERE key_hash=?", (key_hash,)
        ).fetchone()
        if not row or not row["active"] or row["banned"]:
            raise ValueError("invalid or revoked key")

        now = utc_now()
        if row["activated_at"] is None:
            activated_at = now
            expires_at = now + timedelta(seconds=row["duration_seconds"])
            self.connection.execute(
                "UPDATE keys SET activated_at=?, expires_at=? WHERE key_hash=?",
                (iso(activated_at), iso(expires_at), key_hash),
            )
            expires_at_text = iso(expires_at)
        else:
            expires_at_text = row["expires_at"]
        if datetime.fromisoformat(expires_at_text) <= now:
            raise ValueError("license expired")

        active_devices = self.connection.execute(
            "SELECT COUNT(*) FROM activations WHERE key_hash=? AND active=1",
            (key_hash,),
        ).fetchone()[0]
        existing = self.connection.execute(
            "SELECT id FROM activations WHERE key_hash=? AND install_id=?",
            (key_hash, install_id),
        ).fetchone()
        if not existing and active_devices >= row["max_devices"]:
            raise ValueError("device limit reached")

        if existing:
            self.connection.execute(
                "UPDATE activations SET active=1, last_seen=? "
                "WHERE key_hash=? AND install_id=?",
                (iso(now), key_hash, install_id),
            )
        else:
            self.connection.execute(
                "INSERT INTO activations(key_hash, install_id, first_seen, last_seen) "
                "VALUES (?, ?, ?, ?)",
                (key_hash, install_id, iso(now), iso(now)),
            )

        token = secrets.token_urlsafe(32)
        session_expires = now + timedelta(hours=24)
        self.connection.execute(
            "INSERT INTO sessions(token_hash, key_hash, install_id, expires_at) "
            "VALUES (?, ?, ?, ?)",
            (hash_value(token), key_hash, install_id, iso(session_expires)),
        )
        self.connection.commit()
        return token, expires_at_text

    def validate(self, token, install_id):
        row = self.connection.execute(
            "SELECT s.*, k.active AS key_active, k.banned, k.expires_at AS license_expires, "
            "s.expires_at AS session_expires "
            "FROM sessions s JOIN keys k ON k.key_hash=s.key_hash "
            "WHERE s.token_hash=?",
            (hash_value(token),),
        ).fetchone()
        if not row or not row["key_active"] or row["banned"] or row["install_id"] != install_id:
            raise ValueError("invalid session")
        now = utc_now()
        if datetime.fromisoformat(row["session_expires"]) <= now:
            raise ValueError("session expired")
        if datetime.fromisoformat(row["license_expires"]) <= now:
            raise ValueError("license expired")
        return row["license_expires"]

    def revoke_hash(self, key_hash):
        self.connection.execute(
            "UPDATE keys SET active=0 WHERE key_hash=?", (key_hash,)
        )
        self.connection.execute(
            "DELETE FROM sessions WHERE key_hash=?", (key_hash,)
        )
        self.connection.commit()

    def revoke(self, key):
        self.revoke_hash(hash_value(key))

    def audit(self, actor, action, key_hash=None, detail=""):
        self.connection.execute(
            "INSERT INTO audit(created_at, actor, action, key_hash, detail) "
            "VALUES (?, ?, ?, ?, ?)",
            (iso(utc_now()), actor, action, key_hash, detail),
        )
        self.connection.commit()

    def set_banned(self, key_hash, banned):
        self.connection.execute(
            "UPDATE keys SET banned=? WHERE key_hash=?", (1 if banned else 0, key_hash)
        )
        if banned:
            self.connection.execute(
                "DELETE FROM sessions WHERE key_hash=?", (key_hash,)
            )
        self.connection.commit()

    def reset_key(self, key_hash):
        self.connection.execute(
            "UPDATE keys SET active=1, banned=0, activated_at=NULL, expires_at=NULL "
            "WHERE key_hash=?", (key_hash,)
        )
        self.connection.execute(
            "DELETE FROM activations WHERE key_hash=?", (key_hash,)
        )
        self.connection.execute(
            "DELETE FROM sessions WHERE key_hash=?", (key_hash,)
        )
        self.connection.commit()

    def add_time(self, key_hash, seconds):
        row = self.connection.execute(
            "SELECT activated_at, expires_at FROM keys WHERE key_hash=?", (key_hash,)
        ).fetchone()
        if not row:
            raise ValueError("key not found")
        base = datetime.fromisoformat(row["expires_at"]) if row["expires_at"] else utc_now()
        if base <= utc_now():
            base = utc_now()
        self.connection.execute(
            "UPDATE keys SET expires_at=? WHERE key_hash=?",
            (iso(base + timedelta(seconds=seconds)), key_hash),
        )
        self.connection.commit()

    def audit_rows(self, limit=100):
        return self.connection.execute(
            "SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()

    def dashboard_data(self):
        keys = self.connection.execute(
            "SELECT * FROM keys ORDER BY id DESC"
        ).fetchall()
        activations = self.connection.execute(
            "SELECT * FROM activations ORDER BY id DESC"
        ).fetchall()
        return keys, activations


class Handler(BaseHTTPRequestHandler):
    database = None
    admin_secret = ""
    admin_user = "admin"
    admin_password = ""
    session_secret = os.environ.get("LICENSE_SESSION_SECRET", secrets.token_urlsafe(32))
    login_attempts = {}
    login_lock = threading.Lock()
    login_attempt_limit = 5
    login_lock_seconds = 300

    server_version = "HackingToolLicense/1.0"

    def login_limited(self):
        address = self.client_address[0]
        now = time.monotonic()
        with self.login_lock:
            attempts, locked_until = self.login_attempts.get(address, (0, 0))
            if locked_until > now:
                return True
            if locked_until and locked_until <= now:
                attempts = 0
                locked_until = 0
            self.login_attempts[address] = (attempts, locked_until)
        return False

    def record_failed_login(self):
        address = self.client_address[0]
        now = time.monotonic()
        with self.login_lock:
            attempts, locked_until = self.login_attempts.get(address, (0, 0))
            attempts += 1
            if attempts >= self.login_attempt_limit:
                locked_until = now + self.login_lock_seconds
            self.login_attempts[address] = (attempts, locked_until)

    def send_json(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_html(self, status, body, headers=None):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; form-action 'self'")
        for name, value in (headers or []):
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def read_body(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length > 1_000_000:
            raise ValueError("request too large")
        return self.rfile.read(length).decode("utf-8")

    def read_json(self):
        return json.loads(self.read_body() or "{}")

    def authorized_admin(self):
        return hmac.compare_digest(
            self.headers.get("X-Admin-Secret", ""),
            self.admin_secret,
        )

    def session_cookie(self):
        cookie = self.headers.get("Cookie", "")
        for item in cookie.split(";"):
            if item.strip().startswith("license_session="):
                return item.strip().split("=", 1)[1]
        return ""

    def valid_dashboard_session(self):
        token = self.session_cookie()
        if not token or "." not in token:
            return False
        payload, signature = token.rsplit(".", 1)
        expected = hmac.new(
            self.session_secret.encode(), payload.encode(), hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(signature, expected)

    def dashboard_csrf(self):
        token = self.session_cookie()
        return hmac.new(
            self.session_secret.encode(), token.encode(), hashlib.sha256
        ).hexdigest()

    def valid_dashboard_csrf(self, form):
        return hmac.compare_digest(
            form.get("csrf", [""])[0],
            self.dashboard_csrf(),
        )

    def dashboard_login(self):
        if self.login_limited():
            self.send_html(429, login_page("Too many login attempts; try again later"))
            return
        form = urllib.parse.parse_qs(self.read_body())
        user = form.get("username", [""])[0]
        password = form.get("password", [""])[0]
        if os.environ.get("LICENSE_DEBUG_LOGIN", "0") == "1":
            print("login debug", hmac.compare_digest(user, self.admin_user), hmac.compare_digest(password, self.admin_password))
        if hmac.compare_digest(user, self.admin_user) and hmac.compare_digest(
            password, self.admin_password
        ):
            with self.login_lock:
                self.login_attempts.pop(self.client_address[0], None)
            payload = secrets.token_hex(16)
            signature = hmac.new(
                self.session_secret.encode(), payload.encode(), hashlib.sha256
            ).hexdigest()
            token = f"{payload}.{signature}"
            secure = "; Secure" if os.environ.get("LICENSE_HTTPS", "0") == "1" else ""
            self.send_html(
                303,
                "Redirecting",
                [("Location", "/dashboard"), ("Set-Cookie", f"license_session={token}; HttpOnly; SameSite=Strict; Path=/{secure}")],
            )
        else:
            self.record_failed_login()
            self.send_html(401, login_page(
                f"Invalid credentials (user={hmac.compare_digest(user, self.admin_user)}, "
                f"password={hmac.compare_digest(password, self.admin_password)})"
            ))

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        try:
            if path == "/dashboard/login":
                self.dashboard_login()
                return

            if path.startswith("/dashboard/") and not self.valid_dashboard_session():
                self.send_html(303, "Redirecting", [("Location", "/dashboard")])
                return

            if path in (
                "/dashboard/create",
                "/dashboard/revoke",
                "/dashboard/reset",
                "/dashboard/add-time",
                "/dashboard/ban",
            ):
                form = urllib.parse.parse_qs(self.read_body())
                if not self.valid_dashboard_csrf(form):
                    self.send_html(403, "<h1>Invalid CSRF token</h1>")
                    return
            else:
                form = {}

            if path == "/dashboard/create":
                key = self.database.create_key(
                    form.get("plan", [""])[0].lower(),
                    form.get("owner", [""])[0],
                )
                self.send_html(
                    200,
                    dashboard_page(self.database, notice=f"Created key: {key}", csrf=self.dashboard_csrf()),
                )
                return

            if path == "/dashboard/revoke":
                self.database.revoke_hash(form.get("key_hash", [""])[0])
                self.database.audit("admin", "key.revoke", form.get("key_hash", [""])[0])
                self.send_html(
                    200,
                    dashboard_page(self.database, notice="Key revoked.", csrf=self.dashboard_csrf()),
                )
                return

            if path == "/dashboard/reset":
                key_hash = form.get("key_hash", [""])[0]
                self.database.reset_key(key_hash)
                self.database.audit("admin", "key.reset", key_hash)
                self.send_html(200, dashboard_page(
                    self.database, notice="Key reset.", csrf=self.dashboard_csrf()
                ))
                return

            if path == "/dashboard/add-time":
                key_hash = form.get("key_hash", [""])[0]
                seconds = int(form.get("seconds", ["0"])[0])
                if seconds not in (86400, 604800, 2592000, 31536000):
                    raise ValueError("invalid duration")
                self.database.add_time(key_hash, seconds)
                self.database.audit("admin", "key.add_time", key_hash, f"seconds={seconds}")
                self.send_html(200, dashboard_page(
                    self.database, notice="Time added.", csrf=self.dashboard_csrf()
                ))
                return

            if path == "/dashboard/ban":
                key_hash = form.get("key_hash", [""])[0]
                banned = form.get("banned", ["0"])[0] == "1"
                self.database.set_banned(key_hash, banned)
                self.database.audit("admin", "key.ban" if banned else "key.unban", key_hash)
                self.send_html(200, dashboard_page(
                    self.database, notice="Ban state updated.", csrf=self.dashboard_csrf()
                ))
                return

            payload = self.read_json()
            if path == "/api/activate":
                token, expires_at = self.database.activate(
                    str(payload.get("key", "")),
                    str(payload.get("install_id", "")),
                )
                self.send_json(200, {"session": token, "expires_at": expires_at})
            elif path == "/api/validate":
                expires_at = self.database.validate(
                    str(payload.get("session", "")),
                    str(payload.get("install_id", "")),
                )
                self.send_json(200, {"valid": True, "expires_at": expires_at})
            elif path == "/api/admin/create":
                if not self.authorized_admin():
                    self.send_json(401, {"error": "unauthorized"})
                    return
                key = self.database.create_key(str(payload.get("plan", "")).lower())
                self.send_json(200, {"key": key})
            elif path == "/api/admin/revoke":
                if not self.authorized_admin():
                    self.send_json(401, {"error": "unauthorized"})
                    return
                self.database.revoke(str(payload.get("key", "")))
                self.send_json(200, {"revoked": True})
            else:
                self.send_json(404, {"error": "not found"})
        except (ValueError, json.JSONDecodeError) as exc:
            self.send_json(400, {"error": str(exc)})
        except sqlite3.Error:
            self.send_json(500, {"error": "database error"})

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/health":
            self.send_json(200, {"ok": True})
        elif path == "/dashboard" or path == "/":
            if self.valid_dashboard_session():
                self.send_html(200, dashboard_page(self.database, csrf=self.dashboard_csrf()))
            else:
                self.send_html(200, login_page())
        else:
            self.send_html(404, "<h1>Not found</h1>")

    def log_message(self, format, *args):
        return


def login_page(message=""):
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>HackingTool License Admin</title>
<style>body{{background:#0b1020;color:#dbe7ff;font-family:system-ui;margin:0;display:grid;place-items:center;height:100vh}}
.card{{background:#151d35;padding:32px;border-radius:16px;width:min(360px,calc(100% - 64px));box-shadow:0 20px 70px #000}}
h1{{font-size:22px}}input,button{{box-sizing:border-box;width:100%;padding:12px;margin:8px 0;border-radius:8px;border:1px solid #40517a}}
input{{background:#0b1020;color:white}}button{{background:#7c4dff;color:white;font-weight:700}}.error{{color:#ff9aa8}}</style></head>
<body><form class="card" method="post" action="/dashboard/login"><h1>License Server Admin</h1>
<p class="error">{html.escape(message)}</p>
<input name="username" autocomplete="username" placeholder="Username" required>
<input name="password" type="password" autocomplete="current-password" placeholder="Password" required>
<button type="submit">Sign in</button></form></body></html>"""


def dashboard_page(database, notice="", csrf=""):
    keys, activations = database.dashboard_data()
    key_rows = []
    audit_rows = []
    for row in keys:
        state = "Banned" if row["banned"] else ("Revoked" if not row["active"] else "Active")
        key_value = (row["key_value"] or "").strip()
        key_display = key_value if key_value else "Legacy key - plaintext unavailable"
        copy_button = (
            f"<button type='button' class='copy-button' "
            f"data-key=\"{html.escape(key_value, quote=True)}\">Copy</button>"
            if key_value else "<button disabled>Unavailable</button>"
        )
        device_count = database.connection.execute(
            "SELECT COUNT(*) FROM activations WHERE key_hash=? AND active=1",
            (row["key_hash"],),
        ).fetchone()[0]
        key_rows.append(
            "<tr>"
            f"<td><code class='key'>{html.escape(key_display)}</code> {copy_button}</td>"
            f"<td>{html.escape(row['plan'])}</td><td>{html.escape(state)}</td>"
            f"<td>{html.escape(row['owner'] or '-')}</td><td>{device_count}/{row['max_devices']}</td>"
            f"<td>{html.escape(row['activated_at'] or '-')}</td><td>{html.escape(row['expires_at'] or '-')}</td>"
            "<td>"
            f"<form method='post' action='/dashboard/revoke'><input type='hidden' name='csrf' value='{csrf}'>"
            f"<input type='hidden' name='key_hash' value='{html.escape(row['key_hash'])}'><button>Revoke</button></form>"
            f"<form method='post' action='/dashboard/reset'><input type='hidden' name='csrf' value='{csrf}'>"
            f"<input type='hidden' name='key_hash' value='{html.escape(row['key_hash'])}'><button>Reset</button></form>"
            f"<form method='post' action='/dashboard/add-time'><input type='hidden' name='csrf' value='{csrf}'>"
            f"<input type='hidden' name='key_hash' value='{html.escape(row['key_hash'])}'><select name='seconds'>"
            "<option value='86400'>+1 day</option><option value='604800'>+1 week</option>"
            "<option value='2592000'>+30 days</option><option value='31536000'>+1 year</option>"
            f"</select><button>Add time</button></form>"
            f"<form method='post' action='/dashboard/ban'><input type='hidden' name='csrf' value='{csrf}'>"
            f"<input type='hidden' name='key_hash' value='{html.escape(row['key_hash'])}'>"
            f"<input type='hidden' name='banned' value='{'0' if row['banned'] else '1'}'>"
            f"<button>{'Unban' if row['banned'] else 'Ban'}</button></form>"
            "</td></tr>"
        )
    activation_rows = [
        f"<tr><td><code>{html.escape(row['key_hash'][:16])}...</code></td>"
        f"<td><code>{html.escape(row['install_id'])}</code></td>"
        f"<td>{html.escape(row['first_seen'])}</td><td>{html.escape(row['last_seen'])}</td>"
        f"<td>{'Active' if row['active'] else 'Inactive'}</td></tr>"
        for row in activations
    ]
    for row in database.audit_rows():
        audit_rows.append(
            f"<tr><td>{html.escape(row['created_at'])}</td><td>{html.escape(row['actor'] or '-')}</td>"
            f"<td>{html.escape(row['action'])}</td><td><code>{html.escape(row['key_hash'] or '-')}</code></td>"
            f"<td>{html.escape(row['detail'] or '-')}</td></tr>"
        )
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>HackingTool Licenses</title><style>body{{background:#0b1020;color:#dbe7ff;font-family:system-ui;margin:0}}
header{{padding:18px 28px;background:#151d35}}main{{padding:24px}}table{{border-collapse:collapse;width:100%;background:#151d35}}
th,td{{padding:10px;border-bottom:1px solid #303d60;text-align:left}}code{{overflow-wrap:anywhere}}
button,select{{padding:8px;border-radius:8px;border:0;margin:2px}}button{{background:#7c4dff;color:white}}.notice{{color:#66e7a3}}
form{{display:inline}}.scroll{{overflow-x:auto}}</style>
<script>
async function copyText(text) {{
  try {{
    await navigator.clipboard.writeText(text);
  }} catch (error) {{
    const area = document.createElement('textarea');
    area.value = text;
    document.body.appendChild(area);
    area.select();
    document.execCommand('copy');
    area.remove();
  }}
  alert('Key copied');
}}
document.addEventListener('click', (event) => {{
  const button = event.target.closest('.copy-button');
  if (button) copyText(button.dataset.key);
}});
</script></head>
<body><header><b>HackingTool License Dashboard</b></header><main>
<p class="notice">{html.escape(notice)}</p>
<h2>Create key</h2><form method="post" action="/dashboard/create"><input type="hidden" name="csrf" value="{csrf}">
<input name="owner" placeholder="Customer / owner"> <select name="plan">
<option value="day">1 day</option><option value="week">1 week</option><option value="month">1 month</option><option value="year">1 year</option>
</select> <button>Create</button></form>
<h2>Keys</h2><div class="scroll"><table><tr><th>Key / Copy</th><th>Plan</th><th>Status</th><th>Owner</th><th>Devices</th><th>Activated</th><th>Expires</th><th>Actions</th></tr>
{''.join(key_rows)}</table></div>
<h2>Devices / Users</h2><div class="scroll"><table><tr><th>Key</th><th>Install ID</th><th>First seen</th><th>Last seen</th><th>Status</th></tr>
{''.join(activation_rows)}</table></div>
<h2>Audit log</h2><div class="scroll"><table><tr><th>Time</th><th>Actor</th><th>Action</th><th>Key</th><th>Detail</th></tr>
{''.join(audit_rows)}</table></div></main></body></html>"""


def credential_file(path):
    path = Path(path)
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    password = secrets.token_urlsafe(18)
    path.write_text(password + "\n", encoding="utf-8")
    path.chmod(stat.S_IRUSR | stat.S_IWUSR)
    return password


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--database", default="license.db")
    parser.add_argument("--password-file", default=".license-admin-password")
    args = parser.parse_args()

    admin_secret = os.environ.get("LICENSE_ADMIN_SECRET", "")
    admin_user = os.environ.get("LICENSE_ADMIN_USER", "admin")
    admin_password = os.environ.get("LICENSE_ADMIN_PASSWORD", "")
    generated_password = False
    if not admin_password:
        password_path = Path(args.password_file)
        if password_path.exists():
            admin_password = password_path.read_text(encoding="utf-8").strip()
        else:
            admin_password = secrets.token_urlsafe(18)
            password_path.write_text(admin_password + "\n", encoding="utf-8")
            password_path.chmod(stat.S_IRUSR | stat.S_IWUSR)
            generated_password = True
    if not admin_secret:
        raise SystemExit("LICENSE_ADMIN_SECRET environment variable is required")

    database = LicenseDatabase(args.database)
    Handler.database = database
    Handler.admin_secret = admin_secret
    Handler.admin_user = admin_user
    Handler.admin_password = admin_password
    class LicenseHTTPServer(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    server = LicenseHTTPServer((args.host, args.port), Handler)
    print(f"License dashboard: http://{args.host}:{args.port}/dashboard")
    print(f"Admin username: {admin_user}")
    print(f"Admin password: {admin_password}")
    if generated_password:
        print(f"Generated password saved with owner-only permissions to {args.password_file}")
    if args.host not in ("127.0.0.1", "::1", "localhost"):
        print("WARNING: binding publicly; use HTTPS and firewall/reverse-proxy protection.")
    server.serve_forever()


if __name__ == "__main__":
    main()
