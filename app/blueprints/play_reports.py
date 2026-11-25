"""The kid's play & nutrition report at check-out (services.play_reports).

Optional: Live Floor offers it once a child is checked out, and the
check-out itself never waits for it. Reception, managers and the Admin can
fill it in, at their own branch only.
"""
from flask import Blueprint, Response, g, jsonify, request

from ..extensions import db
from ..fm_models import PlayReport
from ..models import CheckinSession
from ..security import firm_required, get_scoped, role_required
from ..services import background, play_reports
from ..services.fm_common import FmError

play_reports_bp = Blueprint("play_reports", __name__, url_prefix="/api/play-reports")
DESK = ("super_admin", "manager", "staff")
NOT_FOUND = "This visit could not be found. Please refresh the page and try again."


def _err(exc):
    db.session.rollback()
    body = {"error": exc.message}
    if exc.field:
        body["field"] = exc.field
    return jsonify(body), exc.status


@play_reports_bp.route("/form", methods=["GET"])
@role_required(*DESK)
@firm_required
def form():
    """What the form starts with for ``?checkinId=``."""
    checkin = get_scoped(CheckinSession, request.args.get("checkinId", type=int) or 0)
    if checkin is None:
        return jsonify({"error": NOT_FOUND}), 404
    return jsonify(play_reports.defaults(checkin))


@play_reports_bp.route("", methods=["POST"])
@role_required(*DESK)
@firm_required
def create():
    data = request.get_json(silent=True) or {}
    checkin = get_scoped(CheckinSession, data.get("checkinId") if isinstance(data.get("checkinId"), int) else 0)
    if checkin is None:
        return jsonify({"error": NOT_FOUND}), 404
    try:
        report = play_reports.create(checkin, data, g.current_admin.name or g.current_admin.email)
        live = play_reports.queue_send(report) if data.get("send", True) and (report.phone or "").strip() else False
        db.session.commit()
    except FmError as exc:
        return _err(exc)
    if live:
        background.run_soon(play_reports.send_now, report.id)
    return jsonify(play_reports.to_dict(report)), 201


def _report(report_id):
    return get_scoped(PlayReport, report_id)


@play_reports_bp.route("/<int:report_id>", methods=["GET"])
@role_required(*DESK)
@firm_required
def show(report_id):
    report = _report(report_id)
    if report is None:
        return jsonify({"error": "This report could not be found."}), 404
    return jsonify(play_reports.to_dict(report))


@play_reports_bp.route("/<int:report_id>/report.pdf", methods=["GET"])
@role_required(*DESK)
@firm_required
def pdf(report_id):
    report = _report(report_id)
    if report is None:
        return jsonify({"error": "This report could not be found."}), 404
    return Response(play_reports.build_pdf(report), mimetype="application/pdf",
                    headers={"Content-Disposition": f"inline; filename={report.report_number}.pdf"})


@play_reports_bp.route("/<int:report_id>/send", methods=["POST"])
@role_required(*DESK)
@firm_required
def send(report_id):
    """Sends the report on WhatsApp again."""
    report = _report(report_id)
    if report is None:
        return jsonify({"error": "This report could not be found."}), 404
    try:
        live = play_reports.queue_send(report)
        db.session.commit()
    except FmError as exc:
        return _err(exc)
    if live:
        background.run_soon(play_reports.send_now, report.id)
    return jsonify(play_reports.to_dict(report))
