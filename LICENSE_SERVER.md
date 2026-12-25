# License server

This is an MVP online license service. It is not DRM and cannot prevent
reverse engineering or binary patching.

## Requirements

- Python 3.10+
- A reverse proxy with HTTPS for public deployment
- Persistent storage and backups
- A strong `LICENSE_ADMIN_SECRET`

## Start

```bash
export LICENSE_ADMIN_SECRET="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
export LICENSE_ADMIN_USER="admin"
export LICENSE_ADMIN_PASSWORD="replace-with-a-long-password"
python3 license_server.py --host 127.0.0.1 --port 8787 --database license.db
```

Open `http://127.0.0.1:8787/dashboard` and sign in with
`LICENSE_ADMIN_USER` / `LICENSE_ADMIN_PASSWORD`. If no password is supplied,
the server creates an owner-only `.license-admin-password` file and prints
the generated credentials at startup.

The dashboard supports copyable keys, customer/owner labels, revoke/reset,
ban/unban, add-time actions, device/install details, and audit history.
Dashboard actions use CSRF tokens and login throttling.

For public deployment, run behind HTTPS (Caddy/Nginx), set
`LICENSE_HTTPS=1`, keep `/api/admin/*` authenticated and/or private,
restrict dashboard access, and run periodic SQLite backups.

Do not expose the HTTP server directly to the internet. Put it behind HTTPS
and restrict `/api/admin/*` to a trusted network or authenticated dashboard.

## Create a key

```bash
curl -sS http://127.0.0.1:8787/api/admin/create \
  -H "Content-Type: application/json" \
  -H "X-Admin-Secret: $LICENSE_ADMIN_SECRET" \
  -d '{"plan":"month"}'
```

Plans: `day`, `week`, `month`, `year`.

## Activate a client

Set the server URL and require licensing:

```bash
export HACKINGTOOL_LICENSE_SERVER_URL="https://licenses.example.com"
export HACKINGTOOL_LICENSE_REQUIRED=1
python3 hackingtool.py
```

The client stores an installation UUID in `~/.hackingtool/install_id`.
The default policy permits one active installation UUID per key.

## Tool installation gating

Selecting a tool's Install action requires a valid license key on this
installation. If no key is entered or activation fails, the terminal exits
after a four-second notice. Browsing the menu does not require activation.
