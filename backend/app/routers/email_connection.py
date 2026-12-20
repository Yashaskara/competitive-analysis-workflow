import logging
import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import HTMLResponse
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.deps import current_customer
from app.models import ConnectionStatus, Customer, EmailConnection, OAuthState, utcnow
from app.schemas import ConnectStart, EmailConnectionOut
from app.security import TokenCipher, sign_state, verify_state
from app.services import gmail

log = logging.getLogger(__name__)
router = APIRouter(tags=["email connection"])

STATE_TTL = timedelta(minutes=10)


@router.post("/email-connection/google/start", response_model=ConnectStart)
def start_google_connection(customer: Customer = Depends(current_customer), db: Session = Depends(get_db)) -> ConnectStart:
    """Return a Google consent URL bound to the calling customer.

    Open it in a browser, sign in with the Gmail account this customer will send from,
    and approve. Google redirects to /oauth/google/callback.
    """
    settings = get_settings()
    if not settings.google_client_id or not settings.google_client_secret:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Google OAuth client is not configured on the server")
    nonce = secrets.token_urlsafe(32)
    db.add(OAuthState(nonce=nonce, customer_id=customer.id, expires_at=utcnow() + STATE_TTL))
    db.commit()
    url = gmail.build_authorization_url(sign_state(settings.oauth_state_secret, nonce))
    return ConnectStart(authorization_url=url, expires_in_seconds=int(STATE_TTL.total_seconds()))


def _page(title: str, body: str, code: int = 200) -> HTMLResponse:
    from html import escape

    return HTMLResponse(
        f"<!doctype html><title>{escape(title)}</title><body style='font-family:sans-serif;max-width:640px;margin:40px auto'>"
        f"<h2>{escape(title)}</h2><p>{escape(body)}</p></body>",
        status_code=code,
    )


@router.get("/oauth/google/callback", include_in_schema=True)
def google_callback(
    db: Session = Depends(get_db),
    code: str | None = Query(None),
    state: str | None = Query(None),
    error: str | None = Query(None),
):
    """OAuth redirect target. The customer is identified ONLY by the signed, single-use `state`."""
    settings = get_settings()
    if error:
        return _page("Connection cancelled", f"Google returned: {error}", 400)
    if not code or not state:
        return _page("Invalid request", "Missing code or state.", 400)

    nonce = verify_state(settings.oauth_state_secret, state)
    if nonce is None:
        return _page("Invalid state", "The state parameter signature is invalid.", 400)
    # Claim the nonce atomically: single use, unexpired.
    claimed = db.execute(
        update(OAuthState)
        .where(OAuthState.nonce == nonce, OAuthState.used_at.is_(None), OAuthState.expires_at > utcnow())
        .values(used_at=utcnow())
    )
    db.commit()
    record = db.get(OAuthState, nonce)
    if not claimed.rowcount or record is None:
        return _page("Link expired", "This connection link was already used or has expired. Start again.", 400)

    customer = db.get(Customer, record.customer_id)
    try:
        tokens = gmail.exchange_code(code)
        email_address = gmail.fetch_email_address(tokens["access_token"])
    except gmail.GmailAuthError as exc:
        log.warning("OAuth callback failed for customer %s: %s", record.customer_id, exc)
        return _page("Connection failed", str(exc), 400)

    encrypted = TokenCipher(settings.token_encryption_key).encrypt(tokens["refresh_token"])
    conn = customer.email_connection
    if conn is None:
        conn = EmailConnection(customer_id=customer.id)
        db.add(conn)
    conn.provider = "gmail"
    conn.email_address = email_address
    conn.encrypted_refresh_token = encrypted
    conn.scopes = tokens.get("scope", "")
    conn.status = ConnectionStatus.active
    conn.last_error = None
    conn.connected_at = utcnow()
    db.commit()
    log.info("customer %s connected sender %s", customer.id, email_address)
    return _page("Gmail connected", f"{email_address} is now the sender account for {customer.name}. You can close this tab.")


@router.get("/email-connection", response_model=EmailConnectionOut)
def get_connection(customer: Customer = Depends(current_customer)) -> EmailConnectionOut:
    if customer.email_connection is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No email account connected")
    return EmailConnectionOut.model_validate(customer.email_connection)


@router.delete("/email-connection", status_code=status.HTTP_204_NO_CONTENT)
def delete_connection(customer: Customer = Depends(current_customer), db: Session = Depends(get_db)) -> None:
    conn = customer.email_connection
    if conn is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No email account connected")
    try:
        gmail.revoke(TokenCipher(get_settings().token_encryption_key).decrypt(conn.encrypted_refresh_token))
    except ValueError:
        pass
    # Keep the row (deliveries reference it) but drop the credential.
    conn.encrypted_refresh_token = ""
    conn.status = ConnectionStatus.needs_reconnect
    conn.last_error = "Disconnected by customer"
    db.commit()

