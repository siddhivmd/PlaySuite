"""The kid's play & nutrition report: filled in at check-out (optional), then
sent to the parent's WhatsApp as a PDF.

Staff ask a few questions -- height, weight, age, boy or girl, daily active
play and screen time, what the child eats and drinks, and sleep. The report
then compares each with published guidance for the child's age:

* **Weight for height** -- BMI-for-age z-score against the WHO Child Growth
  Standards (to 5 years) and the WHO Growth Reference (5-19 years), from the
  WHO's own L, M and S tables (data/who_bmi_lms.json), with the WHO cut-offs.
* **Active play** -- WHO guidelines on physical activity: 180 minutes a day
  of any activity for ages 1-4, an average of 60 minutes a day of moderate
  to vigorous activity for 5-17.
* **Screen time** -- WHO (under 5: none under 2, at most 1 hour at 2-4) and
  the Indian Academy of Pediatrics (under 2 hours of recreational screen time
  at 5-10; balanced, with limits, after that).
* **Sleep** -- WHO for ages 1-4 (11-14 hours at 1-2, 10-13 at 3-4) and the
  American Academy of Sleep Medicine for older children (9-12 hours at 6-12,
  8-10 at 13-18; 10-13 at 5).
* **Eating and drinking** -- simple, widely given guidance: five servings of
  fruit and vegetables a day (WHO), about two cups / 500 ml of milk a day for
  children (ICMR-NIN), plenty of water, and sugary drinks and junk food kept
  occasional (WHO advice to limit free sugars).

It is general guidance for a healthy, active child, not a medical
assessment, and says so on every report.
"""
import io
import json
import math
import os
import secrets
from datetime import datetime

from flask import current_app

from ..extensions import db
from ..fm_models import NotificationLog, PlayReport
from ..models import Child, Firm
from .fm_common import FmError

EVENT = "play_report"
DEFAULT_TEMPLATE = "play_report"
DISCLAIMER = ("This report is general guidance for a healthy, active child, based on WHO and Indian (IAP, ICMR-NIN) "
              "recommendations. It is not a medical assessment. For any concern about your child's growth, weight "
              "or diet, please speak to your paediatrician.")

_LMS = None


def _lms_table():
    global _LMS
    if _LMS is None:
        path = os.path.join(os.path.dirname(__file__), "data", "who_bmi_lms.json")
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
        _LMS = {sex: {int(m): tuple(v) for m, v in raw[sex].items()} for sex in ("boys", "girls")}
    return _LMS


def bmi_z(bmi, sex, age_months):
    """The WHO BMI-for-age z-score (LMS method), or None outside 2-19 years."""
    if not 24 <= age_months <= 228:
        return None
    l_, m_, s_ = _lms_table()["boys" if sex == "boy" else "girls"][age_months]
    if l_ == 0:
        return math.log(bmi / m_) / s_
    return ((bmi / m_) ** l_ - 1) / (l_ * s_)


def _healthy_bmi_range(sex, age_months):
    """The BMI at z = -2 and z = +1 for this age: the healthy band."""
    l_, m_, s_ = _lms_table()["boys" if sex == "boy" else "girls"][age_months]

    def at(z):
        return m_ * (1 + l_ * s_ * z) ** (1 / l_) if l_ else m_ * math.exp(s_ * z)

    return at(-2), at(1)


def weight_status(z, age_months):
    """(key, label, verdict) from the WHO cut-offs for the age."""
    if z is None:
        return "unknown", "Not assessed", "watch"
    if age_months < 61:
        if z > 3:
            return "obese", "Well above the healthy range", "act"
        if z > 2:
            return "overweight", "Above the healthy range", "act"
        if z > 1:
            return "risk_overweight", "Slightly above the healthy range", "watch"
    else:
        if z > 2:
            return "obese", "Well above the healthy range", "act"
        if z > 1:
            return "overweight", "Above the healthy range", "watch"
    if z < -3:
        return "severely_thin", "Well below the healthy range", "act"
    if z < -2:
        return "thin", "Below the healthy range", "act"
    return "healthy", "Healthy weight for height", "good"


# ── Guidance by age ───────────────────────────────────────────────────────

def _activity_target(years):
    return 180 if years < 5 else 60


def _screen_limit(years):
    if years < 2:
        return 0
    if years < 5:
        return 60
    return 120


