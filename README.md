# SaaS Subscription Billing & Tax System
Python, FastAPI, SQLAlchemy, PostgreSQL (SQLite for quick start), Stripe test mode, ReportLab.

## 1. Run it (VS Code terminal, Python 3.10+)
```bash
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env          # macOS/Linux: cp
uvicorn app.main:app --reload   # or press F5 (Python extension)
```
Web UI http://localhost:8000, admin `/admin` (any username, password `admin123`), API docs `/docs`.
Tests: `python -m pytest -q`. Regenerate schema, Postman, samples: `python make_deliverables.py`.

**PostgreSQL:** `docker compose up -d`, then uncomment `DATABASE_URL` in `.env`.

**Stripe:** with no key, a simulator provides success/decline buttons. For real test mode:
1. Put `sk_test_...` in `STRIPE_SECRET_KEY` (live keys are rejected).
2. Run `stripe listen --forward-to localhost:8000/api/webhooks/stripe` and copy `whsec_...` into `STRIPE_WEBHOOK_SECRET`.
3. Restart, click *Pay with Stripe*. Card `4242 4242 4242 4242` succeeds, `4000 0000 0000 0002` declines. Refresh after paying.

## 2. Architecture
| File | Responsibility |
|---|---|
| `app/tax.py`, `tax_rules.json` | Pure tax engine and its rules |
| `app/billing.py` | Plans, lifecycle, payments, webhooks |
| `app/db.py` | Models (DDL in `docs/schema.sql`) |
| `app/main.py` | REST API and admin auth |
| `app/web.py` | Web UI (Jinja served by FastAPI; Flask was not needed) |
| `app/pdf.py` | Invoice PDF |

## 3. Tax documentation
Seller: configurable, default Ireland. **Assumes the seller is registered in every configured jurisdiction.**

| Code | Tax | Rate | B2B reverse charge (verified ID, cross-border) |
|---|---|---|---|
| IE / DE / FR | VAT | 23 / 19 / 20% | Yes |
| GB / AE | VAT | 20 / 5% | Yes |
| AU | GST | 10% | Yes |
| IN | GST: IGST, or CGST+SGST if seller is in the same state | 18% | Yes |
| US-NY | Sales tax, state only | 4% | No |
| US-TX | Sales tax, state only, on 80% of price | 6.25% | No |
| US-CA | Sales tax, state only, from 2027-01-01 (not taxable before) | 7.25% | No |

Rates should be re-verified with each tax authority before production use. Texas has a proposed change (November 2026) to stop taxing SaaS; it was not final when this was written.

**Order of decisions**
1. Unknown jurisdiction: rejected (never a silent 0%).
2. No rate in effect on the invoice date: not taxable.
3. Admin-recorded exemption certificate: exempt.
4. Business, verified tax ID, rule allows it, seller in another country: reverse charge.
5. Otherwise: standard tax.

**Formulas** (integer cents, `Decimal`, round half up, once per invoice)
- Exclusive: `tax = round(price × rate × taxable_fraction)`, `total = price + tax`
- Inclusive: `net = round(price / (1 + rate × fraction))`, `tax = price − net`
- Split taxes: the total is rounded first; the last component takes the remaining cent.
- Inclusive price with exemption or reverse charge: the embedded tax is removed, so the customer pays net.

Examples: $10 DE = 10.00 + 1.90. $11.90 inclusive DE = 10.00 + 1.90. $10 TX = 10.00 + 0.50. $10 CA on 2027-01-01 = 10.00 + 0.73.

**Changing rules:** add `{"from": "YYYY-MM-DD", "rate": "..."}` to a jurisdiction, or add a new entry, then restart. Billing code does not change. Issued invoices keep their own snapshot.

## 4. Billing rules
Prices (USD, tax-exclusive; `PRICES_INCLUDE_TAX=true` switches): Free 0, Basic 10/month or 100/year, Pro 30/month or 300/year.

- New paid plan activates only after payment.
- Upgrade: charged now. Same interval: price difference × unused fraction of the period. New interval: new price minus unused credit, and a new period starts.
- Downgrade, or a change worth under $0.50: applied at period end.
- Cancel: at period end, or immediately with no refund. Past-due accounts cancel immediately and the open invoice is voided.
- Renewal: `POST /api/admin/run-renewals` (schedule daily). It creates an invoice; status is `past_due` until paid.

## 5. Payments and duplicate protection
- One open invoice per customer, with a row lock; optional `Idempotency-Key` header.
- Stripe Checkout sessions use an idempotency key and are reused while open.
- Webhooks: signature verified; event ID is a primary key saved in the same transaction as its effects.
- Amount and currency must match. A late or repeat charge is recorded as `needs_refund`.
- Declines are recorded and the invoice stays open for retry.

## 6. API
Full request schemas: `/docs` or `docs/openapi.json`. Postman: import `docs/postman_collection.json`.

| Method and path | Purpose |
|---|---|
| POST `/api/customers`, GET/PUT `/api/customers/{cid}` | Profiles |
| POST/DELETE `/api/customers/{cid}/subscription` | Change / cancel |
| POST `/api/tax/quote` | Tax preview (cents) |
| POST `/api/invoices/{iid}/pay`, `/simulate` | Checkout / simulator |
| GET `/api/invoices/{iid}/pdf` | Invoice PDF |
| POST `/api/webhooks/stripe` | Stripe events |
| PUT `/api/admin/customers/{cid}/verification` | Verify tax ID, exemption |
| GET `/api/admin/dashboard`, POST `/api/admin/run-renewals` | Admin |

## 7. Known limitations
- Customer endpoints and pages have **no login**. Add authentication before any public deployment.
- Tax IDs are format-checked; an admin verifies them manually (no VIES/registry lookup).
- No US local taxes, economic-nexus thresholds, or multi-currency. India is domestic/IGST only.
- Renewals are paid by checkout link, not auto-charged to a saved card.
- No refunds or credit notes; revenue means paid invoices excluding tax, on a cash basis.
- No database migrations (add Alembic). The dashboard shows the last 100 payments.

## 8. Demo script (about 3 minutes)
1. Add an Irish individual, subscribe to Basic, simulate a decline, then success, and open the PDF.
2. Add a German business (`DE123456789`), verify the ID, subscribe to Pro: reverse charge.
3. Add a Texas customer: tax on 80%.
4. Upgrade the first customer (proration), schedule a downgrade, show `/admin`.
5. Run the tests.
