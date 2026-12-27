from io import BytesIO
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table

def money(c):
    return f"USD {c / 100:,.2f}"

def invoice_pdf(inv):
    c, t, st = inv.detail["customer"], inv.detail["tax"], getSampleStyleSheet()
    out = BytesIO()
    rows = [["Description", "Amount"], [inv.detail["description"], money(t["net"])],
            ["Subtotal (excl. tax)", money(t["net"])]]
    rows += [[f"{l['name']} {l['rate']}% on {money(t['taxable'])}", money(l["amount"])] for l in t["lines"]]
    rows += [["Total tax", money(t["tax"])], ["Total", money(t["total"])]]
    table = Table(rows, colWidths=[340, 110], style=[("ALIGN", (1, 0), (1, -1), "RIGHT"),
                  ("LINEBELOW", (0, 0), (-1, 1), 0.5, colors.grey), ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                  ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold")])
    info = [f"Invoice INV-{inv.id:06d}   Date: {inv.created_at:%Y-%m-%d}   Status: {inv.status.upper()}",
            "Seller: Demo SaaS Ltd (sample data, test mode)",
            f"Bill to: {c['name']} ({c['type']}), {c['email']}",
            f"{c['line1']}, {c['city']} {c['postal_code']}, {c['state']} {c['country']}",
            f"Customer tax ID: {c['tax_id'] or 'n/a'}   Jurisdiction: {t['jurisdiction']}"]
    safe = lambda s: s.replace("&", "&amp;").replace("<", "&lt;")
    story = [Paragraph("Invoice", st["Title"])] + [Paragraph(safe(x), st["Normal"]) for x in info]
    story += [Spacer(1, 16), table, Spacer(1, 12), Paragraph(t["note"], st["Normal"])]
    if t["inclusive"]:
        story.append(Paragraph("Plan price is tax-inclusive.", st["Normal"]))
    SimpleDocTemplate(out).build(story)
    return out.getvalue()
