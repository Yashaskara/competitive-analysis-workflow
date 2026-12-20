"""Backend -> n8n: trigger the single reusable workflow for one analysis."""

import json
import logging
import time
from dataclasses import dataclass

import httpx

from app.config import get_settings
from app.models import Analysis
from app.security import callback_signature

log = logging.getLogger(__name__)


class WorkflowTriggerError(Exception):
    def __init__(self, message: str, detail: dict | None = None):
        super().__init__(message)
        self.detail = detail or {}


@dataclass
class TriggerResult:
    execution_id: str | None


def build_payload(analysis: Analysis) -> dict:
    """Only what the research workflow needs. No customer ID, no recipient, no credentials.

    The workflow is customer-agnostic: results are tied back to the customer by the backend
    through `analysis_id`.
    """
    req = analysis.request
    return {
        "analysis_id": analysis.id,
        "company": req["company"],
        "competitors": req["competitors"],
        "priorities": req.get("priorities", []),
    }


def trigger_workflow(analysis: Analysis) -> TriggerResult:
    settings = get_settings()
    # Compact JSON; n8n re-serialises the parsed body with JSON.stringify and checks the same
    # HMAC. Only the signature travels, so the shared secret never appears in n8n's
    # execution history (which stores incoming webhook headers).
    body = json.dumps(build_payload(analysis), separators=(",", ":"), ensure_ascii=False).encode()
    timestamp = str(int(time.time()))
    try:
        resp = httpx.post(
            settings.n8n_webhook_url,
            content=body,
            headers={
                "Content-Type": "application/json",
                "X-Signature-Timestamp": timestamp,
                "X-Signature": callback_signature(settings.n8n_webhook_secret, timestamp, body),
            },
            timeout=settings.n8n_trigger_timeout_seconds,
        )
    except httpx.HTTPError as exc:
        raise WorkflowTriggerError(f"n8n is unreachable: {exc.__class__.__name__}") from exc

    if resp.status_code != 202:
        raise WorkflowTriggerError(
            f"n8n rejected the trigger with HTTP {resp.status_code}",
            {"status_code": resp.status_code, "body": resp.text[:500]},
        )
    try:
        body = resp.json()
    except ValueError:
        body = {}
    execution_id = body.get("execution_id")
    log.info("n8n accepted analysis %s (execution %s)", analysis.id, execution_id)
    return TriggerResult(execution_id=str(execution_id) if execution_id is not None else None)
