"""Party agencies passing leads on over WhatsApp.

A message on the central number from one of AGENCY_NUMBERS is not a customer
asking about a party: it is an agency's list of people who are. It arrives
through Periskope like any WhatsApp message (services.periskope_inbound sends
it here instead of to the customer inbox) and becomes one enquiry per person:

* an Excel (.xlsx) or CSV file -> one enquiry per row, the file kept on the
  server and attached to each of them;
* a text -> one enquiry per mobile number, with the "Name:", "City:",
  "Kids:" and "Date:" labels next to it;
* nothing usable -> one enquiry marked "Needs review" holding the message.

Each person's enquiry is filed by services.lead_ingest under
"<message id>#<n>", so a redelivered message is stored once, and a person
who already has an open enquiry gets the agency's lead added to it.

Rule-based and conservative: an unclear record (no number, or several in
one line) is kept but marked "Needs review" rather than guessed at.
"""
import csv
import hashlib
import io
import logging
import os
import re

import requests
from flask import current_app

from . import enquiries as enq
from . import lead_ingest
from . import lead_sim_data
from . import periskope
from .lead_ingest import Lead, LeadResult

logger = logging.getLogger(__name__)

SOURCE = "agency"
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_ROWS = 200
MAX_COLUMNS = 30
DOWNLOAD_TIMEOUT = 30
SPREADSHEET_EXTENSIONS = ("xlsx", "xlsm", "csv")
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


# ── Which numbers are agencies ────────────────────────────────────────────

def agency_numbers():
    """{digits: agency name or None}: AGENCY_NUMBERS ("919900000001=PartyWala
    Agency, 919900000002"), plus the simulator's own for its request."""
    numbers = {}
    for entry in str(current_app.config.get("AGENCY_NUMBERS") or "").split(","):
        number, _sep, name = entry.partition("=")
        phone = lead_ingest.normalize_phone(number)
        if phone:
            numbers[phone] = lead_ingest.clip(name, 200)
    for phone, name in lead_sim_data.agencies().items():
        numbers.setdefault(phone, name)
    return numbers


def is_agency(phone):
    return bool(phone) and phone in agency_numbers()


def agency_name(phone, chat_id):
    """The name AGENCY_NUMBERS gives the number, else Periskope's name for
    the chat (when the API is set up), else the number itself."""
    name = agency_numbers().get(phone)
    if name:
        return name
    looked_up = enq.clean_contact_name(periskope.get_contact_name(chat_id)) if periskope.api_configured() else None
    return looked_up or enq.display_phone(phone)


# ── Text ──────────────────────────────────────────────────────────────────

# A 10-digit Indian mobile, optionally +91 / 91 / 0091 / 0 first, with spaces,
# dashes or dots between the digits.
PHONE_RE = re.compile(r"(?<![\d+])(?:(?:\+|00)?\s?91[\s\-.]*|0)?([6-9](?:[\s\-.]?\d){9})(?!\d)")
# List markers agencies type: "1)", "2.", "-", "*", and a bullet, a small
# square or an arrow (written as escape codes, so the source has no symbols).
MARKER_RE = re.compile(r"^\s*(?:\d{1,3}[.)]|[-*\u2022\u25aa\u27a4\u25ba])\s+")
NAME_RE = re.compile(r"(?<!agency\s)(?<!company\s)(?<!child\s)(?<!kid\s)(?<!child's\s)\b"
                     r"(?:name|customer name|client name|parent name)\s*[:\-–]\s*([^\n,;|]+)", re.IGNORECASE)
CITY_RE = re.compile(r"\b(?:city|location|area|locality|place|branch)\s*[:\-–]\s*([^\n,;|]+)", re.IGNORECASE)
KIDS_RE = re.compile(r"\b(?:kids|children|guests|pax|no\.?\s*of\s*(?:kids|children|guests)|"
                     r"number\s*of\s*(?:kids|children|guests))\s*[:\-–]\s*(\d{1,3})\b", re.IGNORECASE)
DATE_RE = re.compile(r"\b(?:party\s*date|date)\s*[:\-–]\s*([^\n;|]+?)(?=\s*(?:,\s*\w+\s*[:\-–]|$|\n))",
                     re.IGNORECASE | re.MULTILINE)
