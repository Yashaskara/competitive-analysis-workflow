"""Email delivery of a completed report, always from the caller's own connected mailbox."""

import logging

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import (
    Analysis,
    AnalysisStatus,
    ConnectionStatus,
    Customer,
    DeliveryStatus,
    EmailConnection,
    EmailDelivery,
    utcnow,
)
from app.security import TokenCipher
from app.services import gmail

log = logging.getLogger(__name__)


class DeliveryRejected(Exception):
    """Request-level problem (nothing was attempted). Maps to a 409 for the caller."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def deliver_report(db: Session, customer: Customer, analysis: Analysis) -> EmailDelivery:
    # `analysis` was already loaded with an ownership check; re-assert as defence in depth.
    assert analysis.customer_id == customer.id

    if analysis.status != AnalysisStatus.completed or not analysis.report_html:
        raise DeliveryRejected("analysis_not_completed", f"Analysis is '{analysis.status.value}', not 'completed'")

    # The sender is looked up from the authenticated customer. Nothing in the request can choose it.
    connection: EmailConnection | None = customer.email_connection
    if connection is None:
        raise DeliveryRejected("no_email_connection", "Connect a Gmail account first (POST /email-connection/google/start)")
    if connection.status != ConnectionStatus.active:
        raise DeliveryRejected("email_connection_needs_reconnect", "The connected Gmail account must be reconnected")
    if connection.email_address.lower() == analysis.recipient_email.lower():
        raise DeliveryRejected("recipient_is_sender", "The recipient must be different from the connected sender account")

    delivery = EmailDelivery(
        analysis_id=analysis.id,
        customer_id=customer.id,
        email_connection_id=connection.id,
        status=DeliveryStatus.sending,
        from_address=connection.email_address,
        to_address=analysis.recipient_email,
    )
    db.add(delivery)
    db.commit()

    report = analysis.report or {}
    subject_name = report.get("subject", {}).get("name", "your company")
    message = gmail.build_message(
        from_address=connection.email_address,
        to_address=analysis.recipient_email,
        subject=f"Competitive analysis: {subject_name}",
        html=analysis.report_html,
        text=analysis.report_markdown or "",
        attachments=[gmail.report_attachment(report)],
    )

    try:
        refresh_token = TokenCipher(get_settings().token_encryption_key).decrypt(connection.encrypted_refresh_token)
        result = gmail.send_message(refresh_token, message)
    except gmail.GmailAuthError as exc:
        connection.status = ConnectionStatus.needs_reconnect
        connection.last_error = str(exc)
        _finish(db, delivery, DeliveryStatus.failed, error={"code": "email_authorization_failed", "message": str(exc), "detail": exc.detail})
    except gmail.GmailSendError as exc:
        _finish(db, delivery, DeliveryStatus.failed, error={"code": "email_send_failed", "message": str(exc), "detail": exc.detail})
    except ValueError as exc:  # token could not be decrypted (key rotated / tampered)
        connection.status = ConnectionStatus.needs_reconnect
        connection.last_error = str(exc)
        _finish(db, delivery, DeliveryStatus.failed, error={"code": "email_credentials_unreadable", "message": str(exc)})
    except Exception:
        log.exception("unexpected error sending delivery %s", delivery.id)
        _finish(db, delivery, DeliveryStatus.failed, error={"code": "internal_error", "message": "Unexpected error while sending"})
    else:
        # Only here, after Gmail returned a message ID, is the delivery recorded as sent.
        _finish(db, delivery, DeliveryStatus.sent, provider_message_id=result["id"])
    return delivery


def _finish(db: Session, delivery: EmailDelivery, status: DeliveryStatus, error: dict | None = None, provider_message_id: str | None = None) -> None:
    delivery.status = status
    delivery.error = error
    delivery.provider_message_id = provider_message_id
    delivery.finished_at = utcnow()
    db.commit()
    log.info("delivery %s -> %s", delivery.id, status.value)
