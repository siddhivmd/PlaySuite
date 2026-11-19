"""The Admin's "All centres" view: one branch's Overview or Reports for each
centre, added together.

Numbers are added; day-by-day lists (same dates in every branch) are added
day by day; lists of named rows (passes, products, packages) are combined by
name; lists of events (recent sales, upcoming parties, alerts) are put
together, each tagged with its branch, newest or soonest first.
"""
from ..models import Firm

# Rows that describe one thing per branch: kept side by side, tagged.
TAGGED_LISTS = {"upcoming", "recent", "alerts", "refunds", "inventory"}
# Rows combined by a key, their numbers added.
KEYED_LISTS = {"passes": "name", "products": "name", "byPackage": "name", "byCategory": "name", "topCustomers": "customerId"}
# Values that are not quantities.
KEEP_FIRST = {"date", "from", "to", "month", "name", "code"}


def _add(a, b, key=None):
    if a is None:
        return b
    if b is None:
        return a
    if isinstance(a, bool) or isinstance(b, bool):
        return a or b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return round(a + b, 2)
    if isinstance(a, dict) and isinstance(b, dict):
        return {k: (a.get(k) if k in KEEP_FIRST and k in a else _add(a.get(k), b.get(k), k))
                for k in list(a) + [k for k in b if k not in a]}
    if isinstance(a, list) and isinstance(b, list):
        if key in TAGGED_LISTS:
            return a + b
        if key in KEYED_LISTS:
            field = KEYED_LISTS[key]
            merged = {}
            for row in a + b:
                ident = row.get(field) if isinstance(row, dict) else row
                merged[ident] = _add(merged.get(ident), row) if ident in merged else dict(row)
            return list(merged.values())
        if len(a) == len(b) and all(isinstance(x, (int, float)) for x in a + b):
            return [round(x + y, 2) for x, y in zip(a, b)]
        if len(a) == len(b) and all(isinstance(x, dict) and "date" in x for x in a + b):
            return [_add(x, y) for x, y in zip(a, b)]
        if a + b and all(isinstance(x, list) and len(x) == 2 and isinstance(x[1], (int, float)) for x in a + b):
            # (name, count) pairs, e.g. most-used themes
            counts = {}
            for name, n in a + b:
                counts[name] = counts.get(name, 0) + n
            return sorted(([k, v] for k, v in counts.items()), key=lambda kv: -kv[1])
        return a + b
    return a


def _tag(rows, branch):
    out = []
    for row in rows or []:
        if isinstance(row, dict):
            out.append({**row, "branchName": branch.name})
        else:
            out.append(f"{branch.name}: {row}")
    return out


def combine(build):
    """``build(firm_id)`` for every active branch, added together, with a
    ``branches`` list (name, net revenue) and every event tagged."""
    firms = Firm.query.filter_by(active=True).order_by(Firm.id).all()
    total, branches = None, []
    for firm in firms:
        data = build(firm.id)
        for key in TAGGED_LISTS:
            if key in data and isinstance(data[key], list):
                data[key] = _tag(data[key], firm)
        revenue = data.get("revenue") or data.get("totals") or {}
        branches.append({"id": firm.id, "name": firm.name, "net": revenue.get("net", 0),
                         "inside": data.get("inside", data.get("activeSessions"))})
        total = data if total is None else _add(total, data)
    total = total or {}
    if isinstance(total.get("recent"), list):
        total["recent"] = sorted(total["recent"], key=lambda r: r.get("at") or "", reverse=True)[:12]
    if isinstance(total.get("upcoming"), list):
        total["upcoming"] = sorted(total["upcoming"], key=lambda b: (b.get("partyDate") or "", b.get("startTime") or ""))[:8]
    for key, field in (("passes", "count"), ("products", "quantity"), ("topCustomers", "amount")):
        if isinstance(total.get(key), list):
            total[key] = sorted(total[key], key=lambda r: -(r.get(field) or 0))
    total["branches"] = branches
    total["branch"] = {"name": "All centres", "code": "ALL"}
    total["scope"] = "all"
    return total
