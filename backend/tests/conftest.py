import json
import os
import time

import pytest
from cryptography.fernet import Fernet

os.environ.update(
    {
        "DATABASE_URL": "sqlite+pysqlite:///:memory:",
        "TOKEN_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "OAUTH_STATE_SECRET": "s" * 40,
        "N8N_WEBHOOK_SECRET": "w" * 40,
        "N8N_CALLBACK_SECRET": "c" * 40,
        "N8N_WEBHOOK_URL": "http://n8n.test/webhook/competitive-analysis",
        "GOOGLE_CLIENT_ID": "test-client-id",
        "GOOGLE_CLIENT_SECRET": "test-client-secret",
        "WATCHDOG_INTERVAL_SECONDS": "3600",
    }
)

from fastapi.testclient import TestClient  # noqa: E402

from app import db as app_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Customer  # noqa: E402
from app.security import callback_signature, generate_api_key, hash_api_key  # noqa: E402
from app.services import n8n  # noqa: E402


@pytest.fixture
def client(monkeypatch):
    triggered = []

    def fake_trigger(analysis):
        triggered.append(n8n.build_payload(analysis))
        return n8n.TriggerResult(execution_id=f"exec-{len(triggered)}")

    monkeypatch.setattr(n8n, "trigger_workflow", fake_trigger)
    with TestClient(app) as c:
        c.triggered = triggered
        yield c
    app_db.Base.metadata.drop_all(app_db.get_engine())


@pytest.fixture
def make_customer(client):
    def _make(name: str) -> dict:
        key = generate_api_key()
        db = app_db.session_factory()
        cust = Customer(name=name, api_key_hash=hash_api_key(key), api_key_prefix=key[:8])
        db.add(cust)
        db.commit()
        db.close()
        return {"id": cust.id, "key": key, "headers": {"Authorization": f"Bearer {key}"}}

    return _make


def analysis_body(company="Acme", competitors=("Beta", "Gamma"), recipient="manager@example.com") -> dict:
    return {
        "company": {"name": company, "website": f"https://{company.lower()}.example.com", "description": "test"},
        "competitors": [{"name": c, "website": f"https://{c.lower()}.example.com"} for c in competitors],
        "priorities": ["pricing", "features"],
        "recipient_email": recipient,
    }


def signed_post(client, payload: dict, secret: str = "c" * 40, ts: int | None = None):
    body = json.dumps(payload).encode()
    ts_s = str(ts if ts is not None else int(time.time()))
    return client.post(
        "/internal/n8n/callback",
        content=body,
        headers={
            "content-type": "application/json",
            "x-callback-timestamp": ts_s,
            "x-callback-signature": callback_signature(secret, ts_s, body),
        },
    )


def sample_report(analysis_id: str, names=("Acme", "Beta", "Gamma")) -> dict:
    urls = [f"https://{n.lower()}.example.com/" for n in names]
    dims = {
        "pricing": {"status": "available", "claims": [{"text": "Has a free tier", "sources": [urls[0]]}]},
        "key_features": {"status": "unavailable", "claims": []},
    }
    profiles = [
        {
            "name": n,
            "role": "subject" if i == 0 else "competitor",
            "website": urls[i],
            "summary": {"text": f"{n} sells widgets.", "sources": [urls[i]], "type": "fact"},
            "dimensions": dims,
        }
        for i, n in enumerate(names)
    ]
    item = {"text": "Point", "sources": [urls[1]], "type": "interpretation"}
    return {
        "schema_version": "1.0",
        "analysis_id": analysis_id,
        "generated_at": "2026-12-18T00:00:00Z",
        "model": "test-model",
        "subject": {"name": names[0], "website": urls[0]},
        "competitors": [{"name": names[1], "website": urls[1]}, {"name": names[2], "website": urls[2]}],
        "executive_summary": {"text": "Summary", "sources": [urls[0]], "type": "interpretation"},
        "profiles": profiles,
        "comparison_table": [
            {
                "dimension": "pricing",
                "label": "Pricing",
                "cells": [{"company": n, "status": "available", "summary": "Free tier", "sources": [urls[0]]} for n in names],
            },
            {
                "dimension": "key_features",
                "label": "Key features",
                "cells": [{"company": n, "status": "unavailable", "summary": "", "sources": []} for n in names],
            },
        ],
        "similarities": [item],
        "differences": [item],
        "key_differentiators": [{"company": names[1], **item}],
        "strengths_weaknesses": [{"company": n, "strengths": [item], "weaknesses": [item]} for n in names],
        "market_gaps": [item],
        "opportunities": [item],
        "threats": [item],
        "recommendations": [
            {"priority": 2, "title": "Second", "rationale": "r", "expected_impact": "e", "sources": []},
            {"priority": 1, "title": "First", "rationale": "r", "expected_impact": "e", "sources": [urls[0]]},
        ],
        "sources": [{"id": f"S{i+1}", "company": n, "url": urls[i], "title": n, "fetched_at": "2026-12-18"} for i, n in enumerate(names)],
        "research_log": [],
        "limitations": ["test limitation"],
        "validation": {"claims_kept": 3, "claims_dropped_unsupported": 1, "interpretation_refs_dropped": 0},
    }
