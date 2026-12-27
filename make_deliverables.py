"""Regenerates docs/schema.sql, the OpenAPI file, the Postman collection and sample PDFs."""
import json, re
from datetime import date, datetime
from pathlib import Path
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable
from app import tax
from app.db import Base, Invoice
from app.main import app
from app.pdf import invoice_pdf

Path("docs").mkdir(exist_ok=True); Path("samples").mkdir(exist_ok=True)
pg, sql = postgresql.dialect(), []
for t in Base.metadata.sorted_tables:
    sql.append(str(CreateTable(t).compile(dialect=pg)).strip() + ";")
    sql += [str(CreateIndex(i).compile(dialect=pg)) + ";" for i in t.indexes]
Path("docs/schema.sql").write_text("\n\n".join(sql) + "\n")

spec = app.openapi()
Path("docs/openapi.json").write_text(json.dumps(spec, indent=1))
address = {"name": "Acme GmbH", "email": "billing@acme.example", "type": "business", "line1": "1 Main St",
           "city": "Berlin", "postal_code": "10115", "country": "DE", "state": "", "tax_id": "DE123456789"}
bodies = {"/api/customers": address, "/api/customers/{cid}": address,
          "/api/tax/quote": {"amount": 1000, "country": "US", "state": "TX"},
          "/api/customers/{cid}/subscription": {"plan": "basic", "interval": "monthly"},
          "/api/admin/customers/{cid}/verification": {"tax_id_verified": True, "exemption_ref": ""}}
items = []
for path, methods in spec["paths"].items():
    for method, op in methods.items():
        url = "{{baseUrl}}" + re.sub(r"\{(\w+)\}", r"{{\1}}", path)
        req = {"method": method.upper(), "url": url, "header": []}
        if method in ("post", "put") and path in bodies:
            req["header"] = [{"key": "Content-Type", "value": "application/json"}]
            req["body"] = {"mode": "raw", "raw": json.dumps(bodies[path], indent=1)}
        if "/admin/" in path:
            req["auth"] = {"type": "basic", "basic": [{"key": "username", "value": "admin"},
                                                      {"key": "password", "value": "admin123"}]}
        items.append({"name": f"{method.upper()} {path}", "request": req})
Path("docs/postman_collection.json").write_text(json.dumps({
    "info": {"name": "SaaS Billing", "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json"},
    "variable": [{"key": k, "value": v} for k, v in
                 (("baseUrl", "http://localhost:8000"), ("cid", "1"), ("iid", "1"))],
    "item": items}, indent=1))

for n, (label, kw) in enumerate([("domestic_vat", dict(country="IE")),
        ("reverse_charge", dict(country="DE", business=True, tax_id_verified=True)),
        ("texas_sales_tax", dict(country="US", state="TX")),
        ("india_igst", dict(country="IN", state="MH"))], 1):
    t = tax.calculate(3000, on=date.today(), **kw)
    cust = {"name": "Sample Customer", "email": "sample@example.com", "type": "business" if kw.get("business") else "individual",
            "line1": "1 Sample Street", "city": "Sample City", "postal_code": "00000", "country": kw["country"],
            "state": kw.get("state", ""), "tax_id": "DE123456789" if kw.get("business") else ""}
    inv = Invoice(id=n, status="paid", created_at=datetime.now(),
                  detail={"customer": cust, "tax": t, "description": "Pro plan, monthly (new)"})
    Path(f"samples/{label}.pdf").write_bytes(invoice_pdf(inv))
print("Done: docs/ and samples/")
