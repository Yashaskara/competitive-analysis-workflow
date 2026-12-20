"""n8n -> backend callbacks. Authenticated with an HMAC signature, not an API key."""

import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import Analysis
from app.security import verify_callback
from app.services.analyses import ACTIVE, complete_analysis, mark_failed

log = logging.getLogger(__name__)
router = APIRouter(prefix="/internal/n8n", tags=["internal (n8n callbacks)"])


@router.post("/callback")
async def n8n_callback(request: Request, db: Session = Depends(get_db)) -> dict:
    """Receives the workflow result.

    Body (signed): {"analysis_id"?, "execution_id"?, "status": "completed"|"failed", "report"?, "error"?}
    Headers: X-Callback-Timestamp (unix seconds), X-Callback-Signature (hex HMAC-SHA256 of "ts.body").
    The error-handler workflow only knows the execution ID, so failures may be matched by it.
    """
    settings = get_settings()
    body = await request.body()
    if not verify_callback(
        settings.n8n_callback_secret,
        request.headers.get("x-callback-timestamp"),
        request.headers.get("x-callback-signature"),
        body,
        settings.callback_max_skew_seconds,
    ):
        log.warning("rejected n8n callback with invalid signature")
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid callback signature")

    try:
        payload = json.loads(body)
    except ValueError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Body must be JSON")

    analysis = None
    if payload.get("analysis_id"):
        analysis = db.get(Analysis, str(payload["analysis_id"]))
    elif payload.get("execution_id") is not None:
        analysis = db.scalar(select(Analysis).where(Analysis.n8n_execution_id == str(payload["execution_id"])))
    if analysis is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown analysis")

    if analysis.status not in ACTIVE:
        # Idempotent: duplicates and late callbacks are acknowledged but change nothing.
        return {"accepted": False, "reason": f"analysis already {analysis.status.value}"}

    execution_id = str(payload["execution_id"]) if payload.get("execution_id") is not None else None
    if payload.get("status") == "completed":
        ok = complete_analysis(db, analysis, payload.get("report") or {}, execution_id)
        return {"accepted": ok, "status": analysis.status.value}
    if payload.get("status") == "failed":
        err = payload.get("error") or {}
        mark_failed(
            db,
            analysis,
            "workflow_failed",
            str(err.get("message") or "The n8n workflow failed"),
            {"node": err.get("node"), "n8n_execution_id": execution_id or analysis.n8n_execution_id},
        )
        return {"accepted": True, "status": analysis.status.value}
    raise HTTPException(status.HTTP_400_BAD_REQUEST, "status must be 'completed' or 'failed'")