LABEL_WORDS_RE = re.compile(r"\b(?:phone|mobile|mob|contact|number|no|ph|cell|whatsapp|tel|city|location|area|"
                            r"branch|email|name|kids|children|date)\b\.?\s*[:\-–]?", re.IGNORECASE)
_LETTER = re.compile(r"[^\W\d_]")
_NAME_ONLY = re.compile(r"^[^\W\d_](?:[^\W\d_]|[ .']){1,48}$")


def phones_in(text):
    """Every Indian mobile in ``text``: {"91XXXXXXXXXX": text before it on
    its line}, in order."""
    found = {}
    for line in str(text or "").splitlines():
        for match in PHONE_RE.finditer(line):
            phone = "91" + re.sub(r"\D", "", match.group(1))
            found.setdefault(phone, line[:match.start()])
    return found


def _records(text):
    """One block of lines per person. A new block starts when the current
    one already has a number and the line is blank, a list item ("1)", "-",
    a bullet), a "Name:" line, or another number in an unlabelled list; or when a
    second "Name:" appears."""
    records, current = [], []
    for line in str(text).strip().splitlines():
        current_text = "\n".join(current)
        has_phone = bool(phones_in(current_text))
        has_name = bool(NAME_RE.search(current_text))
        line_has_name = bool(NAME_RE.search(line))
        blank = not line.strip()
        split = (has_phone and (blank or MARKER_RE.match(line) or line_has_name
                                or (phones_in(line) and not has_name))) or (has_name and line_has_name)
        if split and current:
            records.append("\n".join(current))
            current = []
        if not blank:
            current.append(line)
    if current:
        records.append("\n".join(current))
    return records


def _label(pattern, record):
    match = pattern.search(record)
    if not match:
        return None
    # "Name: Kavya Iyer Phone: 98…" -> cut at the next label; no digits.
    value = LABEL_WORDS_RE.split(match.group(1))[0]
    value = re.sub(r"[\d+]", "", value).strip(" \t-–:.()/")
    return value if _LETTER.search(value) and len(value) <= 60 else None


def _name_before(before):
    """An unlabelled list ("Kavya Iyer - 98123 45604"): the words first."""
    candidate = LABEL_WORDS_RE.sub("", MARKER_RE.sub("", before)).strip(" \t-–:|,.()")
    return candidate if _NAME_ONLY.match(candidate) else None


def extract_text(text):
    """[{name, phone, city, kids, date, ambiguous, answers}] from an agency's
    message: one per mobile number (and one, marked ambiguous, for a
    "Name:" with no number)."""
    candidates = []
    for record in _records(text):
        phones = phones_in(record)
        name = _label(NAME_RE, record)
        city = _label(CITY_RE, record)
        kids_match = KIDS_RE.search(record)
        kids = lead_ingest.parse_kids_count(kids_match.group(1)) if kids_match else None
        date_match = DATE_RE.search(record)
        party_date = lead_ingest.parse_party_date(date_match.group(1).strip()) if date_match else None
        if not phones:
            if name:
                candidates.append(_candidate(name, None, city, kids, party_date, date_match, True))
            continue
        for phone, before in phones.items():
            candidates.append(_candidate(name or _name_before(before), phone, city, kids, party_date, date_match,
                                         len(phones) > 1))
    return candidates


def _candidate(name, phone, city, kids, party_date, date_match, ambiguous):
    answers = [("Name", name), ("Mobile", enq.display_phone(phone) if phone else None), ("Branch / city", city),
               ("Children", kids), ("Party date", date_match.group(1).strip() if date_match else None)]
    return {"name": name, "phone": phone, "kids": kids, "date": party_date, "ambiguous": ambiguous,
            "answers": lead_ingest.answer_rows(answers), "body": None}


# ── Spreadsheets ──────────────────────────────────────────────────────────

# Header (lower-case letters only) -> field, tried in order; first match wins.
HEADERS = {
    "phone": ("phone", "mobile", "whatsapp", "contact", "cell", "mob", "number", "no"),
    "name": ("customername", "clientname", "parentname", "fullname", "name"),
}
# A header with one of these is never the phone or name column ("No. of
# kids", "Child name", "Agency name").
EXCLUDE = ("kid", "child", "guest", "pax", "people", "count", "age", "agency", "company", "sr", "serial", "date",
           "branch", "city", "theme")


