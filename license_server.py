#!/usr/bin/env python3
import argparse
import hashlib
import json
import os
import secrets
import sqlite3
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
        activated_at = row["activated_at"]
        expires_at = row["expires_at"]
        if activated_at is None:
            activated_at_dt = now
            expires_at_dt = now + timedelta(seconds=row["duration_seconds"])
            self.connection.execute(
                "UPDATE keys SET activated_at=?, expires_at=? WHERE key_hash=?",
                (iso(activated_at_dt), iso(expires_at_dt), key_hash),
            )
            activated_at = iso(activated_at_dt)
            expires_at = iso(expires_at_dt)
        if datetime.fromisoformat(expires_at) <= now:
            raise ValueError("license expired")

        active_devices = self.connection.execute(
            "SELECT COUNT(*) FROM activations "
            "WHERE key_hash=? AND active=1",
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
        return token, expires_at

    def validate(self, token, install_id):
        row = self.connection.execute(
            "SELECT s.*, k.active AS key_active, "
            "k.expires_at AS license_expires, s.expires_at AS session_expires "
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

    def revoke(self, key):
        key_hash = hash_value(key)
        self.connection.execute(
            "UPDATE keys SET active=0 WHERE key_hash=?", (key_hash,)
        )
        self.connection.execute(
            "DELETE FROM sessions WHERE key_hash=?", (key_hash,)
        )
        self.connection.commit()


class Handler(BaseHTTPRequestHandler):
    database = None
    admin_secret = ""

    def send_json(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        length = int(self.headers.get("Content-Length", "0"))
        return json.loads(self.rfile.read(length) or b"{}")

    def authorized_admin(self):
        return secrets.compare_digest(
            self.headers.get("X-Admin-Secret", ""),
            self.admin_secret,
        )

    def do_POST(self):
        try:
            payload = self.read_json()
            if self.path == "/api/activate":
                token, expires_at = self.database.activate(
                    str(payload.get("key", "")),
                    str(payload.get("install_id", "")),
                )
                self.send_json(200, {"session": token, "expires_at": expires_at})
            elif self.path == "/api/validate":
                expires_at = self.database.validate(
                    str(payload.get("session", "")),
                    str(payload.get("install_id", "")),
                )
                self.send_json(200, {"valid": True, "expires_at": expires_at})
            elif self.path == "/api/admin/create":
                if not self.authorized_admin():
                    self.send_json(401, {"error": "unauthorized"})
                    return
                plan = str(payload.get("plan", "")).lower()
                key = self.database.create_key(plan)
                self.send_json(200, {"key": key, "plan": plan})
            elif self.path == "/api/admin/revoke":
                if not self.authorized_admin():
                    self.send_json(401, {"error": "unauthorized"})
                    return
                self.database.revoke(str(payload.get("key", "")))
                self.send_json(200, {"revoked": True})
            else:
                self.send_json(404, {"error": "not found"})
        except (ValueError, json.JSONDecodeError) as exc:
            self.send_json(400, {"error": str(exc)})
        except sqlite3.Error as exc:
            self.send_json(500, {"error": "database error"})

    def do_GET(self):
        if self.path == "/health":
            self.send_json(200, {"ok": True})
        else:
            self.send_json(404, {"error": "not found"})

    def log_message(self, format, *args):
        return


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--database", default="license.db")
    args = parser.parse_args()

    admin_secret = os.environ.get("LICENSE_ADMIN_SECRET", "")
    if not admin_secret:
        raise SystemExit("LICENSE_ADMIN_SECRET environment variable is required")

    database = LicenseDatabase(args.database)
    Handler.database = database
    Handler.admin_secret = admin_secret
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"License server listening on http://{args.host}:{args.port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
