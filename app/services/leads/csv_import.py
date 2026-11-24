"""Leads from a CSV downloaded from Meta's Leads Center (Admin only), and the
page's CSV export.

Import: Meta's file is usually UTF-16 with tabs; a re-saved one is UTF-8 with
commas -- both are read. Known columns (full_name/name, phone_number/phone,
email, city, created_time, ad_name, campaign_name, form_name, platform, id...)
fill the lead; every other column is kept as an answer. A row is skipped when
it is already stored: by Meta's lead ``id`` when the file has one, otherwise
by the same mobile on the same day.

Export: every cell that a spreadsheet would read as a formula (starting with
= + - @, a tab or a carriage return) is prefixed with ' so it stays text.
"""
import csv
import io
import re
from datetime import datetime, timedelta, timezone

from ...lead_models import Lead
from .bus import bus
from .events import LeadCreated
from .service import IST, LeadError, digits, local_phone, save_lead

MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 5000

KNOWN = {
    "id": "id", "lead_id": "id", "created_time": "created_time", "created": "created_time", "date": "created_time",
    "ad_id": "ad_id", "ad_name": "ad_name", "adset_name": "adset_name", "campaign_name": "campaign_name",
    "form_id": "form_id", "form_name": "form_name", "platform": "platform", "page_id": "page_id",
}
CONTACT = {"full_name": "full_name", "name": "full_name", "first_name": "first_name", "last_name": "last_name",
           "phone_number": "phone_number", "phone": "phone_number", "mobile": "phone_number",
           "mobile_number": "phone_number", "email": "email", "city": "city"}
IGNORED = {"adset_id", "campaign_id", "is_organic", "lead_status", "inbox_url", "is_qualified", "is_quality",
           "is_converted", "partner_name", "retailer_item_id", "vehicle"}
# Meta prefixes ids and phones in its export: "l:123", "ag:456", "p:+9198...".
PREFIX = re.compile(r"^[a-z]{1,3}:")


def _decode(data):
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        return data.decode("utf-16")
    if b"\x00" in data[:200]:
        raise LeadError("Please upload the CSV file as text (UTF-8 or UTF-16).")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise LeadError("Please upload the CSV file as text (UTF-8 or UTF-16).")


def _key(header):
    return re.sub(r"[^a-z0-9]+", "_", str(header or "").strip().lower()).strip("_")


def _clean(value):
    return PREFIX.sub("", " ".join(str(value or "").split()))


def parse_time(value):
    """Meta's created_time (with an offset), or a plain date/time read as India time."""
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z"):
        try:
            return datetime.strptime(text, fmt).astimezone(timezone.utc).replace(tzinfo=None)
        except ValueError:
            pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d",
                "%d/%m/%Y %H:%M", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(text, fmt) - IST
        except ValueError:
            pass
    return None


def import_csv(data):
    """Adds the file's leads. Returns {added, skipped, problems: [...]}."""
    if not data:
        raise LeadError("Please choose a CSV file.")
    if len(data) > MAX_BYTES:
        raise LeadError("The file is too large. Please upload a CSV of up to 2 MB.", 413)
    text = _decode(data)
    sample = text[:4096]
    delimiter = max(("\t", ",", ";"), key=sample.split("\n", 1)[0].count)
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    try:
        headers = [_key(h) for h in next(reader)]
    except (StopIteration, csv.Error):
        raise LeadError("The file is empty. Please upload the CSV from Meta's Leads Center.")
    if not ({"full_name", "name", "first_name"} & set(headers)) or not (
            {"phone_number", "phone", "mobile", "mobile_number"} & set(headers)):
        raise LeadError("Please upload Meta's leads CSV: it needs a name column (full_name or name) "
                        "and a phone column (phone_number or phone).")
    added, skipped, problems = 0, 0, []
    try:
        for number, row in enumerate(reader, start=2):
            if number > MAX_ROWS + 1:
                problems.append(f"Only the first {MAX_ROWS} rows were read.")
                break
            if not any(cell.strip() for cell in row):
                continue
            raw, field_data = {}, []
            for header, cell in zip(headers, row):
                value = _clean(cell)[:1000]
                if not header or not value or header in IGNORED:
                    continue
                if header in KNOWN:
                    raw[KNOWN[header]] = value
                elif header in CONTACT:
                    field_data.append({"name": CONTACT[header], "values": [value]})
                else:
                    field_data.append({"name": header[:100], "values": [value]})
            names = {f["name"] for f in field_data}
            phone = local_phone(next((f["values"][0] for f in field_data if f["name"] == "phone_number"), ""))
            if not ({"full_name", "first_name"} & names) and not phone:
                skipped += 1
                problems.append(f"Row {number}: no name or phone, skipped.")
                continue
            when = parse_time(raw.get("created_time")) or datetime.utcnow()
            meta_id = digits(raw.get("id"))[:64]
            if meta_id:
                lead_id = meta_id
            else:
                lead_id = f"csv:{phone or 'x'}:{(when + IST).date().isoformat()}"
                if phone and _same_day(phone, when):
                    skipped += 1
                    continue
            raw.update({"id": lead_id, "field_data": field_data})
            if raw.get("platform"):
                raw["platform"] = raw["platform"].lower()
            lead, created = save_lead(raw, form_name=raw.get("form_name"), note="Imported from Meta's leads CSV",
                                      submitted_at=when)
            if created:
                added += 1
                bus.emit(LeadCreated(lead_id=lead.id))
            else:
                skipped += 1
    except csv.Error as exc:
        problems.append(f"The file could not be read past row {reader.line_num}: {exc}.")
    return {"added": added, "skipped": skipped, "problems": problems[:20]}


def _same_day(phone, when):
    """A lead from this mobile already stored for the same (India) day."""
    day = datetime.combine((when + IST).date(), datetime.min.time()) - IST
    return (Lead.query.filter(Lead.phone == phone, Lead.submitted_at >= day,
                              Lead.submitted_at < day + timedelta(days=1)).first() is not None)


# ── Export ──────────────────────────────────────────────────────────────

def safe_cell(value):
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


EXPORT_COLUMNS = ("Received", "Source", "Name", "Mobile", "Email", "City", "Centre", "Manager", "Status",
                  "Outcome", "Replied by", "Replied at", "Campaign", "Ad", "Form", "Notes")
SOURCE_LABEL = {"meta_form": "Meta form", "whatsapp": "WhatsApp"}
STATUS_LABEL = {"NOT_REPLIED": "Not replied", "REPLIED": "Replied"}
OUTCOME_LABEL = {"BOOKED": "Booked", "NOT_INTERESTED": "Not interested"}


def export_csv(leads):
    def local(dt):
        return (dt + IST).strftime("%Y-%m-%d %H:%M") if dt else ""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(EXPORT_COLUMNS)
    for lead in leads:
        writer.writerow([safe_cell(v) for v in (
            local(lead.submitted_at), SOURCE_LABEL.get(lead.source, lead.source), lead.name, lead.phone, lead.email,
            lead.city, lead.firm.name if lead.firm else "",
            (lead.manager.name or lead.manager.email) if lead.manager else "",
            STATUS_LABEL.get(lead.status, lead.status), OUTCOME_LABEL.get(lead.outcome, ""),
            (lead.replied_by.name or lead.replied_by.email) if lead.replied_by else "", local(lead.replied_at),
            lead.campaign_name or "", lead.ad_name or "", lead.form_name or "", lead.notes)])
    return "﻿" + out.getvalue()
