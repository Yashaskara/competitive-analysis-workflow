"""Analysis lifecycle: queued -> running -> completed | failed.

Terminal states are final: late or duplicate callbacks cannot change a finished analysis.
"""

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import session_factory
from app.models import Analysis, AnalysisStatus, utcnow
from app.services import n8n
from app.services.report import ReportInvalid, render, validate_report

log = logging.getLogger(__name__)

ACTIVE = (AnalysisStatus.queued, AnalysisStatus.running)


def _as_aware(dt: datetime | None) -> datetime | None:
    if dt is not None and dt.tzinfo is None:  # SQLite drops tzinfo
        return dt.replace(tzinfo=timezone.utc)
    return dt


def mark_failed(db: Session, analysis: Analysis, code: str, message: str, detail: dict | None = None) -> bool:
    """Atomically move an active analysis to failed. Returns False if it was already finished."""
    result = db.execute(
        update(Analysis)
        .where(Analysis.id == analysis.id, Analysis.status.in_(ACTIVE))
        .values(
            status=AnalysisStatus.failed,
            error={"code": code, "message": message, "detail": detail or {}},
            finished_at=utcnow(),
        )
    )
    db.commit()
    db.refresh(analysis)
    if result.rowcount:
        log.warning("analysis %s failed: %s (%s)", analysis.id, code, message)
    return bool(result.rowcount)


def start_analysis(analysis_id: str) -> None:
    """Background task: call the n8n webhook and record the outcome."""
    db = session_factory()
    try:
        analysis = db.get(Analysis, analysis_id)
        if analysis is None or analysis.status != AnalysisStatus.queued:
            return
        try:
            result = n8n.trigger_workflow(analysis)
        except n8n.WorkflowTriggerError as exc:
            mark_failed(db, analysis, "workflow_trigger_failed", str(exc), exc.detail)
            return
        # Only move to running if nothing (e.g. a fast failure callback) finished it meanwhile.
        db.execute(
            update(Analysis)
            .where(Analysis.id == analysis.id, Analysis.status == AnalysisStatus.queued)
            .values(status=AnalysisStatus.running, started_at=utcnow(), n8n_execution_id=result.execution_id)
        )
        db.commit()
    except Exception:  # never leave an analysis stuck in queued because of a bug here
        log.exception("unexpected error starting analysis %s", analysis_id)
        analysis = db.get(Analysis, analysis_id)
        if analysis is not None:
            mark_failed(db, analysis, "internal_error", "Unexpected error while starting the workflow")
    finally:
        db.close()


def complete_analysis(db: Session, analysis: Analysis, report_data: dict, execution_id: str | None) -> bool:
    try:
        report = validate_report(report_data, analysis.id)
    except ReportInvalid as exc:
        mark_failed(db, analysis, "invalid_report", "The workflow returned a report that failed validation", {"errors": exc.errors})
        return False
    html, md = render(report)
    result = db.execute(
        update(Analysis)
        .where(Analysis.id == analysis.id, Analysis.status.in_(ACTIVE))
        .values(
            status=AnalysisStatus.completed,
            report=report,
            report_html=html,
            report_markdown=md,
            finished_at=utcnow(),
            n8n_execution_id=analysis.n8n_execution_id or execution_id,
        )
    )
    db.commit()
    db.refresh(analysis)
    return bool(result.rowcount)


def expire_stale(db: Session) -> int:
    """Watchdog: fail analyses whose workflow never called back (n8n crashed, network split...)."""
    settings = get_settings()
    cutoff = utcnow() - timedelta(seconds=settings.analysis_timeout_seconds)
    stale = db.scalars(select(Analysis).where(Analysis.status.in_(ACTIVE), Analysis.created_at < cutoff)).all()
    count = 0
    for analysis in stale:
        if mark_failed(
            db,
            analysis,
            "workflow_timeout",
            f"No result from the n8n workflow within {settings.analysis_timeout_seconds} seconds",
            {"n8n_execution_id": analysis.n8n_execution_id},
        ):
            count += 1
    return count


def check_timeout(db: Session, analysis: Analysis) -> None:
    """Lazy watchdog on read, so a status request never shows a stale 'running'."""
    settings = get_settings()
    created = _as_aware(analysis.created_at)
    if analysis.status in ACTIVE and created and utcnow() - created > timedelta(seconds=settings.analysis_timeout_seconds):
        mark_failed(
            db,
            analysis,
            "workflow_timeout",
            f"No result from the n8n workflow within {settings.analysis_timeout_seconds} seconds",
            {"n8n_execution_id": analysis.n8n_execution_id},
        )