def _sleep_range(years):
    if years < 3:
        return 11, 14
    if years < 5:
        return 10, 13
    if years < 6:
        return 10, 13
    if years < 13:
        return 9, 12
    return 8, 10


def _water_target(years):
    return 5 if years < 4 else 7 if years < 9 else 8


def assess(r):
    """A finding for each thing the parent could answer (a PlayReport or the
    same fields): {key, title, value, target, verdict, advice}. verdict:
    good | watch | act, or info when it is recorded but cannot be judged
    (BMI without the age or boy/girl). Anything left blank is skipped."""
    years = r.age_months / 12 if r.age_months is not None else None
    out = []
    if r.bmi is not None:
        z = float(r.bmi_z) if r.bmi_z is not None else None
        if z is None or r.age_months is None or r.age_months < 24:
            why = ("BMI-for-age is checked from 2 years of age." if r.age_months is not None and r.age_months < 24
                   else "Add the age and boy or girl to compare with the healthy range for the age.")
            out.append({"key": "weight", "title": "Weight for height (BMI)", "value": f"BMI {float(r.bmi):.1f}",
                        "target": "Healthy range depends on age and boy or girl", "verdict": "info", "advice": why})
        else:
            key, label, verdict = weight_status(z, r.age_months)
            low, high = _healthy_bmi_range(r.sex, r.age_months)
            advice = {
                "healthy": "Growing well for height and age. Keep up the active play and balanced meals.",
                "risk_overweight": "A little above the healthy range. More active play and fewer sugary snacks "
                                   "usually help.",
                "overweight": "Above the healthy range. Daily active play, home-cooked meals and fewer sugary drinks "
                              "and fried snacks help. Please check with your paediatrician.",
                "obese": "Well above the healthy range. Please speak to your paediatrician about a plan for healthy "
                         "eating and activity.",
                "thin": "Below the healthy range. Regular meals with protein (dal, eggs, paneer, milk) and healthy "
                        "snacks help. Please check with your paediatrician.",
                "severely_thin": "Well below the healthy range. Please see your paediatrician soon.",
            }[key]
            out.append({"key": "weight", "title": "Weight for height (BMI)", "value": f"BMI {float(r.bmi):.1f} · {label}",
                        "target": f"Healthy BMI for this age: about {low:.1f} – {high:.1f}", "verdict": verdict,
                        "advice": advice})

    if r.exercise_minutes is not None:
        need = _activity_target(years) if years is not None else 60
        active = r.exercise_minutes
        out.append({
            "key": "activity", "title": "Active play every day", "value": f"{active} min a day",
            "target": f"WHO: {need} min a day" + (" of any active play" if need == 180 else " of moderate-to-vigorous play"),
            "verdict": "good" if active >= need else "watch" if active >= need * 0.5 else "act",
            "advice": ("Great, plenty of active play." if active >= need else
                       f"Try to add {need - active} more minutes of running, jumping, cycling or climbing a day."),
        })

    if r.screen_minutes is not None:
        limit = _screen_limit(years) if years is not None else 120
        screen = r.screen_minutes
        if limit == 0:
            verdict, advice = ("good", "No screen time, as recommended under 2 years.") if screen == 0 else (
                "act", "Screens are not recommended under 2 years. Swap them for reading, songs and play together.")
            target = "WHO: no screen time under 2 years"
        else:
            verdict = "good" if screen <= limit else "watch" if screen <= limit * 1.5 else "act"
            advice = ("Screen time is within the limit." if screen <= limit else
                      f"About {screen - limit} minutes over. Screen-free meals and an hour without screens before "
                      "bed help.")
            target = (f"WHO: at most {limit} min a day" if years is not None and years < 5 else
                      f"IAP: under {limit // 60} hours of recreational screen time a day")
        out.append({"key": "screen", "title": "Screen time", "value": f"{screen} min a day", "target": target,
                    "verdict": verdict, "advice": advice})

    if r.sleep_hours is not None:
        lo, hi = _sleep_range(years) if years is not None else (9, 12)
        sleep = float(r.sleep_hours)
        out.append({
            "key": "sleep", "title": "Sleep", "value": f"{sleep:g} hours a night",
            "target": f"{lo}–{hi} hours" + (" for this age" if years is not None else " (ages 6–12)"),
            "verdict": "good" if lo <= sleep <= hi else "watch" if lo - 1 <= sleep <= hi + 1 else "act",
            "advice": ("Sleeping well." if lo <= sleep <= hi else
                       "A little short of the recommended sleep. A regular bedtime and no screens before bed help."
                       if sleep < lo else "More sleep than usual for this age; mention it to your paediatrician if "
                                          "the child seems tired during the day."),
        })

    if r.fruit_veg_servings is not None:
        fv = r.fruit_veg_servings
        out.append({
            "key": "fruit_veg", "title": "Fruit and vegetables", "value": f"{fv} servings a day", "target": "5 a day",
            "verdict": "good" if fv >= 5 else "watch" if fv >= 3 else "act",
            "advice": ("Excellent, a colourful plate every day." if fv >= 5 else
                       "Add a fruit at breakfast and a vegetable at every meal; cut fruit makes an easy snack."),
        })

    if r.milk_cups is not None:
        milk = r.milk_cups
        out.append({
            "key": "milk", "title": "Milk and dairy", "value": f"{milk} cup{'s' if milk != 1 else ''} a day",
            "target": "ICMR-NIN: about 2 cups (500 ml) a day",
            "verdict": "good" if 2 <= milk <= 4 else "watch",
            "advice": ("Good for strong bones and teeth." if 2 <= milk <= 4 else
                       "Curd, paneer and buttermilk count too." if milk < 2 else
                       "Plenty of milk: make sure it does not replace meals."),
        })

    if r.water_glasses is not None:
        water = r.water_glasses
        wt = _water_target(years) if years is not None else 7
        out.append({
            "key": "water", "title": "Water", "value": f"{water} glasses a day", "target": f"about {wt} glasses a day",
            "verdict": "good" if water >= wt else "watch" if water >= wt - 2 else "act",
            "advice": "Well hydrated." if water >= wt else "Keep a water bottle handy, especially after active play.",
        })

    if r.junk_per_week is not None:
        junk = r.junk_per_week
        out.append({
            "key": "junk", "title": "Sugary drinks and junk food",
            "value": f"{junk} time{'s' if junk != 1 else ''} a week",
            "target": "WHO: limit sugar; keep to a treat once or twice a week",
            "verdict": "good" if junk <= 2 else "watch" if junk <= 4 else "act",
            "advice": ("Treats kept occasional: well done." if junk <= 2 else
                       "Swap colas and packaged snacks for fruit, nuts, makhana or homemade snacks."),
        })
    return out


