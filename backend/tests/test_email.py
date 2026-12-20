from urllib.parse import parse_qs, urlparse

from app import db as app_db
from app.models import EmailConnection
from app.services import gmail
from tests.conftest import analysis_body, sample_report, signed_post


def connect(client, monkeypatch, customer, address, refresh_token):
    """Run the OAuth flow with Google's endpoints mocked."""
    start = client.post("/email-connection/google/start", headers=customer["headers"])
    assert start.status_code == 200
    q = parse_qs(urlparse(start.json()["authorization_url"]).query)
    assert "https://www.googleapis.com/auth/gmail.send" in q["scope"][0]
    assert q["access_type"] == ["offline"]
    monkeypatch.setattr(gmail, "exchange_code", lambda code: {"access_token": "ya29.x", "refresh_token": refresh_token, "scope": "openid email https://www.googleapis.com/auth/gmail.send"})
    monkeypatch.setattr(gmail, "fetch_email_address", lambda tok: address)
    r = client.get("/oauth/google/callback", params={"code": "abc", "state": q["state"][0]})
    assert r.status_code == 200, r.text
    return q["state"][0]


def completed_analysis(client, customer, recipient, company="Acme"):
    aid = client.post("/analyses", json=analysis_body(company=company, recipient=recipient), headers=customer["headers"]).json()["id"]
    signed_post(client, {"analysis_id": aid, "status": "completed", "report": sample_report(aid, names=(company, "Beta", "Gamma"))})
    return aid


def test_oauth_binds_connection_to_state_customer_and_encrypts(client, make_customer, monkeypatch):
    a = make_customer("Customer A")
    state = connect(client, monkeypatch, a, "customer.a@gmail.com", "1//refresh-A")
    me = client.get("/me", headers=a["headers"]).json()
    assert me["email_connection"]["email_address"] == "customer.a@gmail.com"
    assert "refresh" not in str(me)  # never exposed
    db = app_db.session_factory()
    stored = db.query(EmailConnection).one()
    assert stored.customer_id == a["id"]
    assert "1//refresh-A" not in stored.encrypted_refresh_token
    db.close()
    # State is single use.
    assert client.get("/oauth/google/callback", params={"code": "abc", "state": state}).status_code == 400


def test_oauth_state_tampering_rejected(client, make_customer):
    a = make_customer("Customer A")
    q = parse_qs(urlparse(client.post("/email-connection/google/start", headers=a["headers"]).json()["authorization_url"]).query)
    nonce, _, sig = q["state"][0].partition(".")
    assert client.get("/oauth/google/callback", params={"code": "x", "state": f"{nonce}.{'0' * len(sig)}"}).status_code == 400
    assert client.get("/oauth/google/callback", params={"code": "x", "state": "forged.sig"}).status_code == 400


def test_each_customer_sends_from_own_account_to_own_recipient(client, make_customer, monkeypatch):
    a, b = make_customer("Customer A"), make_customer("Customer B")
    connect(client, monkeypatch, a, "customer.a@gmail.com", "1//refresh-A")
    connect(client, monkeypatch, b, "customer.b@gmail.com", "1//refresh-B")
    aid = completed_analysis(client, a, "manager.a@example.com", company="Acme")
    bid = completed_analysis(client, b, "manager.b@example.com", company="Zeta")

    sent = []
    monkeypatch.setattr(gmail, "send_message", lambda token, msg: sent.append((token, msg["From"], msg["To"], msg["Subject"])) or {"id": f"gmail-{len(sent)}"})

    ra = client.post(f"/analyses/{aid}/deliver", headers=a["headers"]).json()
    rb = client.post(f"/analyses/{bid}/deliver", headers=b["headers"]).json()
    assert sent == [
        ("1//refresh-A", "customer.a@gmail.com", "manager.a@example.com", "Competitive analysis: Acme"),
        ("1//refresh-B", "customer.b@gmail.com", "manager.b@example.com", "Competitive analysis: Zeta"),
    ]
    assert ra["status"] == "sent" and ra["from_address"] == "customer.a@gmail.com" and ra["provider_message_id"] == "gmail-1"
    assert rb["status"] == "sent" and rb["from_address"] == "customer.b@gmail.com"
    # A cannot trigger delivery of B's analysis (which would use B's mailbox).
    assert client.post(f"/analyses/{bid}/deliver", headers=a["headers"]).status_code == 404
    assert len(sent) == 2


def test_gmail_auth_failure_is_reported_not_sent(client, make_customer, monkeypatch):
    a = make_customer("Customer A")
    connect(client, monkeypatch, a, "customer.a@gmail.com", "1//refresh-A")
    aid = completed_analysis(client, a, "manager.a@example.com")

    def revoked(token, msg):
        raise gmail.GmailAuthError("Gmail authorization is no longer valid; reconnect the account", {"status_code": 400, "error": "invalid_grant"})

    monkeypatch.setattr(gmail, "send_message", revoked)
    d = client.post(f"/analyses/{aid}/deliver", headers=a["headers"]).json()
    assert d["status"] == "failed" and d["provider_message_id"] is None
    assert d["error"]["code"] == "email_authorization_failed"
    status = client.get(f"/analyses/{aid}", headers=a["headers"]).json()
    assert status["status"] == "completed"  # analysis outcome is independent of delivery
    assert status["delivery"]["status"] == "failed"
    assert client.get("/email-connection", headers=a["headers"]).json()["status"] == "needs_reconnect"
    # Further sends are refused until the customer reconnects.
    assert client.post(f"/analyses/{aid}/deliver", headers=a["headers"]).status_code == 409


def test_delivery_preconditions(client, make_customer, monkeypatch):
    a = make_customer("Customer A")
    aid = completed_analysis(client, a, "customer.a@gmail.com")
    r = client.post(f"/analyses/{aid}/deliver", headers=a["headers"])
    assert r.status_code == 409 and r.json()["detail"]["code"] == "no_email_connection"
    connect(client, monkeypatch, a, "customer.a@gmail.com", "1//refresh-A")
    r = client.post(f"/analyses/{aid}/deliver", headers=a["headers"])
    assert r.status_code == 409 and r.json()["detail"]["code"] == "recipient_is_sender"
    # New analyses reject recipient == connected sender up front.
    assert client.post("/analyses", json=analysis_body(recipient="customer.a@gmail.com"), headers=a["headers"]).status_code == 422
    running = client.post("/analyses", json=analysis_body(recipient="m@example.com"), headers=a["headers"]).json()["id"]
    r = client.post(f"/analyses/{running}/deliver", headers=a["headers"])
    assert r.status_code == 409 and r.json()["detail"]["code"] == "analysis_not_completed"
