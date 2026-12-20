"""Google OAuth (per customer) and Gmail API sending.

Design:
- Each customer runs Google's consent flow once; we keep only the refresh token, encrypted.
- At send time we exchange it for a short-lived access token held in memory only.
- The sender is always the mailbox the customer connected. Gmail itself enforces that
  `users/me/messages/send` sends as the authenticated account.
"""

import base64
import json
import logging
from email.message import EmailMessage
from urllib.parse import urlencode

import httpx

from app.config import get_settings

log = logging.getLogger(__name__)

AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
USERINFO_ENDPOINT = "https://openidconnect.googleapis.com/v1/userinfo"
SEND_ENDPOINT = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
REVOKE_ENDPOINT = "https://oauth2.googleapis.com/revoke"

GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
SCOPES = ["openid", "email", GMAIL_SEND_SCOPE]


class GmailAuthError(Exception):
    """The stored grant no longer works (revoked, expired, wrong client). Reconnect needed."""

    def __init__(self, message: str, detail: dict | None = None):
        super().__init__(message)
        self.detail = detail or {}


class GmailSendError(Exception):
    def __init__(self, message: str, detail: dict | None = None):
        super().__init__(message)
        self.detail = detail or {}


def _safe_error(resp: httpx.Response) -> dict:
    """Keep Google's error code/description, never the request (which contains tokens)."""
    try:
        data = resp.json()
    except ValueError:
        return {"status_code": resp.status_code}
    err = data.get("error")
    if isinstance(err, dict):  # Gmail API style
        return {"status_code": resp.status_code, "error": err.get("status"), "message": err.get("message")}
    return {"status_code": resp.status_code, "error": err, "message": data.get("error_description")}


def build_authorization_url(state: str) -> str:
    s = get_settings()
    params = {
        "client_id": s.google_client_id,
        "redirect_uri": s.google_redirect_uri,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",  # we need a refresh token
        "prompt": "consent select_account",  # always return a refresh token; let user pick the account
        "include_granted_scopes": "true",
        "state": state,
    }
    return f"{AUTH_ENDPOINT}?{urlencode(params)}"


def exchange_code(code: str) -> dict:
    s = get_settings()
    resp = httpx.post(
        TOKEN_ENDPOINT,
        data={
            "code": code,
            "client_id": s.google_client_id,
            "client_secret": s.google_client_secret,
            "redirect_uri": s.google_redirect_uri,
            "grant_type": "authorization_code",
        },
        timeout=15,
    )
    if resp.status_code != 200:
        raise GmailAuthError("Google rejected the authorization code", _safe_error(resp))
    tokens = resp.json()
    if not tokens.get("refresh_token"):
        raise GmailAuthError("Google did not return a refresh token; remove the app's access and retry")
    granted = set(tokens.get("scope", "").split())
    if GMAIL_SEND_SCOPE not in granted:
        raise GmailAuthError("The gmail.send permission was not granted", {"granted_scopes": sorted(granted)})
    return tokens


def fetch_email_address(access_token: str) -> str:
    resp = httpx.get(USERINFO_ENDPOINT, headers={"Authorization": f"Bearer {access_token}"}, timeout=15)
    if resp.status_code != 200:
        raise GmailAuthError("Could not read the connected account's address", _safe_error(resp))
    info = resp.json()
    if not info.get("email") or not info.get("email_verified", False):
        raise GmailAuthError("Google account has no verified email address")
    return info["email"].lower()


def refresh_access_token(refresh_token: str) -> str:
    s = get_settings()
    resp = httpx.post(
        TOKEN_ENDPOINT,
        data={
            "client_id": s.google_client_id,
            "client_secret": s.google_client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        },
        timeout=15,
    )
    if resp.status_code != 200:
        detail = _safe_error(resp)
        if detail.get("error") in ("invalid_grant", "unauthorized_client", "invalid_client"):
            raise GmailAuthError("Gmail authorization is no longer valid; reconnect the account", detail)
        raise GmailSendError("Could not obtain a Gmail access token", detail)
    return resp.json()["access_token"]


def build_message(
    *, from_address: str, to_address: str, subject: str, html: str, text: str, attachments: list[tuple[str, str, bytes]]
) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = from_address
    msg["To"] = to_address
    msg["Subject"] = subject
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")
    for filename, mime, data in attachments:
        maintype, subtype = mime.split("/", 1)
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)
    return msg


def send_message(refresh_token: str, message: EmailMessage) -> dict:
    access_token = refresh_access_token(refresh_token)
    raw = base64.urlsafe_b64encode(message.as_bytes()).decode()
    try:
        resp = httpx.post(
            SEND_ENDPOINT,
            headers={"Authorization": f"Bearer {access_token}"},
            json={"raw": raw},
            timeout=30,
        )
    except httpx.HTTPError as exc:
        raise GmailSendError(f"Gmail API unreachable: {exc.__class__.__name__}") from exc
    if resp.status_code in (401, 403):
        raise GmailAuthError("Gmail refused to send with this account", _safe_error(resp))
    if resp.status_code != 200:
        raise GmailSendError("Gmail rejected the message", _safe_error(resp))
    data = resp.json()
    log.info("Gmail accepted message id=%s", data.get("id"))
    return {"id": data.get("id"), "thread_id": data.get("threadId"), "label_ids": data.get("labelIds", [])}


def revoke(refresh_token: str) -> None:
    try:
        httpx.post(REVOKE_ENDPOINT, data={"token": refresh_token}, timeout=10)
    except httpx.HTTPError:
        log.warning("Token revocation request failed; the local connection is removed anyway")


def report_attachment(report: dict) -> tuple[str, str, bytes]:
    return ("competitive-analysis.json", "application/json", json.dumps(report, indent=2).encode())