def supports(filename, mime):
    extension = os.path.splitext(str(filename or ""))[1].lower().lstrip(".")
    mime = str(mime or "").lower()
    return extension in SPREADSHEET_EXTENSIONS or "spreadsheetml" in mime or mime in ("text/csv",
                                                                                         "application/csv")


def _cell(value):
    """A cell as text: Excel keeps phone numbers as floats (9812345604.0)."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, float):
        return f"{value:.0f}" if value.is_integer() else str(value)
    if hasattr(value, "isoformat") and hasattr(value, "year"):
        return value.date().isoformat() if hasattr(value, "date") and callable(value.date) else value.isoformat()
    return " ".join(str(value).split())


def _grid(content, filename, mime):
    """The first sheet (or the CSV) as rows of text cells."""
    extension = os.path.splitext(str(filename or ""))[1].lower().lstrip(".")
    is_csv = extension == "csv" or "csv" in str(mime or "").lower()
    rows = []
    if is_csv:
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = content.decode("cp1252", errors="replace")
        try:
            dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        for row in csv.reader(io.StringIO(text), dialect):
            rows.append([_cell(v) for v in row[:MAX_COLUMNS]])
            if len(rows) > MAX_ROWS + 10:
                break
        return rows
    from openpyxl import load_workbook

    book = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    try:
        sheet = book.active
        for row in sheet.iter_rows(values_only=True):
            rows.append([_cell(v) for v in row[:MAX_COLUMNS]])
            if len(rows) > MAX_ROWS + 10:
                break
    finally:
        book.close()
    return rows


def _map_header(header):
    normalized = [re.sub(r"[^a-z]", "", h.lower()) for h in header]
    mapping = {}
    for field, keywords in HEADERS.items():
        found = None
        for keyword in keywords:
            for col, h in enumerate(normalized):
                if not h or col in mapping.values() or any(x in h for x in EXCLUDE):
                    continue
                if h == keyword or (len(keyword) > 2 and keyword in h):
                    found = col
                    break
            if found is not None:
                break
        if found is not None:
            mapping[field] = found
    return mapping


def read_sheet(content, filename, mime):
    """[{name, phone, kids, date, ambiguous, answers, body}] -- one per data
    row under the first row (of the first ten) that has a phone column."""
    grid = _grid(content, filename, mime)
    for header_index, header in enumerate(grid[:10]):
        mapping = _map_header(header)
        if "phone" in mapping:
            return _rows(grid, header_index, header, mapping, filename)
    return []


def _rows(grid, header_index, header, mapping, filename):
    out = []
    for index, row in enumerate(grid[header_index + 1:], start=header_index + 2):
        if not any(v for v in row):
            continue
        if len(out) >= MAX_ROWS:
            break
        cells = [(header[c] if c < len(header) and header[c] else f"Column {c + 1}", v)
                 for c, v in enumerate(row) if v]
        phone_cell = row[mapping["phone"]] if mapping["phone"] < len(row) else ""
        found = list(phones_in(phone_cell))
        phone = lead_ingest.normalize_phone(phone_cell) or (found[0] if found else None)
        name = row[mapping["name"]] if "name" in mapping and mapping["name"] < len(row) else ""
        answers = lead_ingest.answer_rows(cells)
        party_date, kids = lead_ingest.party_details(answers)
        lines = "\n".join(f"{label}: {value}" for label, value in cells)
        out.append({
            "name": name or None, "phone": phone, "kids": kids, "date": party_date,
            "ambiguous": not phone or len(found) > 1, "answers": answers,
            "body": f"Row {index} of {filename or 'the spreadsheet'}:\n{lines}",
        })
    return out


# ── Files ─────────────────────────────────────────────────────────────────

def media_root():
    return os.path.abspath(str(current_app.config.get("ENQUIRY_MEDIA_DIR") or "instance/enquiry_media"))


def _slug(text, limit):
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", str(text or "")).strip("_")
    if len(slug) > limit:
        slug = slug[:limit - 9] + "-" + hashlib.sha1(str(text).encode("utf-8")).hexdigest()[:8]
    return slug or "file"


def _safe_filename(filename):
    name = os.path.basename(str(filename or "").replace("\\", "/"))
    stem, extension = os.path.splitext(name)
    stem = re.sub(r"[^\w.\- ]+", "_", stem).strip(" ._") or "file"
    extension = re.sub(r"[^A-Za-z0-9]", "", extension)[:8]
    return f"{stem[:100]}.{extension}" if extension else stem[:100]


def store_file(message_id, filename, content):
    """Keeps ``content`` under ENQUIRY_MEDIA_DIR/agency/<message>/<file>;
    returns the path relative to it (what wa_messages.stored_file holds)."""
    relative = f"agency/{_slug(message_id, 100)}/{_safe_filename(filename)}"
    path = stored_path(relative)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(content)
    return relative


def stored_path(relative):
    """The absolute path of a stored file, or None for a path that would
    leave ENQUIRY_MEDIA_DIR."""
    root = media_root()
    path = os.path.abspath(os.path.join(root, str(relative or "")))
    return path if path.startswith(root + os.sep) else None


def download(url):
    """The file behind a WhatsApp media link (Periskope's ``media.path``),
    or None. A simulated message's file comes from the simulator."""
    simulated = lead_sim_data.media(url)
    if simulated is not None:
        return simulated
    if not isinstance(url, str) or not url.lower().startswith("https://"):
        return None
    try:
        with requests.get(url, timeout=DOWNLOAD_TIMEOUT, stream=True) as response:
            if response.status_code >= 400:
                logger.warning("Agency file download answered %s", response.status_code)
                return None
            chunks, size = [], 0
            for chunk in response.iter_content(64 * 1024):
                size += len(chunk)
                if size > MAX_FILE_BYTES:
                    logger.warning("Agency file not kept: larger than %s bytes", MAX_FILE_BYTES)
                    return None
                chunks.append(chunk)
            return b"".join(chunks)
    except requests.RequestException as exc:
        logger.warning("Agency file download failed: %s", type(exc).__name__)
        return None


# ── One agency message ────────────────────────────────────────────────────

def handle(msg):
    """Files an agency's WhatsApp message (a periskope.ParsedMessage) as one
    enquiry per person. Returns [LeadResult]."""
    base_id = lead_ingest.fit_id(msg.message_id)
    for already in (base_id, lead_ingest.fit_id(f"{base_id}#1")):
        on_file = lead_ingest.message_on_file(already)
        if on_file is not None:
            return [LeadResult("duplicate", on_file.enquiry_id)]

    name = agency_name(msg.phone, msg.chat_id)
    text = (msg.body or "").strip()
    filename, mime, stored, candidates = msg.media_name, msg.media_mime, None, None
    if msg.media_url:
        content = download(msg.media_url)
        if content is not None:
            if not filename:
                filename = "leads.xlsx" if mime == XLSX_MIME else "file"
            stored = store_file(base_id, filename, content)
            if supports(filename, mime):
                try:
                    candidates = read_sheet(content, filename, mime)
                except Exception as exc:  # noqa: BLE001 -- a broken file is one for a person to look at
                    logger.warning("Agency spreadsheet could not be read: %s", type(exc).__name__)
                    candidates = []
    if candidates is None:
        candidates = extract_text(text) if text else []

    common = {
        "source": SOURCE, "agency_name": name, "channel": "agency", "sent_at": msg.sent_at,
        "message_type": "document" if stored else (msg.message_type or "chat"),
        "media_name": filename if stored else msg.media_name, "media_mime": mime, "stored_file": stored,
    }
    if not candidates:
        body = text or enq.media_label(msg.message_type, filename)
        return [lead_ingest.ingest_lead(Lead(lead_id=base_id, body=body, needs_review=True, **common))]
    results = []
    for n, c in enumerate(candidates, start=1):
        results.append(lead_ingest.ingest_lead(Lead(
            lead_id=f"{base_id}#{n}", name=c["name"], phone=c["phone"], answers=c["answers"],
            body=c["body"] or text, needs_review=c["ambiguous"] or not c["phone"], party_date=c["date"],
            kids_count=c["kids"], **common)))
    return results
