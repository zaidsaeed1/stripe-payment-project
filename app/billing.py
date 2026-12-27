"""Subscription lifecycle and payments. Callers own the transaction."""
import os, uuid
import stripe
from dateutil.relativedelta import relativedelta
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from . import tax
from .db import Customer, Invoice, Payment, Subscription, WebhookEvent, now

# Prices in cents. "inclusive" = the listed price already contains tax.
INCLUSIVE = os.getenv("PRICES_INCLUDE_TAX", "false").lower() == "true"
PLANS = {"free": {"monthly": 0, "annual": 0},
         "basic": {"monthly": 1000, "annual": 10000},
         "pro": {"monthly": 3000, "annual": 30000}}
MONTHS = {"monthly": 1, "annual": 12}

class BillingError(Exception):
    def __init__(self, msg, code=422):
        super().__init__(msg); self.code = code

def stripe_key():
    key = os.getenv("STRIPE_SECRET_KEY", "")
    if key and not key.startswith(("sk_test_", "rk_test_", "rkcs_test_")):
        raise BillingError("Only Stripe TEST keys are allowed", 500)
    return key

def save_customer(db, data, customer=None):
    data = {k: (v or "").strip() for k, v in data.items()}
    data["country"], data["state"] = data["country"].upper(), data.get("state", "").upper()
    data["tax_id"] = data.get("tax_id", "").upper().replace(" ", "")
    if data.get("type") not in ("individual", "business"):
        raise BillingError("type must be individual or business")
    if not all(data.get(k) for k in ("name", "email", "line1", "city", "postal_code")):
        raise BillingError("Name, email and full billing address are required")
    try:
        key = tax.jurisdiction(data["country"], data["state"])
    except ValueError as e:
        raise BillingError(str(e))
    if data["tax_id"] and (data["type"] != "business" or not tax.valid_tax_id(key, data["tax_id"])):
        raise BillingError("Tax ID is only for businesses and must match the country's format")
    q = select(Customer).where(Customer.email == data["email"])
    other = db.scalar(q)
    if other and (not customer or other.id != customer.id):
        raise BillingError("Email already registered", 409)
    if customer is None:
        customer = Customer(**data); db.add(customer); db.flush()
        db.add(Subscription(customer_id=customer.id))
    else:
        if (customer.tax_id, customer.country, customer.state, customer.type) != (
                data["tax_id"], data["country"], data["state"], data["type"]):
            customer.tax_id_verified, customer.exemption_ref = False, ""
        for k, v in data.items():
            setattr(customer, k, v)
    db.flush()
    return customer

def get_sub(db, cid):
    return db.scalar(select(Subscription).where(Subscription.customer_id == cid))

def open_invoice(db, cid):
    return db.scalar(select(Invoice).where(Invoice.customer_id == cid, Invoice.status == "open"))

def make_invoice(db, c, plan, interval, amount, reason, key=None, at=None):
    at = at or now()
    result = tax.calculate(amount, country=c.country, state=c.state, business=c.type == "business",
                           tax_id_verified=c.tax_id_verified, exempt=bool(c.exemption_ref),
                           inclusive=INCLUSIVE, on=at.date())
    snapshot = {f: getattr(c, f) for f in ("name", "email", "type", "line1", "city",
                "postal_code", "country", "state", "tax_id", "exemption_ref")}
    label = f"{plan.title()} plan, {interval} ({reason}{', prorated' if reason in ('upgrade', 'cycle') else ''})"
    inv = Invoice(customer_id=c.id, plan=plan, interval=interval, reason=reason,
                  net=result["net"], tax=result["tax"], total=result["total"], created_at=at,
                  idempotency_key=key, detail={"customer": snapshot, "tax": result, "description": label})
    db.add(inv); db.flush()
    return inv

def rank(plan, interval):
    return (list(PLANS).index(plan), MONTHS[interval])

