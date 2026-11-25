"""The kid's play & nutrition report at check-out: optional, checked against
WHO growth tables and guidance, saved, and sent to the parent's WhatsApp as a
PDF."""
import os
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from app.extensions import db
from app.fm_models import NotificationLog, PlayReport
from app.models import CheckinSession, Child, Customer
from app.services import play_reports
from tests.conftest import headers, login, make_user

GOOD = {"sex": "boy", "ageYears": 6, "ageMonths": 0, "heightCm": 116, "weightKg": 21, "exerciseMinutes": 75,
        "screenMinutes": 60, "fruitVegServings": 5, "waterGlasses": 7, "milkCups": 2, "junkPerWeek": 1,
        "sleepHours": 10, "paymentMethod": "cash"}


def _visit(firm, status="checked_out", dob=None, gender=""):
    customer = Customer.query.filter_by(phone="9876543210").first()
    if customer is None:
        customer = Customer(name="Rahul Sharma", phone="9876543210")
        db.session.add(customer)
        db.session.flush()
    child = Child(parent_id=customer.id, name="Aarav", dob=dob, gender=gender)
    db.session.add(child)
    db.session.flush()
    now = datetime.utcnow()
    visit = CheckinSession(firm_id=firm.id, customer_id=customer.id, child_id=child.id, child_name="Aarav",
                           bill_number=f"T-{child.id}-{status}",
                           parent_name="Rahul Sharma", phone="9876543210", planned_duration=60,
                           check_in_time=now - timedelta(minutes=70), status=status,
                           check_out_time=now if status == "checked_out" else None,
                           actual_duration=70 if status == "checked_out" else None)
    db.session.add(visit)
    db.session.commit()
    return visit


@pytest.fixture
def desk(client, firms):
    make_user("desk@fm.in", "staff", firms[0].id)
    return headers(login(client, "desk@fm.in"))


def test_who_bmi_z_scores_match_the_published_medians():
    # At the WHO median BMI the z-score is 0; at 6 years for boys that is 15.3.
    assert abs(play_reports.bmi_z(15.3062, "boy", 72)) < 0.01
    assert abs(play_reports.bmi_z(16.6133, "girl", 120)) < 0.01
    assert play_reports.bmi_z(16, "boy", 12) is None  # BMI-for-age applies from 2 years
    assert play_reports.weight_status(0.2, 72)[0] == "healthy"
    assert play_reports.weight_status(1.5, 72)[0] == "overweight"
    assert play_reports.weight_status(1.5, 48)[0] == "risk_overweight"
    assert play_reports.weight_status(2.5, 72)[0] == "obese"
    assert play_reports.weight_status(-2.5, 72)[0] == "thin"


def test_a_report_at_checkout_is_saved_assessed_and_sent(client, firms, desk):
    visit = _visit(firms[0], dob=datetime(2020, 1, 15).date(), gender="Male")
    form = client.get(f"/api/play-reports/form?checkinId={visit.id}", headers=desk).get_json()
    assert form["childName"] == "Aarav" and form["sex"] == "boy" and form["playMinutes"] == 70
    assert form["ageYears"] >= 6

    r = client.post("/api/play-reports", json={"checkinId": visit.id, **GOOD}, headers=desk)
    assert r.status_code == 201, r.get_json()
    data = r.get_json()
    assert data["bmiStatus"] == "healthy" and data["score"] == {"good": 8, "total": 8}
    assert data["sentStatus"] == "simulated"
    log = NotificationLog.query.filter_by(event="play_report").one()
    assert log.recipient == "9876543210" and "Aarav" in log.body

    pdf = client.get(data["pdfUrl"], headers=desk)
    assert pdf.status_code == 200 and pdf.mimetype == "application/pdf" and pdf.data[:4] == b"%PDF"
    out = os.environ.get("PLAY_REPORT_SAMPLE")
    if out:
        open(out, "wb").write(pdf.data)


def test_habits_off_track_get_advice(client, firms, desk):
    visit = _visit(firms[0])
    body = {**GOOD, "weightKg": 30, "exerciseMinutes": 15, "screenMinutes": 240, "fruitVegServings": 1,
            "waterGlasses": 2, "milkCups": 0, "junkPerWeek": 8, "sleepHours": 7.5}
    data = client.post("/api/play-reports", json={"checkinId": visit.id, **body}, headers=desk).get_json()
    verdicts = {f["key"]: f["verdict"] for f in data["findings"]}
    assert data["bmiStatus"] == "obese" and verdicts["weight"] == "act"
    assert verdicts["activity"] == "act" and verdicts["screen"] == "act" and verdicts["junk"] == "act"
    assert verdicts["sleep"] == "act" and verdicts["milk"] == "watch"
    assert data["score"]["good"] == 0
    assert all(f["advice"] for f in data["findings"])


def test_the_form_is_checked_and_only_after_checkout(client, firms, desk):
    visit = _visit(firms[0])
    for bad in ({"sex": "x"}, {"ageYears": 0}, {"ageYears": "six"}, {"heightCm": 20}, {"weightKg": "heavy"},
                {"sleepHours": 30}, {"exerciseMinutes": 1.5}, {"heightCm": 100, "weightKg": 90},
                {"paymentMethod": ""}, {"paymentMethod": "gold"}):
        r = client.post("/api/play-reports", json={"checkinId": visit.id, **GOOD, **bad}, headers=desk)
        assert r.status_code == 400, bad
    playing = _visit(firms[0], status="checked_in")
    assert client.post("/api/play-reports", json={"checkinId": playing.id, **GOOD}, headers=desk).status_code == 409
    assert PlayReport.query.count() == 0


