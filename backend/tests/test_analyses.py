import time

from app import db as app_db
from app.models import Analysis
from app.services import n8n
from tests.conftest import analysis_body, sample_report, signed_post


def test_requires_api_key(client):
    assert client.get("/analyses").status_code == 401
    assert client.get("/analyses", headers={"Authorization": "Bearer cak_wrong"}).status_code == 401


def test_create_runs_workflow_with_minimal_payload(client, make_customer):
    a = make_customer("Customer A")
    r = client.post("/analyses", json=analysis_body(), headers=a["headers"])
    assert r.status_code == 202, r.text
    aid = r.json()["id"]
    # n8n receives research inputs only: no customer id, recipient or credentials.
    assert client.triggered == [
        {
            "analysis_id": aid,
            "company": {"name": "Acme", "website": "https://acme.example.com/", "description": "test"},
            "competitors": [
                {"name": "Beta", "website": "https://beta.example.com/"},
                {"name": "Gamma", "website": "https://gamma.example.com/"},
            ],
            "priorities": ["pricing", "features"],
        }
    ]
    status = client.get(f"/analyses/{aid}", headers=a["headers"]).json()
    assert status["status"] == "running"
    assert status["delivery"] is None


def test_body_cannot_choose_customer_or_sender(client, make_customer):
    a = make_customer("Customer A")
    for extra in ({"customer_id": "someone-else"}, {"sender_email": "x@gmail.com"}):
        r = client.post("/analyses", json=analysis_body() | extra, headers=a["headers"])
        assert r.status_code == 422


def test_validation(client, make_customer):
    a = make_customer("Customer A")
    h = a["headers"]
    one_competitor = analysis_body()
    one_competitor["competitors"] = one_competitor["competitors"][:1]
    assert client.post("/analyses", json=one_competitor, headers=h).status_code == 422
    private = analysis_body()
    private["company"]["website"] = "http://127.0.0.1:8000/admin"
    assert client.post("/analyses", json=private, headers=h).status_code == 422
    local = analysis_body()
    local["competitors"][0]["website"] = "http://n8n:5678/"
    assert client.post("/analyses", json=local, headers=h).status_code == 422
    assert client.post("/analyses", json=analysis_body(recipient="not-an-email"), headers=h).status_code == 422
    assert client.post("/analyses", json=analysis_body(competitors=("Acme", "Gamma")), headers=h).status_code == 422


def test_customer_isolation(client, make_customer):
    a, b = make_customer("Customer A"), make_customer("Customer B")
    aid = client.post("/analyses", json=analysis_body(), headers=a["headers"]).json()["id"]
    assert signed_post(client, {"analysis_id": aid, "execution_id": "exec-1", "status": "completed", "report": sample_report(aid)}).status_code == 200

    assert client.get(f"/analyses/{aid}", headers=a["headers"]).status_code == 200
    # B cannot see, read, or email A's analysis, and cannot learn that it exists.
    assert client.get(f"/analyses/{aid}", headers=b["headers"]).status_code == 404
    assert client.get(f"/analyses/{aid}/report", headers=b["headers"]).status_code == 404
    assert client.post(f"/analyses/{aid}/deliver", headers=b["headers"]).status_code == 404
    assert client.get(f"/analyses/{aid}/deliveries", headers=b["headers"]).status_code == 404
    assert client.get("/analyses", headers=b["headers"]).json() == []
    assert [x["id"] for x in client.get("/analyses", headers=a["headers"]).json()] == [aid]


def test_completed_callback_stores_and_renders_report(client, make_customer):
    a = make_customer("Customer A")
    aid = client.post("/analyses", json=analysis_body(), headers=a["headers"]).json()["id"]
    r = signed_post(client, {"analysis_id": aid, "execution_id": "exec-1", "status": "completed", "report": sample_report(aid)})
    assert r.json() == {"accepted": True, "status": "completed"}
    status = client.get(f"/analyses/{aid}", headers=a["headers"]).json()
    assert status["status"] == "completed" and status["report_available"]
    report = client.get(f"/analyses/{aid}/report", headers=a["headers"]).json()
    assert [x["priority"] for x in report["recommendations"]] == [1, 2]
    html = client.get(f"/analyses/{aid}/report?format=html", headers=a["headers"]).text
    assert "Not publicly available" in html and "AI interpretation" in html and "https://acme.example.com/" in html
    md = client.get(f"/analyses/{aid}/report?format=markdown", headers=a["headers"]).text
    assert md.startswith("# Competitive analysis: Acme")