def change_plan(db, cid, plan, interval, key=None, at=None):
    """Returns an invoice if payment is needed, else None (applied or scheduled)."""
    at = at or now()
    if plan not in PLANS or interval not in MONTHS:
        raise BillingError("Unknown plan or interval")
    # Row lock serialises concurrent requests on PostgreSQL
    c = db.scalar(select(Customer).where(Customer.id == cid).with_for_update())
    if not c:
        raise BillingError("Customer not found", 404)
    key = f"{cid}:{key}" if key else None
    if key and (prior := db.scalar(select(Invoice).where(Invoice.idempotency_key == key))):
        if (prior.plan, prior.interval) != (plan, interval):
            raise BillingError("Idempotency key reused with different parameters", 409)
        return prior
    if open_invoice(db, cid):
        raise BillingError("Pay or cancel the open invoice first", 409)
    s = get_sub(db, cid)
    s.pending_plan = s.pending_interval = None
    s.cancel_at_period_end = False
    if s.plan == "free":
        if plan == "free":
            s.status, s.interval = "active", interval
            return None
        return make_invoice(db, c, plan, interval, PLANS[plan][interval], "new", key, at)
    if (plan, interval) == (s.plan, s.interval):
        return None
    if plan != "free" and rank(plan, interval) > rank(s.plan, s.interval):
        total = (s.period_end - s.period_start).total_seconds()
        left = max(0, (s.period_end - at).total_seconds())
        frac = tax.Decimal(int(left)) / tax.Decimal(int(total))
        same = interval == s.interval
        if same:
            charge = tax.rnd((PLANS[plan][interval] - PLANS[s.plan][interval]) * frac)
        else:
            charge = PLANS[plan][interval] - tax.rnd(PLANS[s.plan][s.interval] * frac)
        if charge >= 50:  # Stripe's USD minimum
            return make_invoice(db, c, plan, interval, charge, "upgrade" if same else "cycle", key, at)
    s.pending_plan, s.pending_interval = plan, interval  # downgrade: at period end
    return None

def void_open(db, cid):
    inv = open_invoice(db, cid)
    if inv:
        inv.status = "void"
        if inv.stripe_session_id and stripe_key():
            try:
                stripe.checkout.Session.expire(inv.stripe_session_id, api_key=stripe_key())
            except stripe.StripeError:
                pass  # a late payment is flagged needs_refund by the webhook

def cancel(db, cid, immediately=False):
    s = get_sub(db, cid)
    if not s:
        raise BillingError("Customer not found", 404)
    immediately = immediately or s.status == "past_due" or s.plan == "free"
    void_open(db, cid)
    if immediately:
        s.plan, s.status, s.period_end = "free", "canceled", None
        s.cancel_at_period_end, s.pending_plan, s.pending_interval = False, None, None
    else:
        s.cancel_at_period_end = True
    return s

def run_renewals(db, at=None):
    at, made = at or now(), 0
    q = select(Subscription).where(Subscription.plan != "free", Subscription.period_end <= at)
    for s in db.scalars(q.with_for_update()).all():
        if open_invoice(db, s.customer_id):
            continue
        if s.cancel_at_period_end:
            cancel(db, s.customer_id, True)
            continue
        plan, interval = s.pending_plan or s.plan, s.pending_interval or s.interval
        if plan == "free":
            s.plan, s.period_end, s.pending_plan, s.pending_interval = "free", None, None, None
            continue
        c = db.get(Customer, s.customer_id)
        make_invoice(db, c, plan, interval, PLANS[plan][interval], "renewal", at=at)
        s.status = "past_due"  # until the renewal is paid
        made += 1
    return made

