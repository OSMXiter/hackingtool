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
                plan TEXT NOT NULL,
                duration_seconds INTEGER NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                activated_at TEXT,
                expires_at TEXT,
                max_devices INTEGER NOT NULL DEFAULT 1,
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
            """
        )
        self.connection.commit()

    def create_key(self, plan):
        if plan not in PLANS:
            raise ValueError("invalid plan")
        key = f"HT-{secrets.token_hex(10).upper()}"
        key_hash = hash_value(key)
        duration = int(PLANS[plan].total_seconds())
        self.connection.execute(
            "INSERT INTO keys(key_hash, plan, duration_seconds, created_at) "
            "VALUES (?, ?, ?, ?)",
            (key_hash, plan, duration, iso(utc_now())),
        )
        self.connection.commit()
        return key

    def activate(self, key, install_id):
        if not install_id or len(install_id) > 128:
            raise ValueError("invalid install id")
        key_hash = hash_value(key)
        row = self.connection.execute(
            "SELECT * FROM keys WHERE key_hash=?", (key_hash,)
        ).fetchone()
        if not row or not row["active"]:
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
            "SELECT s.*, k.active AS key_active, k.expires_at AS license_expires, "
            "s.expires_at AS session_expires "
            "FROM sessions s JOIN keys k ON k.key_hash=s.key_hash "
            "WHERE s.token_hash=?",
            (hash_value(token),),
        ).fetchone()
        if not row or not row["key_active"] or row["install_id"] != install_id:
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

    def send_json(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_html(self, status, body, headers=None):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        for name, value in (headers or []):
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def read_body(self):
        length = int(self.headers.get("Content-Length", "0"))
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

    def dashboard_login(self):
        form = urllib.parse.parse_qs(self.read_body())
        user = form.get("username", [""])[0]
        password = form.get("password", [""])[0]
        if hmac.compare_digest(user, self.admin_user) and hmac.compare_digest(
            password, self.admin_password
        ):
            payload = secrets.token_hex(16)
            signature = hmac.new(
                self.session_secret.encode(), payload.encode(), hashlib.sha256
            ).hexdigest()
            token = f"{payload}.{signature}"
            self.send_html(
                303,
                "Redirecting",
                [("Location", "/dashboard"), ("Set-Cookie", f"license_session={token}; HttpOnly; SameSite=Strict; Path=/")],
            )
        else:
            self.send_html(401, login_page("Invalid username or password"))

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        try:
            if path == "/dashboard/login":
                self.dashboard_login()
                return

            if path.startswith("/dashboard/") and not self.valid_dashboard_session():
                self.send_html(303, "Redirecting", [("Location", "/dashboard")])
                return

            if path == "/dashboard/create":
                form = urllib.parse.parse_qs(self.read_body())
                key = self.database.create_key(form.get("plan", [""])[0].lower())
                self.send_html(
                    200,
                    dashboard_page(self.database, notice=f"Created key: {key}"),
                )
                return

            if path == "/dashboard/revoke":
                form = urllib.parse.parse_qs(self.read_body())
                self.database.revoke_hash(form.get("key_hash", [""])[0])
                self.send_html(
                    200,
                    dashboard_page(self.database, notice="Key revoked."),
                )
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
                self.send_html(200, dashboard_page(self.database))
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


def dashboard_page(database, notice=""):
    keys, activations = database.dashboard_data()
    key_rows = []
    for row in keys:
        state = "Active" if row["active"] else "Revoked"
        key_rows.append(
            f"<tr><td><code>{row['key_hash'][:16]}...</code></td><td>{html.escape(row['plan'])}</td>"
            f"<td>{html.escape(state)}</td><td>{html.escape(row['activated_at'] or '-')}</td>"
            f"<td>{html.escape(row['expires_at'] or '-')}</td>"
            f"<td><form method='post' action='/dashboard/revoke'>"
            f"<input type='hidden' name='key_hash' value='{html.escape(row['key_hash'])}'>"
            f"<button {'disabled' if not row['active'] else ''}>Revoke</button></form></td></tr>"
        )
    activation_rows = [
        f"<tr><td><code>{html.escape(row['key_hash'][:16])}...</code></td>"
        f"<td><code>{html.escape(row['install_id'])}</code></td>"
        f"<td>{html.escape(row['first_seen'])}</td><td>{html.escape(row['last_seen'])}</td>"
        f"<td>{'Active' if row['active'] else 'Inactive'}</td></tr>"
        for row in activations
    ]
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>HackingTool Licenses</title><style>body{{background:#0b1020;color:#dbe7ff;font-family:system-ui;margin:0}}
header{{padding:18px 28px;background:#151d35}}main{{padding:24px}}table{{border-collapse:collapse;width:100%;background:#151d35}}
th,td{{padding:10px;border-bottom:1px solid #303d60;text-align:left}}code{{overflow-wrap:anywhere}}
button,select{{padding:8px;border-radius:8px;border:0}}button{{background:#7c4dff;color:white}}.notice{{color:#66e7a3}}</style></head>
<body><header><b>HackingTool License Dashboard</b></header><main>
<p class="notice">{html.escape(notice)}</p>
<h2>Create key</h2><form method="post" action="/dashboard/create"><select name="plan">
<option value="day">1 day</option><option value="week">1 week</option><option value="month">1 month</option><option value="year">1 year</option>
</select> <button>Create</button></form>
<h2>Keys</h2><table><tr><th>Key hash</th><th>Plan</th><th>Status</th><th>Activated</th><th>Expires</th><th>Action</th></tr>
{''.join(key_rows)}</table>
<h2>Devices</h2><table><tr><th>Key</th><th>Install ID</th><th>First seen</th><th>Last seen</th><th>Status</th></tr>
{''.join(activation_rows)}</table></main></body></html>"""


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
    server = ThreadingHTTPServer((args.host, args.port), Handler)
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
