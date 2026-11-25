"""The birthday invitation card's public link (services.invitations).

``/invite/<token>`` is the page the family and their guests open -- the card,
the party details and a way to save or pass it on -- and
``/invite/<token>.png`` the card itself. No sign-in: the token is long and
unguessable, and it opens nothing but the invitation.
"""
from flask import Blueprint, Response, abort, render_template, request

from ..services import invitations

invitations_bp = Blueprint("invitations", __name__)


@invitations_bp.route("/invite/designs/<design>.png")
def design_preview(design):
    """A sample card in one design (made-up details), for staff choosing."""
    if design not in invitations.DESIGNS:
        abort(404)
    response = Response(invitations.sample_png(design, 360), mimetype="image/png")
    response.headers["Cache-Control"] = "public, max-age=86400"
    return response


@invitations_bp.route("/invite/<token>.png")
def card_image(token):
    found = invitations.find(token)
    if found is None:
        abort(404)
    _, obj, details = found
    if details["cancelled"]:
        abort(410)
    # ?design= previews this card in another design (staff, before sending).
    design = request.args.get("design") or obj.invite_design
    response = Response(invitations.render_card(details, invitations.design_of(design)), mimetype="image/png")
    # Short: the card is drawn again after the party is rescheduled.
    response.headers["Cache-Control"] = "public, max-age=300"
    response.headers["Content-Disposition"] = "inline; filename=birthday-invitation.png"
    return response


@invitations_bp.route("/invite/<token>")
def card_page(token):
    found = invitations.find(token)
    if found is None:
        abort(404)
    _, obj, details = found
    start, end = invitations._hhmm(details["start"]), invitations._hhmm(details["end"])
    return render_template(
        "public/invitation.html", token=token, details=details,
        when=invitations._date_line(details["date"]),
        time=f"{start} – {end}" if start and end else (f"From {start}" if start else ""),
        age_line=invitations._age_line(details["age"]), design=invitations.design_of(obj.invite_design),
    )