def test_another_branch_cannot_reach_the_visit_or_report(client, firms, desk):
    visit = _visit(firms[0])
    report = client.post("/api/play-reports", json={"checkinId": visit.id, **GOOD}, headers=desk).get_json()
    make_user("other@fm.in", "staff", firms[1].id)
    other = headers(login(client, "other@fm.in"))
    assert client.get(f"/api/play-reports/form?checkinId={visit.id}", headers=other).status_code == 404
    assert client.get(report["pdfUrl"], headers=other).status_code == 404
    assert client.post("/api/play-reports", json={"checkinId": visit.id, **GOOD}, headers=other).status_code == 404


def test_a_second_report_shows_growth_and_reuses_the_last_answers(client, firms, desk):
    visit = _visit(firms[0])
    first = client.post("/api/play-reports", json={"checkinId": visit.id, **GOOD}, headers=desk).get_json()
    later = CheckinSession(firm_id=visit.firm_id, customer_id=visit.customer_id, child_id=visit.child_id,
                           child_name="Aarav", parent_name="Rahul Sharma", phone="9876543210", planned_duration=60,
                           bill_number="T-later", status="checked_out", check_out_time=datetime.utcnow(), actual_duration=55)
    db.session.add(later)
    db.session.commit()
    form = client.get(f"/api/play-reports/form?checkinId={later.id}", headers=desk).get_json()
    assert form["last"]["heightCm"] == 116 and form["exerciseMinutes"] == 75
    second = client.post("/api/play-reports", json={"checkinId": later.id, **GOOD, "heightCm": 119},
                         headers=desk).get_json()
    assert second["previous"]["heightCm"] == 116 and first["id"] != second["id"]


def test_with_whatsapp_set_up_the_pdf_is_sent_as_a_document(client, app, firms, desk):
    app.config.update(WHATSAPP_TOKEN="t", WHATSAPP_PHONE_NUMBER_ID="p")
    visit = _visit(firms[0])
    with patch("app.services.notifications.upload_whatsapp_document", return_value="MEDIA1") as upload, \
            patch("app.services.notifications.send_whatsapp_template", return_value="wamid.1") as send:
        data = client.post("/api/play-reports", json={"checkinId": visit.id, **GOOD}, headers=desk).get_json()
    assert upload.call_args.args[0][:4] == b"%PDF"
    args, kwargs = send.call_args
    assert args[1] == "play_report" and kwargs["params"] == ["Aarav"] and kwargs["header"]["type"] == "document"
    assert db.session.get(PlayReport, data["id"]).sent_status == "sent"


def test_every_answer_is_optional_and_the_report_covers_what_is_known(client, firms, desk):
    visit = _visit(firms[0])
    nothing = client.post("/api/play-reports", json={"checkinId": visit.id, "paymentMethod": "cash"}, headers=desk)
    assert nothing.status_code == 400 and "at least one detail" in nothing.get_json()["error"]
    # Only height and weight: a BMI, recorded but not judged without age and boy/girl.
    r = client.post("/api/play-reports", json={"checkinId": visit.id, "heightCm": 116, "weightKg": 21,
                                               "paymentMethod": "upi"}, headers=desk)
    assert r.status_code == 201, r.get_json()
    data = r.get_json()
    assert [f["key"] for f in data["findings"]] == ["weight"] and data["findings"][0]["verdict"] == "info"
    assert data["score"] == {"good": 0, "total": 0} and data["bmiStatus"] is None
    assert client.get(data["pdfUrl"], headers=desk).status_code == 200
    # Only habits: each one judged, no weight check.
    habits = client.post("/api/play-reports", json={"checkinId": visit.id, "exerciseMinutes": 90, "sleepHours": 7,
                                                    "paymentMethod": "card"}, headers=desk).get_json()
    assert {f["key"]: f["verdict"] for f in habits["findings"]} == {"activity": "good", "sleep": "act"}
    assert habits["score"] == {"good": 1, "total": 2}


def test_the_report_fee_is_collected_and_counted_as_play_takings(client, firms, desk):
    from app.fm_models import Payment
    from app.services import ledger

    visit = _visit(firms[0])
    form = client.get(f"/api/play-reports/form?checkinId={visit.id}", headers=desk).get_json()
    assert form["fee"] == 99
    no_method = {k: v for k, v in GOOD.items() if k != "paymentMethod"}
    refused = client.post("/api/play-reports", json={"checkinId": visit.id, **no_method}, headers=desk)
    assert refused.status_code == 400 and "99" in refused.get_json()["error"]
    data = client.post("/api/play-reports", json={"checkinId": visit.id, **GOOD}, headers=desk).get_json()
    assert data["fee"] == 99 and data["feeMethod"] == "cash"
    payment = Payment.query.filter_by(source_type="play_report", source_id=data["id"]).one()
    assert float(payment.amount) == 99 and payment.method == "cash" and payment.firm_id == firms[0].id
    start, end = ledger.ist_bounds(datetime.utcnow().date() - timedelta(days=1), datetime.utcnow().date() + timedelta(days=1))
    rows = [r for r in ledger.entries(firms[0].id, start, end) if r.get("reference") == data["reportNumber"]]
    assert rows and rows[0]["module"] == "play" and "Play & nutrition report" in rows[0]["description"]


def test_a_free_report_needs_no_payment(client, firms, desk):
    from app.fm_models import FmSettings, Payment
    from app.services.fm_common import get_settings

    get_settings(firms[0].id)
    FmSettings.query.filter_by(firm_id=firms[0].id).update({FmSettings.play_report_fee: 0})
    db.session.commit()
    visit = _visit(firms[0])
    no_method = {k: v for k, v in GOOD.items() if k != "paymentMethod"}
    data = client.post("/api/play-reports", json={"checkinId": visit.id, **no_method}, headers=desk).get_json()
    assert data["fee"] is None and Payment.query.filter_by(source_type="play_report").count() == 0
