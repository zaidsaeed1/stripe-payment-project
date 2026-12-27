import hashlib, hmac, json, time, uuid
from datetime import date, timedelta
import pytest
from fastapi.testclient import TestClient
from app import billing, tax
from app.db import Session, now
from app.main import app

api = TestClient(app)
AUTH = ("admin", "admin123")
D = date(2026, 12, 1)

@pytest.mark.parametrize("amount,kw,net,taxed,treatment", [
    (1000, dict(country="IE"), 1000, 230, "standard"),
    (1000, dict(country="DE"), 1000, 190, "standard"),
    (1000, dict(country="GB"), 1000, 200, "standard"),
    (1000, dict(country="DE", business=True, tax_id_verified=True), 1000, 0, "reverse_charge"),
    (1000, dict(country="DE", business=True), 1000, 190, "standard"),  # unverified ID
    (1000, dict(country="IE", business=True, tax_id_verified=True), 1000, 230, "standard"),  # domestic
    (1000, dict(country="FR", exempt=True), 1000, 0, "exempt"),
    (1190, dict(country="DE", inclusive=True), 1000, 190, "standard"),
    (1000, dict(country="DE", inclusive=True), 840, 160, "standard"),
    (1190, dict(country="DE", inclusive=True, business=True, tax_id_verified=True), 1000, 0, "reverse_charge"),
    (1000, dict(country="US", state="TX"), 1000, 50, "standard"),  # 6.25% of 80%
    (1000, dict(country="US", state="NY"), 1000, 40, "standard"),
    (1000, dict(country="US", state="CA"), 1000, 0, "not_taxable"),
    (1000, dict(country="US", state="CA", on=date(2027, 1, 1)), 1000, 73, "standard"),  # 72.5 rounds up
    (10, dict(country="AE"), 10, 1, "standard"),  # half-up: 0.5 cent
])
def test_tax(amount, kw, net, taxed, treatment):
    r = tax.calculate(amount, **{"on": D, **kw})
    assert (r["net"], r["tax"], r["treatment"]) == (net, taxed, treatment)
    assert r["total"] == r["net"] + r["tax"]

def test_india_split_keeps_every_cent():
    r = tax.calculate(1025, country="IN", state="MH", seller_country="IN", seller_state="MH", on=D)
    assert [l["name"] for l in r["lines"]] == ["CGST", "SGST"]
    assert sum(l["amount"] for l in r["lines"]) == r["tax"] == 185
    other = tax.calculate(1000, country="IN", state="KA", seller_country="IN", seller_state="MH", on=D)
    assert other["lines"][0]["name"] == "IGST"

def test_unsupported_jurisdiction_fails_closed():
    with pytest.raises(ValueError):
        tax.calculate(1000, country="US", state="ZZ")

def customer(**kw):
    body = dict(name="A", email=f"{uuid.uuid4().hex}@x.com", line1="1 St", city="Dublin",
                postal_code="D01", country="IE", **{})
    body.update(kw)
    r = api.post("/api/customers", json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]

def subscribe(cid, plan, interval="monthly", key=None):
    return api.post(f"/api/customers/{cid}/subscription", json={"plan": plan, "interval": interval},
                    headers={"Idempotency-Key": key} if key else {})

def pay(invoice, ok=True):
    return api.post(f"/api/invoices/{invoice['id']}/simulate?success={ok}").json()["result"]

def state(cid):
    return api.get(f"/api/customers/{cid}").json()["subscription"]

def test_lifecycle():
    cid = customer()
    inv = subscribe(cid, "basic").json()["invoice"]
    assert inv["total"] == 1230 and state(cid)["plan"] == "free"
    pay(inv)
    assert state(cid)["plan"] == "basic"
    up = subscribe(cid, "pro").json()["invoice"]
    assert 1990 <= up["net"] <= 2000  # prorated difference
    pay(up)
    assert subscribe(cid, "basic").json()["invoice"] is None
    assert state(cid)["pending_plan"] == "basic"
    with Session() as db, db.begin():
        billing.run_renewals(db, now() + timedelta(days=32))
    renewal = api.get(f"/api/customers/{cid}").json()["invoices"][-1]
    assert renewal["net"] == 1000 and state(cid)["status"] == "past_due"
    pay(renewal)
    assert state(cid)["plan"] == "basic"
    api.delete(f"/api/customers/{cid}/subscription")
    assert state(cid)["cancel_at_period_end"]
    api.delete(f"/api/customers/{cid}/subscription?immediately=true")
    assert state(cid)["status"] == "canceled"

def test_duplicates_and_failures():
    cid = customer()
    a, b = (subscribe(cid, "basic", key="k1").json()["invoice"] for _ in range(2))
    assert a["id"] == b["id"]
    assert subscribe(cid, "pro").status_code == 409
    pay(a, ok=False)
    assert state(cid)["plan"] == "free"
    data = api.get("/api/admin/dashboard", auth=AUTH).json()
    assert data["failed_payments"]
    pay(a)
    assert pay(a) == "needs_refund"  # second charge is flagged, not applied

def signed(event, secret="whsec_test"):
    body, t = json.dumps(event), int(time.time())
    sig = hmac.new(secret.encode(), f"{t}.{body}".encode(), hashlib.sha256).hexdigest()
    return api.post("/api/webhooks/stripe", content=body, headers={"stripe-signature": f"t={t},v1={sig}"})

def test_webhook_signature_and_idempotency():
    cid = customer()
    inv = subscribe(cid, "basic").json()["invoice"]
    event = {"id": "evt_1", "object": "event", "type": "checkout.session.completed", "data": {"object": {
        "id": "cs_1", "payment_intent": "pi_1", "payment_status": "paid", "amount_total": inv["total"],
        "currency": "usd", "metadata": {"invoice_id": str(inv["id"])}}}}
    assert signed(event, "wrong").status_code == 400
    assert signed(event).json()["result"] == "processed"
    assert signed(event).json()["result"] == "duplicate"

def test_validation_verification_pdf_and_pages():
    bad = dict(name="B", email="b@x.com", type="business", line1="1", city="B", postal_code="1",
               country="DE", tax_id="123")
    assert api.post("/api/customers", json=bad).status_code == 422
    cid = customer(type="business", country="DE", tax_id="DE123456789")
    assert api.put(f"/api/admin/customers/{cid}/verification", json={}).status_code == 401
    api.put(f"/api/admin/customers/{cid}/verification", json={"tax_id_verified": True}, auth=AUTH)
    inv = subscribe(cid, "pro", "annual").json()["invoice"]
    assert inv["tax"] == 0 and inv["total"] == 30000
    assert api.get(f"/api/invoices/{inv['id']}/pdf").content.startswith(b"%PDF")
    for url in ("/", f"/customers/{cid}"):
        assert api.get(url).status_code == 200
    assert api.get("/admin", auth=AUTH).status_code == 200