def score(findings):
    """Healthy habits: how many judged findings are 'good', out of those
    judged (an "info" finding is recorded, not judged)."""
    judged = [f for f in findings if f["verdict"] != "info"]
    return sum(1 for f in judged if f["verdict"] == "good"), len(judged)


# ── Reading the form ──────────────────────────────────────────────────────

def _number(data, key, label, lo, hi, integer=True):
    """An optional number from the form: None when left blank (the parent
    did not know), else checked."""
    raw = data.get(key)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if isinstance(raw, bool):
        raise FmError(f"Please enter {label} as a number.", 400, key)
    try:
        value = float(str(raw).strip())
    except ValueError:
        raise FmError(f"Please enter {label} as a number.", 400, key)
    if not math.isfinite(value) or (integer and value != int(value)):
        raise FmError(f"Please enter {label} as a whole number.", 400, key)
    if not lo <= value <= hi:
        raise FmError(f"Please enter {label} between {lo:g} and {hi:g}, or leave it blank.", 400, key)
    return int(value) if integer else round(value, 1)


def _age_months_from(child, today):
    if child is not None and child.dob:
        months = (today.year - child.dob.year) * 12 + today.month - child.dob.month - (today.day < child.dob.day)
        return months if months >= 0 else None
    if child is not None and child.age:
        return child.age * 12
    return None


def _sex_from(child):
    gender = (child.gender or "").lower() if child is not None else ""
    return {"male": "boy", "female": "girl"}.get(gender)