def mark_paid(db, inv):
    inv.status, inv.paid_at = "paid", now()
    s = get_sub(db, inv.customer_id)
    if inv.reason != "upgrade":
        start = s.period_end if inv.reason == "renewal" else inv.paid_at
        if inv.reason != "renewal" or inv.interval != s.interval:
            s.anchor = start
        # Count from the anchor so that Jan 31 -> Feb 28 -> Mar 31 does not drift
        step, n = MONTHS[inv.interval], 1
        while s.anchor + relativedelta(months=step * n) <= start:
            n += 1
        s.period_start, s.period_end = start, s.anchor + relativedelta(months=step * n)
    s.plan, s.interval, s.status = inv.plan, inv.interval, "active"
    s.pending_plan = s.pending_interval = None

def checkout_url(db, inv):
    if inv.status != "open":
        raise BillingError("Invoice is not open", 409)
    back = f"{os.getenv('BASE_URL', 'http://localhost:8000')}/customers/{inv.customer_id}"
    key = stripe_key()
    if not key:
        return back  # simulator buttons are on the customer page
    old = inv.stripe_session_id
    if old:
        session = stripe.checkout.Session.retrieve(old, api_key=key)
        if session.status == "open":
            return session.url
        if session.status == "complete":
            return back  # waiting for the webhook
    meta = {"invoice_id": str(inv.id)}
    session = stripe.checkout.Session.create(
        api_key=key, mode="payment", success_url=back, cancel_url=back, metadata=meta,
        payment_intent_data={"metadata": meta}, customer_email=inv.detail["customer"]["email"],
        line_items=[{"quantity": 1, "price_data": {"currency": inv.currency, "unit_amount": inv.total,
                     "product_data": {"name": inv.detail["description"]}}}],
        idempotency_key=f"invoice-{uuid.uuid5(uuid.NAMESPACE_URL, back)}-{inv.id}-{inv.created_at.timestamp()}-{old}")
    inv.stripe_session_id = session.id
    return session.url

def handle_event(db, event):
    """Idempotent: the event id is inserted in the same transaction as its effects."""
    try:
        with db.begin_nested():
            db.add(WebhookEvent(id=event["id"], type=event["type"]))
    except IntegrityError:
        return "duplicate"
    kind, obj = event["type"], event["data"]["object"]
    inv_id = (obj.get("metadata") or {}).get("invoice_id")
    inv = db.scalar(select(Invoice).where(Invoice.id == int(inv_id)).with_for_update()) if inv_id else None
    if not inv:
        return "ignored"
    paid = kind == "checkout.session.async_payment_succeeded" or (
        kind == "checkout.session.completed" and obj.get("payment_status") == "paid")
    if paid:
        ref = obj.get("payment_intent") or obj["id"]
        if db.scalar(select(Payment).where(Payment.provider_ref == ref)):
            return "duplicate"
        amount = obj.get("amount_total")
        good = inv.status == "open" and amount == inv.total and obj.get("currency") == inv.currency
        db.add(Payment(invoice_id=inv.id, provider_ref=ref, amount=amount,
                       status="succeeded" if good else "needs_refund"))
        if not good:
            return "needs_refund"
        mark_paid(db, inv)
    elif kind in ("payment_intent.payment_failed", "checkout.session.async_payment_failed"):
        reason = (obj.get("last_payment_error") or {}).get("message", "Payment failed")
        db.add(Payment(invoice_id=inv.id, provider_ref=event["id"], amount=inv.total,
                       status="failed", reason=reason))
    else:
        return "ignored"
    return "processed"

def simulate(db, inv, success):
    if stripe_key():
        raise BillingError("Simulator is disabled when Stripe is configured", 403)
    obj = {"id": f"sim_{uuid.uuid4().hex}", "metadata": {"invoice_id": str(inv.id)},
           "payment_status": "paid", "amount_total": inv.total, "currency": inv.currency,
           "last_payment_error": {"message": "Simulated card decline"}}
    return handle_event(db, {"id": f"evt_{uuid.uuid4().hex}", "data": {"object": obj},
                             "type": "checkout.session.completed" if success else "payment_intent.payment_failed"})
