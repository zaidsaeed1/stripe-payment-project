"""Rules-driven tax engine. All money is in integer minor units (cents)."""
import json, os, re
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

RULES = json.loads((Path(__file__).parent / "tax_rules.json").read_text())

def rnd(x) -> int:
    return int(Decimal(x).quantize(Decimal(1), rounding=ROUND_HALF_UP))

def jurisdiction(country, state=""):
    key = f"US-{(state or '').upper()}" if country == "US" else country
    if key not in RULES:  # fail closed: never silently charge 0%
        raise ValueError(f"Unsupported tax jurisdiction: {key}")
    return key

def valid_tax_id(key, tax_id):
    pattern = RULES[key]["tax_id"]
    return bool(pattern and re.fullmatch(pattern, tax_id))

def calculate(amount, *, country, state="", business=False, tax_id_verified=False, exempt=False,
              inclusive=False, on=None, seller_country=None, seller_state=None):
    seller_country = seller_country or os.getenv("SELLER_COUNTRY", "IE")
    seller_state = seller_state if seller_state is not None else os.getenv("SELLER_STATE", "")
    on = on or date.today()
    key = jurisdiction(country, state)
    rule = RULES[key]
    # Latest rate whose start date is on or before the tax point
    active = [r for r in rule["rates"] if date.fromisoformat(r["from"]) <= on]
    rate = Decimal(max(active, key=lambda r: r["from"])["rate"]) if active else Decimal(0)
    fraction = Decimal(rule.get("taxable_fraction", "1"))
    effective = rate * fraction / 100

    if not active:
        treatment, note = "not_taxable", f"SaaS not taxable in {rule['name']} on {on}."
    elif exempt:
        treatment, note = "exempt", "Tax exempt: verified exemption certificate on file."
    elif business and tax_id_verified and rule["reverse_charge"] and country != seller_country:
        treatment, note = "reverse_charge", f"Reverse charge: customer to account for {rule['tax']}."
    else:
        treatment, note = "standard", ""

    net = rnd(amount / (1 + effective)) if inclusive else amount
    tax, lines = 0, []
    if treatment == "standard":
        tax = amount - net if inclusive else rnd(net * effective)
        names = [rule["tax"]]
        if "intra_state" in rule:
            same = country == seller_country and state.upper() == seller_state.upper()
            names = rule["intra_state"] if same else [rule["interstate"]]
        left = tax
        for i, name in enumerate(names):  # last component absorbs the rounding cent
            part = left if i == len(names) - 1 else rnd(Decimal(tax) / len(names))
            left -= part
            lines.append({"name": name, "rate": str(rate / len(names)), "amount": part})
    return {"jurisdiction": key, "treatment": treatment, "note": note, "inclusive": inclusive,
            "net": net, "taxable": rnd(net * fraction) if tax else 0, "tax": tax,
            "total": net + tax, "lines": lines}
