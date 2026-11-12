"""Receipt and refund-slip branding.

The document a parent walks away with has to name the firm that issued it, in
full. These check the complete name actually reaches the page — and that a
longer registered name wraps instead of running off the paper, which is
``drawString``'s default behaviour and therefore easy to ship without noticing.
"""
import io
import re

from pdfminer.high_level import extract_pages, extract_text
from pdfminer.layout import LTTextContainer
from reportlab.lib.pagesizes import A5
from reportlab.pdfgen import canvas

from app.extensions import db
from app.models import Firm
from app.services.receipts import (
    _wrap_to_width,
    build_receipt_pdf,
    build_refund_slip_pdf,
)
from conftest import headers, login, make_family, make_user

MARGIN = 28
CONTENT_WIDTH = A5[0] - 2 * MARGIN


def _text(pdf_bytes):
    """Extracted page text, whitespace-normalized — pdfminer preserves the
    layout's line breaks and a wrapped name would otherwise never match."""
    return re.sub(r"\s+", " ", extract_text(io.BytesIO(pdf_bytes))).strip()


def _lowest_drawn_y(pdf_bytes):
    """The bottom edge of the lowest text on the page. Negative means content
    fell off the paper."""
    lowest = None
    for page in extract_pages(io.BytesIO(pdf_bytes)):
        for element in page:
            if isinstance(element, LTTextContainer):
                lowest = element.y0 if lowest is None else min(lowest, element.y0)
    return lowest


def _blank_canvas():
    return canvas.Canvas(io.BytesIO(), pagesize=A5)


# ---------------------------------------------------------------- wrapping ---

def test_wrap_keeps_every_line_inside_the_page():
    c = _blank_canvas()
    long_name = "Funkey Monkey Adventures Play Arena And Family Entertainment Private Limited"
    lines = _wrap_to_width(c, long_name, "Helvetica-Bold", 12.5, CONTENT_WIDTH)

    assert len(lines) > 1, "a name this long should wrap"
    for line in lines:
        assert c.stringWidth(line, "Helvetica-Bold", 12.5) <= CONTENT_WIDTH
    # Wrapping must not drop or reorder any of the name.
    assert " ".join(lines) == long_name


def test_wrap_leaves_a_short_name_on_one_line():
    c = _blank_canvas()
    assert _wrap_to_width(c, "Funkey Monkey", "Helvetica-Bold", 12.5, CONTENT_WIDTH) == [
        "Funkey Monkey"
    ]


def test_wrap_handles_no_firm_details():
    c = _blank_canvas()
    assert _wrap_to_width(c, "", "Helvetica", 7.5, CONTENT_WIDTH) == []
    assert _wrap_to_width(c, None, "Helvetica", 7.5, CONTENT_WIDTH) == []


# ------------------------------------------------------------------ receipt ---

def _completed_session(client, firm, phone="9000000001"):
    """A checked-out session at `firm`, ready to print."""
    make_user("admin@fkm.in", "super_admin", None)
    customer, child = make_family(phone)
    token = login(client, "admin@fkm.in")
    created = client.post(
        "/api/checkins",
        json={"customerId": customer.id, "childIds": [child.id], "plannedDuration": 30},
        headers=headers(token, firm.id),
    ).get_json()[0]
    client.patch(f"/api/checkins/{created['id']}", json={}, headers=headers(token, firm.id))
    return created, customer, token


def test_receipt_carries_the_firms_complete_name_and_details(client, firms):
    firm = firms[0]
    firm.address = "Shop 4, Link Road, Kandivali West, Mumbai 400067"
    firm.phone = "022-40001234"
    firm.gstin = "27AAAAA0000A1Z5"
    db.session.commit()

    created, _, token = _completed_session(client, firm)
    response = client.get(
        f"/api/checkins/{created['id']}/receipt.pdf", headers=headers(token, firm.id)
    )
    assert response.status_code == 200

    text = _text(response.data)
    assert "Funkey Monkey" in text
    assert "Shop 4, Link Road, Kandivali West, Mumbai 400067" in text
    assert "022-40001234" in text
    assert "27AAAAA0000A1Z5" in text
    # And the closing line greets by firm, not by the shared brand.
    assert "Thank you for visiting Funkey Monkey" in text


def test_each_zone_prints_its_own_name(client, firms):
    """The point of the whole exercise: three receipts, three issuing firms."""
    make_user("admin@fkm.in", "super_admin", None)
    token = login(client, "admin@fkm.in")

    for index, firm in enumerate(firms):
        customer, child = make_family(f"900000010{index}")
        created = client.post(
            "/api/checkins",
            json={"customerId": customer.id, "childIds": [child.id], "plannedDuration": 60},
            headers=headers(token, firm.id),
        ).get_json()[0]
        client.patch(f"/api/checkins/{created['id']}", json={}, headers=headers(token, firm.id))

        response = client.get(
            f"/api/checkins/{created['id']}/receipt.pdf", headers=headers(token, firm.id)
        )
        text = _text(response.data)
        assert firm.name in text
        for other in firms:
            if other.name != firm.name:
                assert other.name not in text