def defaults(checkin):
    """What the form starts with for this visit's child: name, age, boy or
    girl from the family record, today's play time, the last report's answers
    (so a returning child's habits needn't be typed again) and the fee."""
    from .fm_common import get_settings, ist_today

    child = db.session.get(Child, checkin.child_id)
    months = _age_months_from(child, ist_today())
    last = (PlayReport.query.filter_by(child_id=checkin.child_id).order_by(PlayReport.created_at.desc()).first()
            if checkin.child_id else None)
    if months is None and last is not None and last.age_months is not None:
        months = last.age_months
    out = {
        "checkinId": checkin.id, "childName": checkin.child_name, "parentName": checkin.parent_name,
        "phone": checkin.phone, "sex": _sex_from(child) or (last.sex if last else None),
        "ageYears": months // 12 if months is not None else None,
        "ageMonths": months % 12 if months is not None else None,
        "playMinutes": checkin.actual_duration,
        "fee": int(get_settings(checkin.firm_id).play_report_fee or 0),
    }
    if last:
        out["last"] = {"date": last.created_at.date().isoformat(),
                       "heightCm": float(last.height_cm) if last.height_cm is not None else None,
                       "weightKg": float(last.weight_kg) if last.weight_kg is not None else None}
        out.update({"exerciseMinutes": last.exercise_minutes, "screenMinutes": last.screen_minutes,
                    "fruitVegServings": last.fruit_veg_servings, "waterGlasses": last.water_glasses,
                    "milkCups": last.milk_cups, "junkPerWeek": last.junk_per_week,
                    "sleepHours": float(last.sleep_hours) if last.sleep_hours is not None else None})
    return out


def _report_number(firm):
    stamp = datetime.utcnow().strftime("%y%m%d")
    while True:
        number = f"HR-{firm.code}-{stamp}-{secrets.token_hex(2).upper()}"
        if not PlayReport.query.filter_by(report_number=number).first():
            return number


def create(checkin, data, created_by_name=None):
    """Saves a report for ``checkin`` from the form, and takes the branch's
    report fee (``paymentMethod``) when there is one. Every answer is
    optional; at least one is needed. Not committed."""
    from .fm_common import get_settings, record_payment

    data = data if isinstance(data, dict) else {}
    if checkin.status != "checked_out":
        raise FmError("The play report is filled in at check-out. Please check the child out first.", 409)
    sex = data.get("sex")
    if sex in (None, ""):
        sex = None
    elif sex not in ("boy", "girl"):
        raise FmError("Please choose boy or girl, or leave it blank.", 400, "sex")
    years = _number(data, "ageYears", "the child's age in years", 1, 18)
    months = _number(data, "ageMonths", "the extra months of age", 0, 11) if years is not None else None
    age_months = min(years * 12 + (months or 0), 228) if years is not None else None
    height = _number(data, "heightCm", "the height in cm", 50, 200, integer=False)
    weight = _number(data, "weightKg", "the weight in kg", 5, 150, integer=False)
    fields = {
        "exercise_minutes": _number(data, "exerciseMinutes", "minutes of active play a day", 0, 720),
        "screen_minutes": _number(data, "screenMinutes", "minutes of screen time a day", 0, 960),
        "fruit_veg_servings": _number(data, "fruitVegServings", "servings of fruit and vegetables a day", 0, 20),
        "water_glasses": _number(data, "waterGlasses", "glasses of water a day", 0, 30),
        "milk_cups": _number(data, "milkCups", "cups of milk a day", 0, 10),
        "junk_per_week": _number(data, "junkPerWeek", "times a week of sugary drinks or junk food", 0, 50),
        "sleep_hours": _number(data, "sleepHours", "hours of sleep a night", 4, 16, integer=False),
    }
    if height is None and weight is None and all(v is None for v in fields.values()):
        raise FmError("Please fill in at least one detail (for example height and weight, or daily active play) "
                      "so the report has something to say.", 400, "heightCm")
    bmi = z = None
    if height is not None and weight is not None:
        bmi = weight / (height / 100) ** 2
        if not 8 <= bmi <= 45:
            raise FmError("The height and weight do not look right together. Please check both.", 400, "weightKg")
        if sex and age_months is not None:
            z = bmi_z(bmi, sex, age_months)
    firm = db.session.get(Firm, checkin.firm_id)
    fee = int(get_settings(checkin.firm_id).play_report_fee or 0)
    method = (data.get("paymentMethod") or "").strip().lower() if isinstance(data.get("paymentMethod"), str) else ""
    if fee > 0 and method not in ("cash", "upi", "card"):
        raise FmError(f"The report costs {fm_rupees(fee)}. Please choose how the parent paid: cash, UPI or card.",
                      400, "paymentMethod")
    report = PlayReport(
        firm_id=checkin.firm_id, report_number=_report_number(firm), checkin_id=checkin.id,
        customer_id=checkin.customer_id, child_id=checkin.child_id, child_name=checkin.child_name,
        parent_name=checkin.parent_name or "", phone=checkin.phone or "", sex=sex, age_months=age_months,
        height_cm=height, weight_kg=weight, play_minutes=checkin.actual_duration,
        bmi=round(bmi, 2) if bmi is not None else None, bmi_z=round(z, 2) if z is not None else None,
        bmi_status=weight_status(z, age_months)[0] if z is not None else None,
        fee_amount=fee if fee > 0 else None, fee_method=method if fee > 0 else None,
        created_by_name=created_by_name, **fields,
    )
    db.session.add(report)
    db.session.flush()
    if fee > 0:
        record_payment(firm, source_type="play_report", source_id=report.id, customer_id=checkin.customer_id,
                       method=method, amount=fee, reference=report.report_number,
                       note=f"Play & nutrition report · {checkin.child_name}")
    return report


