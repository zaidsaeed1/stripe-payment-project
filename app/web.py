from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from jinja2 import DictLoader, Environment
from sqlalchemy import select
from . import billing, tax
from .billing import BillingError
from .db import Customer, Invoice
from .main import admin, dashboard_data, find, get_db
from .pdf import money

BASE = """<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><title>Billing</title>
<style>body{font:15px/1.5 system-ui;max-width:900px;margin:auto;padding:16px;color:#172b26;background:#f7faf9}
nav{border-bottom:3px solid #0d6b57;padding-bottom:8px}a{color:#0d6b57;margin-right:12px}
table{border-collapse:collapse;width:100%;display:block;overflow-x:auto}td,th{border-bottom:1px solid #cbd8d4;padding:6px 10px;text-align:left}
input,select,button{font:inherit;padding:6px;margin:3px}button{background:#0d6b57;color:#fff;border:0;border-radius:4px}
form.inline{display:inline}.error{color:#a32020}</style>
<nav><a href="/">Customers</a><a href="/admin">Admin</a><a href="/docs">API docs</a></nav>
<p class="error">{{ request.query_params.get('error','') }}</p>{% block body %}{% endblock %}"""

HOME = """{% extends 'base' %}{% block body %}<h1>Customers</h1>
<table>{% for c in customers %}<tr><td><a href="/customers/{{c.id}}">{{c.name}}</a></td><td>{{c.type}}</td><td>{{c.country}} {{c.state}}</td></tr>
{% else %}<tr><td>No customers yet. Add the first one below.</td></tr>{% endfor %}</table>
<h2>Add customer</h2><form method="post" action="/customers">
<select name="type"><option>individual</option><option>business</option></select>
{% for f in ['name','email','line1','city','postal_code'] %}<input name="{{f}}" placeholder="{{f.replace('_',' ')}}" required>{% endfor %}
<select name="location">{% for k,r in rules.items() %}<option value="{{k}}">{{r.name}}</option>{% endfor %}</select>
<input name="tax_id" placeholder="tax ID (business)"><button>Add customer</button></form>{% endblock %}"""

CUSTOMER = """{% extends 'base' %}{% block body %}<h1>{{c.name}}</h1>
<p>{{c.type}}, {{c.line1}}, {{c.city}} {{c.postal_code}}, {{c.state}} {{c.country}}.
Tax ID: {{c.tax_id or 'none'}} ({{'verified' if c.tax_id_verified else 'not verified'}}). Exemption: {{c.exemption_ref or 'none'}}</p>
<h2>{{s.plan|title}} plan, {{s.interval}} ({{s.status}})</h2>
<p>{% if s.period_end %}Current period ends {{s.period_end.date()}}.{% endif %}
{% if s.pending_plan %}Changes to {{s.pending_plan}} {{s.pending_interval}} then.{% endif %}
{% if s.cancel_at_period_end %}Cancels then.{% endif %}</p>
<form class="inline" method="post" action="/customers/{{c.id}}/plan"><select name="plan">{% for p in plans %}<option>{{p}}</option>{% endfor %}</select>
<select name="interval"><option>monthly</option><option>annual</option></select><button>Change plan</button></form>
<form class="inline" method="post" action="/customers/{{c.id}}/cancel"><button name="when" value="end">Cancel at period end</button><button name="when" value="now">Cancel now</button></form>
<h2>Invoices</h2><table><tr><th>No.</th><th>Item</th><th>Net</th><th>Tax</th><th>Total</th><th>Status</th><th></th></tr>
{% for i in invoices %}<tr><td><a href="/api/invoices/{{i.id}}/pdf">INV-{{'%06d'|format(i.id)}}</a></td><td>{{i.detail.description}}</td>
<td>{{money(i.net)}}</td><td>{{money(i.tax)}} {{i.detail.tax.treatment}}</td><td>{{money(i.total)}}</td><td>{{i.status}}</td><td>
{% if i.status=='open' %}{% if stripe %}<form method="post" action="/invoices/{{i.id}}/pay"><button>Pay with Stripe</button></form>
{% else %}<form method="post" action="/invoices/{{i.id}}/pay"><button name="ok" value="1">Simulate success</button><button name="ok" value="0">Simulate decline</button></form>{% endif %}{% endif %}</td></tr>{% endfor %}</table>
<h2>Tax verification (admin)</h2><form method="post" action="/customers/{{c.id}}/verify">
<label><input type="checkbox" name="verified" {% if c.tax_id_verified %}checked{% endif %}>Tax ID verified</label>
<input name="exemption_ref" value="{{c.exemption_ref}}" placeholder="exemption certificate ref"><button>Save verification</button></form>{% endblock %}"""

