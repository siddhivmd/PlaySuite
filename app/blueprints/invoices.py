from flask import Blueprint, jsonify

from ..models import CheckinSession, Invoice, to_iso_utc
from ..security import firm_scope, role_required

invoices_bp = Blueprint("invoices", __name__, url_prefix="/api/invoices")


@invoices_bp.route("", methods=["GET"])
@role_required("super_admin", "manager")
def list_invoices():
    # created_at (not id) is the real ordering signal — id.desc() happens to line
    # up with it today since invoices are only ever inserted, but this is correct
    # even if that ever changes (bulk import, backfill, etc).
    invoices = firm_scope(Invoice.query, Invoice).order_by(Invoice.created_at.desc()).all()
    # Scoped as well as the invoices themselves: the bill numbers joined in
    # below come from checkin_sessions, and an unscoped read there would pull
    # rows from other zones to decorate this zone's ledger.
    checkins_by_id = {
        c.id: c for c in firm_scope(CheckinSession.query, CheckinSession).filter(
            CheckinSession.id.in_([i.checkin_id for i in invoices if i.checkin_id])
        ).all()
    }

    result = []
    for inv in invoices:
        data = inv.to_dict()
        checkin = checkins_by_id.get(inv.checkin_id)
        data["billNumber"] = checkin.bill_number if checkin else None
        data["phone"] = checkin.phone if checkin else None
        data["altPhone"] = (checkin.customer.alt_phone or None) if checkin and checkin.customer else None
        # Joined in the same way, for the Return Gift column in History. None
        # when it was never asked (see CheckinSession.return_gift).
        data["returnGift"] = checkin.return_gift if checkin else None
        data["returnGiftName"] = checkin.return_gift_name if checkin else None
        # Same join, for the Socks column -- None when the kid never bought
        # any (see CheckinSession.socks_taken).
        data["socksTaken"] = checkin.socks_taken if checkin else None
        # Same join, for the extra gift sold at check-out and the "Auto" badge
        # on a visit the server checked out (services.auto_checkout).
        data["extraGiftName"] = checkin.extra_gift_name if checkin else None
        data["extraGiftPrice"] = float(checkin.extra_gift_price or 0) if checkin else 0
        data["autoCheckedOut"] = bool(checkin.auto_checked_out) if checkin else False
        # Same join, for History's "Package" badge: play paid from the kid's
        # package (see services.packages), 0 for every visit paid in money.
        data["packageMinutes"] = (checkin.package_minutes or 0) if checkin else 0
        data["packageName"] = checkin.package_name if checkin else None
        # Same join, for History's "Offline" / "Flagged" badges (offline
        # mode, see blueprints.sync).
        data["offline"] = bool(checkin.offline) if checkin else False
        data["syncedAt"] = to_iso_utc(checkin.synced_at) if checkin else None
        data["syncNote"] = checkin.sync_note if checkin else None
        result.append(data)
    return jsonify(result)