def fm_rupees(amount):
    from .fm_common import rupees
    return rupees(amount)


def previous(report):
    if not report.child_id:
        return None
    return (PlayReport.query.filter(PlayReport.child_id == report.child_id, PlayReport.id != report.id,
                                    PlayReport.created_at <= report.created_at)
            .order_by(PlayReport.created_at.desc()).first())


def to_dict(report):
    findings = assess(report)
    good, total = score(findings)
    prev = previous(report)
    num = lambda v: float(v) if v is not None else None  # noqa: E731
    return {
        "id": report.id, "reportNumber": report.report_number, "checkinId": report.checkin_id,
        "childName": report.child_name, "sex": report.sex, "ageMonths": report.age_months,
        "heightCm": num(report.height_cm), "weightKg": num(report.weight_kg), "bmi": num(report.bmi),
        "bmiZ": num(report.bmi_z), "bmiStatus": report.bmi_status,
        "playMinutes": report.play_minutes, "findings": findings, "score": {"good": good, "total": total},
        "previous": {"date": prev.created_at.date().isoformat(), "heightCm": num(prev.height_cm),
                     "weightKg": num(prev.weight_kg)} if prev else None,
        "fee": num(report.fee_amount), "feeMethod": report.fee_method,
        "sentStatus": report.sent_status, "sentAt": report.sent_at.isoformat() + "Z" if report.sent_at else None,
        "phone": report.phone, "pdfUrl": f"/api/play-reports/{report.id}/report.pdf",
        "createdAt": report.created_at.isoformat() + "Z" if report.created_at else None,
    }


# ── The PDF ───────────────────────────────────────────────────────────────

_VERDICT = {"good": ("#15803d", "#dcfce7", "On track"), "watch": ("#b45309", "#fef3c7", "Could improve"),
            "act": ("#b91c1c", "#fee2e2", "Needs attention"), "info": ("#475569", "#f1f5f9", "Recorded")}


def _age_text(months):
    years, rest = divmod(months, 12)
    return f"{years} year{'s' if years != 1 else ''}" + (f" {rest} month{'s' if rest != 1 else ''}" if rest else "")