ADMIN = """{% extends 'base' %}{% block body %}<h1>Admin</h1>
<p>Revenue excl. tax: <b>{{money(d.revenue_excl_tax)}}</b>. Tax collected: <b>{{money(d.tax_collected)}}</b>. Failed payments: <b>{{d.failed_payments|length}}</b></p>
<form method="post" action="/admin/renewals"><button>Run due renewals</button></form>
<h2>Tax by jurisdiction</h2><table>{% for k,v in d.tax_by_jurisdiction.items() %}<tr><td>{{k}}</td><td>{{money(v)}}</td></tr>{% endfor %}</table>
<h2>Subscriptions</h2><table>{% for s in d.subscriptions %}<tr><td>{{s.name}}</td><td>{{s.plan}}</td><td>{{s.interval}}</td><td>{{s.status}}</td></tr>{% endfor %}</table>
<h2>Payment history</h2><table>{% for p in d.payments %}<tr><td>INV-{{'%06d'|format(p.invoice_id)}}</td><td>{{p.status}}</td><td>{{money(p.amount)}}</td><td>{{p.reason}}</td><td>{{p.created_at.strftime('%Y-%m-%d %H:%M')}}</td></tr>{% endfor %}</table>{% endblock %}"""

env = Environment(loader=DictLoader({"base": BASE, "home": HOME, "customer": CUSTOMER, "admin": ADMIN}), autoescape=True)
router = APIRouter(include_in_schema=False)

def page(name, request, **kw):
    return HTMLResponse(env.get_template(name).render(request=request, money=money, **kw))

def go(url):
    return RedirectResponse(url, 303)

def attempt(db, cid, fn):
    try:
        with db.begin_nested():
            fn()
    except (BillingError, ValueError) as e:
        from urllib.parse import quote
        return go(f"/customers/{cid}?error={quote(str(e))}" if cid else f"/?error={quote(str(e))}")
    return go(f"/customers/{cid}" if cid else "/")

@router.get("/")
def home(request: Request, db=Depends(get_db, scope="function")):
    return page("home", request, customers=db.scalars(select(Customer)).all(), rules=tax.RULES)

@router.post("/customers")
async def add(request: Request, db=Depends(get_db, scope="function")):
    data = dict(await request.form())
    country, _, state = data.pop("location").partition("-")
    if country == "IN":
        state = "MH"  # demo default; the API accepts any state
    return attempt(db, None, lambda: billing.save_customer(db, {**data, "country": country, "state": state}))

@router.get("/customers/{cid}")
def customer(cid: int, request: Request, db=Depends(get_db, scope="function")):
    invoices = db.scalars(select(Invoice).where(Invoice.customer_id == cid).order_by(Invoice.id.desc())).all()
    return page("customer", request, c=find(db, Customer, cid), s=billing.get_sub(db, cid),
                invoices=invoices, plans=billing.PLANS, stripe=bool(billing.stripe_key()))

@router.post("/customers/{cid}/plan")
async def plan(cid: int, request: Request, db=Depends(get_db, scope="function")):
    f = await request.form()
    return attempt(db, cid, lambda: billing.change_plan(db, cid, f["plan"], f["interval"]))

@router.post("/customers/{cid}/cancel")
async def cancel(cid: int, request: Request, db=Depends(get_db, scope="function")):
    f = await request.form()
    return attempt(db, cid, lambda: billing.cancel(db, cid, f["when"] == "now"))

@router.post("/invoices/{iid}/pay")
async def pay(iid: int, request: Request, db=Depends(get_db, scope="function")):
    inv, f = find(db, Invoice, iid), await request.form()
    if billing.stripe_key():
        return go(billing.checkout_url(db, inv))
    return attempt(db, inv.customer_id, lambda: billing.simulate(db, inv, f.get("ok") == "1"))

@router.post("/customers/{cid}/verify", dependencies=[Depends(admin)])
async def verify(cid: int, request: Request, db=Depends(get_db, scope="function")):
    f, c = await request.form(), find(db, Customer, cid)
    c.tax_id_verified = bool(f.get("verified") and c.tax_id)
    c.exemption_ref = f.get("exemption_ref", "").strip()
    return go(f"/customers/{cid}")

@router.get("/admin", dependencies=[Depends(admin)])
def admin_page(request: Request, db=Depends(get_db, scope="function")):
    return page("admin", request, d=dashboard_data(db))

@router.post("/admin/renewals", dependencies=[Depends(admin)])
def renew(db=Depends(get_db, scope="function")):
    billing.run_renewals(db)
    return go("/admin")