def test_a_long_registered_name_stays_on_the_paper(client, firms):
    """The regression this guards: `drawString` would have drawn a long name
    straight off the page edge, and a two-kid bill under a taller header could
    push the total below the bottom margin."""
    firm = firms[2]
    firm.name = "Third Test Branch And Family Entertainment Private Limited"
    firm.address = "Unit 12B, Second Floor, Sunshine Business Park, Andheri East, Mumbai 400093"
    firm.phone = "022-40009999"
    firm.gstin = "27BBBBB1111B1Z9"
    db.session.commit()

    make_user("admin@fkm.in", "super_admin", None)
    customer, _ = make_family("9000000201", kid_name="Aarav")
    from app.models import Child, CheckinSession

    sibling = Child(parent_id=customer.id, name="Anaya", gender="Female")
    db.session.add(sibling)
    db.session.commit()

    token = login(client, "admin@fkm.in")
    created = client.post(
        "/api/checkins",
        json={
            "customerId": customer.id,
            "childIds": [c.id for c in Child.query.filter_by(parent_id=customer.id)],
            "plannedDuration": 30,
        },
        headers=headers(token, firm.id),
    ).get_json()
    assert len(created) == 2
    for session in created:
        client.patch(f"/api/checkins/{session['id']}", json={}, headers=headers(token, firm.id))

    # Each sibling gets their own bill_number now (see checkins.create_checkin),
    # so the app itself never groups two kids onto one receipt any more. The
    # multi-line-item layout this test guards is still real code, though — a
    # bill number shared across sessions is exactly what pre-existing rows
    # from before that change look like — so it's exercised directly against
    # the render function rather than through the bill-number lookup route.
    sessions = [db.session.get(CheckinSession, s["id"]) for s in created]
    pdf_bytes = build_receipt_pdf(sessions, customer, "Admin", firm)

    text = _text(pdf_bytes)
    assert "Third Test Branch And Family Entertainment Private Limited" in text
    # Both kids and the total still made it onto the page.
    assert "Aarav" in text and "Anaya" in text
    assert "Total Amount" in text

    lowest = _lowest_drawn_y(pdf_bytes)
    assert lowest is not None and lowest >= 0, f"content ran off the page (y0={lowest})"


def test_refund_slip_carries_the_complete_name_too(client, firms):
    firm = firms[1]
    firm.address = "Plot 9, MIDC, Pune 411019"
    firm.gstin = "27CCCCC2222C1Z3"
    db.session.commit()

    make_user("admin@fkm.in", "super_admin", None)
    customer, child = make_family("9000000301")
    token = login(client, "admin@fkm.in")
    created = client.post(
        "/api/checkins",
        json={"customerId": customer.id, "childIds": [child.id], "plannedDuration": 30},
        headers=headers(token, firm.id),
    ).get_json()[0]
    assert client.post(
        f"/api/checkins/{created['id']}/cancel",
        json={"reason": "Kid crying", "refundAmount": 250},
        headers=headers(token, firm.id),
    ).status_code == 200

    response = client.get(
        f"/api/checkins/{created['id']}/refund-slip.pdf", headers=headers(token, firm.id)
    )
    assert response.status_code == 200

    text = _text(response.data)
    assert "Second Test Branch" in text
    assert "Plot 9, MIDC, Pune 411019" in text
    assert "27CCCCC2222C1Z3" in text
    assert "SESSION CANCELLED" in text
    assert _lowest_drawn_y(response.data) >= 0


def test_refund_slip_shows_the_allocated_play_time_and_the_typed_reason(client, firms):
    """The plan a cancelled kid was booked into (30/60 min) belongs on the
    slip alongside the free-text reason a manager typed for "Other"."""
    make_user("admin@fkm.in", "super_admin", None)
    customer, child = make_family("9000000302")
    token = login(client, "admin@fkm.in")
    auth = headers(token, firms[0].id)

    created = client.post(
        "/api/checkins",
        json={"customerId": customer.id, "childIds": [child.id], "plannedDuration": 60},
        headers=auth,
    ).get_json()[0]
    assert client.post(
        f"/api/checkins/{created['id']}/cancel",
        json={"reason": "machine down for maintenance", "refundAmount": 0},
        headers=auth,
    ).status_code == 200

    response = client.get(f"/api/checkins/{created['id']}/refund-slip.pdf", headers=auth)
    assert response.status_code == 200

    text = _text(response.data)
    assert "Play Time" in text
    assert "60 Minutes" in text
    assert "machine down for maintenance" in text


def test_documents_still_render_without_a_firm(app):
    """Defensive: a legacy row whose firm can't be resolved must still produce a
    printable document rather than raising."""
    from datetime import datetime

    class _Stub:
        bill_number = "RCPT-LEGACY-1"
        child_name = "Aarav"
        parent_name = "Rahul"
        phone = "9812345678"
        payment_method = "cash"
        base_amount = 250
        extension_amount = 0
        total_amount = 250
        planned_duration = 30
        actual_duration = 32
        extended = False
        extension_payment_method = None
        check_in_time = datetime(2026, 2, 1, 9, 5)
        check_out_time = datetime(2026, 2, 1, 9, 40)
        status = "checked_out"

    pdf = build_receipt_pdf([_Stub()], None, "Reception", None)
    assert pdf.startswith(b"%PDF")
    assert "Funkey Monkey" in _text(pdf)

    slip = build_refund_slip_pdf(_Stub(), None, None, None)
    assert slip.startswith(b"%PDF")


def test_firm_name_is_editable_so_a_registered_name_can_be_set(client, firms):
    """`code` is frozen once bills carry it, but the printed name is not — this
    is how a short display name becomes the full registered one."""
    make_user("admin@fkm.in", "super_admin", None)
    token = login(client, "admin@fkm.in")

    response = client.patch(
        f"/api/firms/{firms[0].id}",
        json={"name": "Funkey Monkey (India) Pvt. Ltd.", "gstin": "27DDDDD3333D1Z7"},
        headers=headers(token),
    )
    assert response.status_code == 200
    assert response.get_json()["name"] == "Funkey Monkey (India) Pvt. Ltd."
    assert db.session.get(Firm, firms[0].id).code == "FKM", "code must stay frozen"

    assert client.patch(
        f"/api/firms/{firms[0].id}", json={"name": "  "}, headers=headers(token)
    ).status_code == 400
