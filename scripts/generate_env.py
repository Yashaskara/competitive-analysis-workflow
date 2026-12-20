#!/usr/bin/env python3
"""Create .env from .env.example with fresh random secrets. Refuses to overwrite an existing .env."""

import base64
import os
import secrets
import sys
from pathlib import Path

root = Path(__file__).resolve().parent.parent
target = root / ".env"
if target.exists():
    sys.exit(".env already exists; delete it first if you really want new secrets")

generated = {
    "POSTGRES_PASSWORD": secrets.token_urlsafe(24),
    "TOKEN_ENCRYPTION_KEY": base64.urlsafe_b64encode(os.urandom(32)).decode(),
    "OAUTH_STATE_SECRET": secrets.token_urlsafe(48),
    "N8N_WEBHOOK_SECRET": secrets.token_urlsafe(48),
    "N8N_CALLBACK_SECRET": secrets.token_urlsafe(48),
    "N8N_ENCRYPTION_KEY": secrets.token_urlsafe(32),
}
lines = []
for line in (root / ".env.example").read_text().splitlines():
    key = line.split("=", 1)[0]
    lines.append(f"{key}={generated[key]}" if key in generated and line.endswith("=") else line)
target.write_text("\n".join(lines) + "\n")
os.chmod(target, 0o600)
print("wrote .env (mode 600). Now fill in GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET and ANTHROPIC_API_KEY.")