def build_pdf(report):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    from .receipts import _draw_document_header, _wrap_to_width

    firm = db.session.get(Firm, report.firm_id)
    findings = assess(report)
    good, total = score(findings)
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    width, height = A4
    margin = 40
    inner = width - 2 * margin
    when = (report.created_at or datetime.utcnow())
    y = _draw_document_header(c, width, margin, height - margin,
                              f"Play & Nutrition Report · {report.report_number} · {when.strftime('%d %b %Y')}",
                              firm)

    # The child.
    c.setFillColor(colors.HexColor("#5b2bd6"))
    c.setFont("Helvetica-Bold", 20)
    c.drawString(margin, y, report.child_name)
    y -= 18
    c.setFillColor(colors.HexColor("#374151"))
    c.setFont("Helvetica", 10.5)
    who = ", ".join(x for x in (("Boy" if report.sex == "boy" else "Girl") if report.sex else "",
                                    _age_text(report.age_months) if report.age_months is not None else "") if x)
    facts = [x for x in (who,
                         f"Height {float(report.height_cm):g} cm" if report.height_cm is not None else "",
                         f"Weight {float(report.weight_kg):g} kg" if report.weight_kg is not None else "",
                         f"BMI {float(report.bmi):.1f}" if report.bmi is not None else "") if x]
    if report.play_minutes:
        facts.append(f"Played today: {report.play_minutes} min")
    c.drawString(margin, y, "   ·   ".join(facts))
    y -= 14
    prev = previous(report)
    if prev and None not in (report.height_cm, prev.height_cm, report.weight_kg, prev.weight_kg):
        dh = float(report.height_cm) - float(prev.height_cm)
        dw = float(report.weight_kg) - float(prev.weight_kg)
        c.setFillColor(colors.HexColor("#6b7280"))
        c.drawString(margin, y, f"Since {prev.created_at.strftime('%d %b %Y')}: height {dh:+.1f} cm, "
                                f"weight {dw:+.1f} kg")
        y -= 14
    y -= 8

    # Healthy habits score.
    c.setFillColor(colors.HexColor("#f5f3ff"))
    c.roundRect(margin, y - 46, inner, 46, 8, fill=1, stroke=0)
    c.setFillColor(colors.HexColor("#5b2bd6"))
    c.setFont("Helvetica-Bold", 22)
    c.drawString(margin + 14, y - 31, f"{good}/{total}" if total else "—")
    c.setFont("Helvetica-Bold", 11)
    c.setFillColor(colors.HexColor("#1f2937"))
    c.drawString(margin + 74, y - 20, "Healthy habits on track")
    c.setFont("Helvetica", 9.5)
    c.setFillColor(colors.HexColor("#4b5563"))
    summary = ("The details recorded today are below." if not total else
               "Wonderful! Keep it up." if good == total else
               "A great start. The tips below show the easiest next steps." if good >= total - 3 else
               "Small daily changes add up. Start with one or two tips below.")
    c.drawString(margin + 74, y - 35, summary)
    y -= 62

    # Weight band: where the BMI sits against the WHO healthy range.
    if report.bmi_z is not None and report.sex:
        z = max(-3.5, min(3.5, float(report.bmi_z)))
        bar_y, bar_h = y - 18, 12
        bands = [(-3.5, -2, "#fecaca"), (-2, 1, "#bbf7d0"), (1, 2, "#fde68a"), (2, 3.5, "#fecaca")]
        for lo, hi, col in bands:
            x0 = margin + (lo + 3.5) / 7 * inner
            c.setFillColor(colors.HexColor(col))
            c.rect(x0, bar_y, (hi - lo) / 7 * inner, bar_h, fill=1, stroke=0)
        mx = margin + (z + 3.5) / 7 * inner
        c.setFillColor(colors.HexColor("#1f2937"))
        c.circle(mx, bar_y + bar_h / 2, 6, fill=1, stroke=0)
        c.setFont("Helvetica", 7.5)
        c.setFillColor(colors.HexColor("#6b7280"))
        for label, at in (("Below range", -2.75), ("Healthy range", -0.5), ("Above", 1.5), ("Well above", 2.75)):
            text_x = margin + (at + 3.5) / 7 * inner
            c.drawCentredString(text_x, bar_y - 10, label)
        c.setFont("Helvetica", 8)
        c.drawString(margin, bar_y + bar_h + 5, "BMI-for-age compared with WHO growth standards for "
                                                f"{'boys' if report.sex == 'boy' else 'girls'}")
        y = bar_y - 26

    # Each finding.
    for f in findings:
        text_lines = _wrap_to_width(c, f["advice"], "Helvetica", 9, inner - 150)
        block = 30 + 11 * len(text_lines)
        if y - block < 90:
            c.showPage()
            y = height - margin
        fg, bg, label = _VERDICT[f["verdict"]]
        c.setFillColor(colors.HexColor("#f9fafb"))
        c.roundRect(margin, y - block, inner, block, 6, fill=1, stroke=0)
        c.setFillColor(colors.HexColor("#111827"))
        c.setFont("Helvetica-Bold", 10.5)
        c.drawString(margin + 10, y - 14, f["title"])
        c.setFont("Helvetica", 9.5)
        c.setFillColor(colors.HexColor("#374151"))
        c.drawString(margin + 10, y - 26, f["value"])
        c.setFillColor(colors.HexColor("#6b7280"))
        c.setFont("Helvetica", 8.5)
        c.drawRightString(margin + inner - 10, y - 26, f["target"])
        c.setFillColor(colors.HexColor(bg))
        c.roundRect(margin + inner - 100, y - 18, 90, 14, 7, fill=1, stroke=0)
        c.setFillColor(colors.HexColor(fg))
        c.setFont("Helvetica-Bold", 8)
        c.drawCentredString(margin + inner - 55, y - 14, label)
        c.setFillColor(colors.HexColor("#1f2937"))
        c.setFont("Helvetica", 9)
        ty = y - 38
        for line in text_lines:
            c.drawString(margin + 10, ty, line)
            ty -= 11
        y -= block + 5

    # A healthy plate, in a line, and the disclaimer.
    if y < 105:
        c.showPage()
        y = height - margin
    c.setFont("Helvetica-Bold", 10.5)
    c.setFillColor(colors.HexColor("#5b2bd6"))
    c.drawString(margin, y - 6, "A healthy plate for active kids")
    c.setFont("Helvetica", 9)
    c.setFillColor(colors.HexColor("#374151"))
    tips = ("Half the plate fruit and vegetables; a quarter whole grains (roti, rice, millets, oats); a quarter "
            "protein (dal, beans, eggs, paneer, fish, chicken); milk or curd every day; water with every meal. "
            "Eat together, at regular times, and keep fried and sugary food for treats.")
    ty = y - 20
    for line in _wrap_to_width(c, tips, "Helvetica", 9, inner):
        c.drawString(margin, ty, line)
        ty -= 11
    ty -= 8
    c.setFont("Helvetica-Oblique", 7.5)
    c.setFillColor(colors.HexColor("#6b7280"))
    for line in _wrap_to_width(c, DISCLAIMER, "Helvetica-Oblique", 7.5, inner):
        c.drawString(margin, ty, line)
        ty -= 9.5
    c.save()
    return buf.getvalue()


