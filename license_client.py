import json
import os
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from constants import USER_CONFIG_DIR


LICENSE_FILE = Path(USER_CONFIG_DIR) / "license.json"
INSTALL_ID_FILE = Path(USER_CONFIG_DIR) / "install_id"


def server_url():
    return os.environ.get(
        "HACKINGTOOL_LICENSE_SERVER_URL",
        "http://127.0.0.1:8787",
    ).rstrip("/")


def install_id():
    INSTALL_ID_FILE.parent.mkdir(parents=True, exist_ok=True)
    if INSTALL_ID_FILE.exists():
        return INSTALL_ID_FILE.read_text(encoding="utf-8").strip()
    value = str(uuid.uuid4())
    INSTALL_ID_FILE.write_text(value + "\n", encoding="utf-8")
    return value


def post(path, payload):
    request = urllib.request.Request(
        server_url() + path,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read().decode("utf-8"))


def activate(key):
    response = post("/api/activate", {"key": key.strip(), "install_id": install_id()})
    LICENSE_FILE.parent.mkdir(parents=True, exist_ok=True)
    LICENSE_FILE.write_text(
        json.dumps({
            "key": key.strip(),
            "session": response["session"],
            "expires_at": response["expires_at"],
        }),
        encoding="utf-8",
    )
    return response


def validate():
    if not LICENSE_FILE.exists():
        return False, "No license activated"
    try:
        stored = json.loads(LICENSE_FILE.read_text(encoding="utf-8"))
        response = post("/api/validate", {
            "session": stored.get("session", ""),
            "install_id": install_id(),
        })
        return bool(response.get("valid")), response
    except (OSError, json.JSONDecodeError, urllib.error.URLError, KeyError) as exc:
        return False, str(exc)
