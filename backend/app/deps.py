from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Analysis, Customer
from app.security import hash_api_key

_bearer = HTTPBearer(auto_error=False, description="Per-customer API key: `Authorization: Bearer cak_...`")


def current_customer(
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: Session = Depends(get_db),
) -> Customer:
    """Resolve the customer from the API key. This is the only source of customer identity."""
    if creds is None or not creds.credentials:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing API key", headers={"WWW-Authenticate": "Bearer"})
    customer = db.scalar(select(Customer).where(Customer.api_key_hash == hash_api_key(creds.credentials)))
    if customer is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid API key", headers={"WWW-Authenticate": "Bearer"})
    return customer


def owned_analysis(db: Session, customer: Customer, analysis_id: str) -> Analysis:
    """Fetch an analysis only if it belongs to the caller. Otherwise 404 (no existence leak)."""
    analysis = db.scalar(
        select(Analysis).where(Analysis.id == analysis_id, Analysis.customer_id == customer.id)
    )
    if analysis is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Analysis not found")
    return analysis