# ── Sending ───────────────────────────────────────────────────────────────

def _live():
    cfg = current_app.config
    return bool(cfg.get("WHATSAPP_TOKEN") and cfg.get("WHATSAPP_PHONE_NUMBER_ID"))


def queue_send(report):
    """Logs the report's WhatsApp message (simulated without a WhatsApp
    account) and marks it. Not committed. Returns True if a live send must
    follow (send_now, run in the background after the commit)."""
    if not (report.phone or "").strip():
        raise FmError("There is no mobile number on this visit to send the report to.", 400)
    live = _live()
    findings = assess(report)
    good, total = score(findings)
    db.session.add(NotificationLog(
        firm_id=report.firm_id, channel="whatsapp", provider="whatsapp" if live else "mock", event=EVENT,
        recipient=report.phone, subject=f"{report.child_name}'s play & nutrition report",
        body=(f"Hello {report.parent_name or 'there'}, here is {report.child_name}'s play & nutrition report from "
              f"today's visit{f' ({good}/{total} healthy habits on track)' if total else ''}. "
              "The PDF has the details and tips."),
        status="queued" if live else "simulated", related_type="play_report", related_id=report.id,
    ))
    report.sent_status = "queued" if live else "simulated"
    report.sent_at = datetime.utcnow()
    return live


def send_now(report_id):
    """Background job: sends the PDF on WhatsApp (a DOCUMENT-header template)."""
    from . import notifications

    report = db.session.get(PlayReport, report_id)
    if report is None:
        return
    row = (NotificationLog.query.filter_by(event=EVENT, related_type="play_report", related_id=report_id,
                                          status="queued").order_by(NotificationLog.id.desc()).first())
    pdf = build_pdf(report)
    filename = f"{report.report_number}.pdf"
    media_id = notifications.upload_whatsapp_document(pdf, filename)
    message_id = None
    if media_id:
        message_id = notifications.send_whatsapp_template(
            report.phone, current_app.config.get("WHATSAPP_PLAY_REPORT_TEMPLATE") or DEFAULT_TEMPLATE,
            params=[report.child_name], header={"type": "document",
                                                "document": {"id": media_id, "filename": filename}})
    report.sent_status = "sent" if message_id else "failed"
    report.whatsapp_message_id = message_id
    if row is not None:
        row.status = report.sent_status
        row.error = None if message_id else "WhatsApp did not accept the play report. Please try again."
    db.session.commit()

