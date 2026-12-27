import json, os, secrets
from urllib.parse import urlparse
import stripe
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel
from sqlalchemy import func, select
from . import billing, tax
from .billing import BillingError
from .db import Base, Customer, Invoice, Payment, Session, Subscription, engine
from .pdf import invoice_pdf

Base.metadata.create_all(engine)
app = FastAPI(title="SaaS Subscription Billing & Tax API")

def get_db():
    with Session() as db, db.begin():
        yield db

def admin(cred: HTTPBasicCredentials = Depends(HTTPBasic())):
    if not secrets.compare_digest(cred.password.encode(), os.getenv("ADMIN_PASSWORD", "admin123").encode()):
        raise HTTPException(401, "Wrong password", {"WWW-Authenticate": "Basic"})

@app.exception_handler(BillingError)
def on_billing_error(request, exc):
    return JSONResponse({"detail": str(exc)}, exc.code)

@app.exception_handler(ValueError)
def on_value_error(request, exc):
    return JSONResponse({"detail": str(exc)}, 422)

@app.exception_handler(stripe.StripeError)
def on_stripe_error(request, exc):
    return JSONResponse({"detail": f"Stripe error: {exc.user_message or type(exc).__name__}"}, 502)

@app.middleware("http")
async def same_origin(request: Request, call_next):  # basic CSRF guard for the web forms
    origin = request.headers.get("origin")
    if request.method not in ("GET", "HEAD") and origin and urlparse(origin).netloc != request.headers.get("host"):
        return JSONResponse({"detail": "Cross-origin request blocked"}, 403)
    return await call_next(request)

def row(o):
    return {c.name: getattr(o, c.name) for c in o.__table__.columns}

class CustomerIn(BaseModel):
    name: str
    email: str
    type: str = "individual"
    line1: str
    city: str
    postal_code: str
    country: str
    state: str = ""
    tax_id: str = ""

class PlanIn(BaseModel):
    plan: str
    interval: str = "monthly"

class VerifyIn(BaseModel):
    tax_id_verified: bool = False
    exemption_ref: str = ""

class QuoteIn(BaseModel):
    amount: int
    country: str
    state: str = ""
    business: bool = False
    tax_id_verified: bool = False
    exempt: bool = False
    inclusive: bool = False

def find(db, model, pk):
    obj = db.get(model, pk)
    if not obj:
        raise HTTPException(404, "Not found")
    return obj

@app.post("/api/tax/quote")
def quote(body: QuoteIn):
    if body.amount < 0:
        raise HTTPException(422, "amount must be >= 0 (cents)")
    return tax.calculate(**body.model_dump())

@app.post("/api/customers", status_code=201)
def create_customer(body: CustomerIn, db=Depends(get_db, scope="function")):
    return row(billing.save_customer(db, body.model_dump()))

@app.put("/api/customers/{cid}")
def update_customer(cid: int, body: CustomerIn, db=Depends(get_db, scope="function")):
    return row(billing.save_customer(db, body.model_dump(), find(db, Customer, cid)))

@app.get("/api/customers/{cid}")
def read_customer(cid: int, db=Depends(get_db, scope="function")):
    invoices = db.scalars(select(Invoice).where(Invoice.customer_id == cid)).all()
    return {"customer": row(find(db, Customer, cid)), "subscription": row(billing.get_sub(db, cid)),
            "invoices": [row(i) for i in invoices]}

@app.post("/api/customers/{cid}/subscription")
def change(cid: int, body: PlanIn, idempotency_key: str | None = Header(None), db=Depends(get_db, scope="function")):
    inv = billing.change_plan(db, cid, body.plan, body.interval, idempotency_key)
    return {"subscription": row(billing.get_sub(db, cid)), "invoice": row(inv) if inv else None}

@app.delete("/api/customers/{cid}/subscription")
def cancel(cid: int, immediately: bool = False, db=Depends(get_db, scope="function")):
    return row(billing.cancel(db, cid, immediately))

@app.post("/api/invoices/{iid}/pay")
def pay(iid: int, db=Depends(get_db, scope="function")):
    return {"url": billing.checkout_url(db, find(db, Invoice, iid))}

@app.post("/api/invoices/{iid}/simulate")
def sim(iid: int, success: bool = True, db=Depends(get_db, scope="function")):
    return {"result": billing.simulate(db, find(db, Invoice, iid), success)}

@app.get("/api/invoices/{iid}/pdf")
def pdf(iid: int, db=Depends(get_db, scope="function")):
    return Response(invoice_pdf(find(db, Invoice, iid)), media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="INV-{iid:06d}.pdf"'})

@app.post("/api/webhooks/stripe")
async def webhook(request: Request):
    payload = await request.body()
    secret = os.getenv("STRIPE_WEBHOOK_SECRET")
    if not secret:
        raise HTTPException(503, "Webhook secret not configured")
    try:
        stripe.Webhook.construct_event(payload, request.headers.get("stripe-signature", ""), secret)
    except Exception:
        raise HTTPException(400, "Invalid signature")
    with Session() as db, db.begin():
        return {"result": billing.handle_event(db, json.loads(payload))}

@app.put("/api/admin/customers/{cid}/verification", dependencies=[Depends(admin)])
def verify(cid: int, body: VerifyIn, db=Depends(get_db, scope="function")):
    c = find(db, Customer, cid)
    if body.tax_id_verified and not c.tax_id:
        raise HTTPException(422, "Customer has no tax ID")
    c.tax_id_verified, c.exemption_ref = body.tax_id_verified, body.exemption_ref.strip()
    return row(c)

@app.post("/api/admin/run-renewals", dependencies=[Depends(admin)])
def renewals(db=Depends(get_db, scope="function")):
    return {"invoices_created": billing.run_renewals(db)}

def dashboard_data(db):
    paid = Invoice.status == "paid"
    revenue, collected = db.execute(select(func.coalesce(func.sum(Invoice.net), 0),
                                           func.coalesce(func.sum(Invoice.tax), 0)).where(paid)).one()
    by_tax = {}
    for inv in db.scalars(select(Invoice).where(paid)):
        k = inv.detail["tax"]["jurisdiction"]
        by_tax[k] = by_tax.get(k, 0) + inv.tax
    subs = db.execute(select(Customer.name, Subscription.plan, Subscription.interval, Subscription.status)
                      .join(Subscription, Subscription.customer_id == Customer.id)).all()
    pays = [row(p) for p in db.scalars(select(Payment).order_by(Payment.id.desc()).limit(100))]
    return {"revenue_excl_tax": revenue, "tax_collected": collected, "tax_by_jurisdiction": by_tax,
            "subscriptions": [dict(s._mapping) for s in subs], "payments": pays,
            "failed_payments": [p for p in pays if p["status"] == "failed"]}

@app.get("/api/admin/dashboard", dependencies=[Depends(admin)])
def dashboard(db=Depends(get_db, scope="function")):
    return dashboard_data(db)

from .web import router  # noqa: E402
app.include_router(router)
