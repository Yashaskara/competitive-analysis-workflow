from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import current_customer, owned_analysis
from app.models import Analysis, AnalysisStatus, Customer, EmailDelivery
from app.schemas import AnalysisCreate, AnalysisCreated, AnalysisOut, DeliveryOut
from app.services.analyses import check_timeout, start_analysis
from app.services.delivery import DeliveryRejected, deliver_report

router = APIRouter(prefix="/analyses", tags=["analyses"])


def _links(a: Analysis) -> dict[str, str]:
    base = f"/analyses/{a.id}"
    links = {"self": base, "deliveries": f"{base}/deliveries"}
    if a.status == AnalysisStatus.completed:
        links |= {
            "report_json": f"{base}/report?format=json",
            "report_html": f"{base}/report?format=html",
            "report_markdown": f"{base}/report?format=markdown",
            "deliver": f"{base}/deliver",
        }
    return links


def _out(a: Analysis) -> AnalysisOut:
    latest = a.deliveries[-1] if a.deliveries else None
    return AnalysisOut(
        id=a.id,
        status=a.status,
        request=a.request,
        recipient_email=a.recipient_email,
        error=a.error,
        created_at=a.created_at,
        started_at=a.started_at,
        finished_at=a.finished_at,
        report_available=a.report is not None,
        links=_links(a),
        delivery=DeliveryOut.model_validate(latest) if latest else None,
    )


@router.post("", status_code=status.HTTP_202_ACCEPTED, response_model=AnalysisCreated)
def create_analysis(
    body: AnalysisCreate,
    background: BackgroundTasks,
    customer: Customer = Depends(current_customer),
    db: Session = Depends(get_db),
) -> AnalysisCreated:
    conn = customer.email_connection
    if conn is not None and conn.email_address.lower() == body.recipient_email.lower():
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "recipient_email must be different from your connected sender account",
        )
    analysis = Analysis(
        customer_id=customer.id,  # from the API key, never from the body
        request=body.model_dump(mode="json", exclude={"recipient_email"}),
        recipient_email=str(body.recipient_email).lower(),
    )
    db.add(analysis)
    db.commit()
    background.add_task(start_analysis, analysis.id)
    return AnalysisCreated(id=analysis.id, status=analysis.status, links=_links(analysis))


@router.get("", response_model=list[AnalysisOut])
def list_analyses(customer: Customer = Depends(current_customer), db: Session = Depends(get_db)) -> list[AnalysisOut]:
    rows = db.scalars(
        select(Analysis).where(Analysis.customer_id == customer.id).order_by(Analysis.created_at.desc()).limit(50)
    ).all()
    return [_out(a) for a in rows]


@router.get("/{analysis_id}", response_model=AnalysisOut)
def get_analysis(analysis_id: str, customer: Customer = Depends(current_customer), db: Session = Depends(get_db)) -> AnalysisOut:
    analysis = owned_analysis(db, customer, analysis_id)
    check_timeout(db, analysis)
    return _out(analysis)


@router.get("/{analysis_id}/report")
def get_report(
    analysis_id: str,
    format: str = Query("json", pattern="^(json|html|markdown)$"),
    customer: Customer = Depends(current_customer),
    db: Session = Depends(get_db),
):
    analysis = owned_analysis(db, customer, analysis_id)
    if analysis.status != AnalysisStatus.completed or analysis.report is None:
        raise HTTPException(status.HTTP_409_CONFLICT, f"Report not available: analysis is '{analysis.status.value}'")
    if format == "html":
        return HTMLResponse(analysis.report_html)
    if format == "markdown":
        return PlainTextResponse(analysis.report_markdown, media_type="text/markdown")
    return JSONResponse(analysis.report)


@router.post("/{analysis_id}/deliver", response_model=DeliveryOut)
def deliver(analysis_id: str, customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    """Email the report FROM the caller's connected Gmail TO the analysis' recipient.

    Returns 200 with the delivery record whether Gmail accepted it (`sent`) or not (`failed`).
    A `failed` delivery never changes the analysis status.
    """
    analysis = owned_analysis(db, customer, analysis_id)
    try:
        delivery = deliver_report(db, customer, analysis)
    except DeliveryRejected as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, {"code": exc.code, "message": exc.message})
    return DeliveryOut.model_validate(delivery)


@router.get("/{analysis_id}/deliveries", response_model=list[DeliveryOut])
def list_deliveries(analysis_id: str, customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    analysis = owned_analysis(db, customer, analysis_id)
    rows = db.scalars(
        select(EmailDelivery)
        .where(EmailDelivery.analysis_id == analysis.id, EmailDelivery.customer_id == customer.id)
        .order_by(EmailDelivery.created_at)
    ).all()
    return [DeliveryOut.model_validate(d) for d in rows]