def test_callback_signature_required(client, make_customer):
    a = make_customer("Customer A")
    aid = client.post("/analyses", json=analysis_body(), headers=a["headers"]).json()["id"]
    payload = {"analysis_id": aid, "status": "completed", "report": sample_report(aid)}
    assert client.post("/internal/n8n/callback", json=payload).status_code == 401
    assert signed_post(client, payload, secret="x" * 40).status_code == 401
    assert signed_post(client, payload, ts=int(time.time()) - 3600).status_code == 401  # replay window
    assert client.get(f"/analyses/{aid}", headers=a["headers"]).json()["status"] == "running"


def test_report_for_other_analysis_rejected(client, make_customer):
    a = make_customer("Customer A")
    aid = client.post("/analyses", json=analysis_body(), headers=a["headers"]).json()["id"]
    signed_post(client, {"analysis_id": aid, "status": "completed", "report": sample_report("other-id")})
    status = client.get(f"/analyses/{aid}", headers=a["headers"]).json()
    assert status["status"] == "failed" and status["error"]["code"] == "invalid_report"


def test_malformed_report_fails_analysis(client, make_customer):
    a = make_customer("Customer A")
    aid = client.post("/analyses", json=analysis_body(), headers=a["headers"]).json()["id"]
    bad = sample_report(aid)
    bad["profiles"][0]["dimensions"]["pricing"]["claims"][0]["sources"] = []  # fact without a source
    signed_post(client, {"analysis_id": aid, "status": "completed", "report": bad})
    status = client.get(f"/analyses/{aid}", headers=a["headers"]).json()
    assert status["status"] == "failed" and status["error"]["code"] == "invalid_report"


def test_failure_callback_by_execution_id_and_terminal_state(client, make_customer):
    a = make_customer("Customer A")
    aid = client.post("/analyses", json=analysis_body(), headers=a["headers"]).json()["id"]
    r = signed_post(client, {"execution_id": "exec-1", "status": "failed", "error": {"message": "Anthropic API returned HTTP 529", "node": "Claude: extract facts"}})
    assert r.json()["status"] == "failed"
    status = client.get(f"/analyses/{aid}", headers=a["headers"]).json()
    assert status["status"] == "failed"
    assert status["error"]["code"] == "workflow_failed"
    assert status["error"]["detail"]["node"] == "Claude: extract facts"
    # A late "completed" callback cannot resurrect a failed analysis.
    late = signed_post(client, {"analysis_id": aid, "status": "completed", "report": sample_report(aid)})
    assert late.json()["accepted"] is False
    assert client.get(f"/analyses/{aid}", headers=a["headers"]).json()["status"] == "failed"


def test_n8n_unreachable_marks_failed(client, make_customer, monkeypatch):
    def boom(analysis):
        raise n8n.WorkflowTriggerError("n8n is unreachable: ConnectError")

    monkeypatch.setattr(n8n, "trigger_workflow", boom)
    a = make_customer("Customer A")
    aid = client.post("/analyses", json=analysis_body(), headers=a["headers"]).json()["id"]
    status = client.get(f"/analyses/{aid}", headers=a["headers"]).json()
    assert status["status"] == "failed"
    assert status["error"] == {"code": "workflow_trigger_failed", "message": "n8n is unreachable: ConnectError", "detail": {}}


def test_watchdog_times_out_stuck_analysis(client, make_customer):
    from datetime import timedelta

    from app.models import utcnow

    a = make_customer("Customer A")
    aid = client.post("/analyses", json=analysis_body(), headers=a["headers"]).json()["id"]
    db = app_db.session_factory()
    db.get(Analysis, aid).created_at = utcnow() - timedelta(hours=1)
    db.commit()
    db.close()
    status = client.get(f"/analyses/{aid}", headers=a["headers"]).json()
    assert status["status"] == "failed" and status["error"]["code"] == "workflow_timeout"
