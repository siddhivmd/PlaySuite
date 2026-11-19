"""Simplifications from the proposal review: one way in (Ticket Counter +
Gate), no hour packages page, no free return gift at exit, and socks/gifts
sold at the till under Retail -> "Merchandise & gifts"."""
from app.extensions import db
from app.fm_models import Product, ProductCategory
from app.services import gate
from app.services.fm_seed import MERCH_AND_GIFTS, ensure_merch_and_gifts
from tests.test_fm_gate import fkm, scan, sell, sign_waiver, staff  # noqa: F401


def test_old_pages_go_to_their_new_homes(client):
    assert client.get("/admin").headers["Location"].endswith("/admin/ticket-counter")
    assert client.get("/admin/packages").headers["Location"].endswith("/admin/memberships")
    assert client.get("/admin/inventory").headers["Location"].endswith("/admin/products")
    assert client.get("/admin/messages").headers["Location"].endswith("/admin/overview")
    menu = client.get("/admin/ticket-counter").get_data(as_text=True)
    for gone in ("Quick Check-in", "Hour Packages", "Gifts &amp; Socks", "Gate Scanner", 'href="/admin/messages"'):
        assert gone not in menu, gone


def test_no_free_return_gift_question_at_the_gate(client, fkm, staff):  # noqa: F811
    sign_waiver(client)
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    assert scan(client, staff, ticket["ticketNumber"], "in")["result"] == "valid"
    out = scan(client, staff, ticket["ticketNumber"], "out")
    assert out["result"] == "exit" and out.get("giftQuestion") is None


def test_socks_and_gifts_sit_in_merchandise_and_gifts(app, fkm):  # noqa: F811
    target = ProductCategory.query.filter_by(firm_id=fkm.id, name=MERCH_AND_GIFTS, kind="retail").one()
    names = {p.name for p in Product.query.filter_by(category_id=target.id)}
    assert {"Grip Socks (Kids)", "Grip Socks (Adult)", "Return Gift Pack", "Funkey Monkey T-shirt"} <= names
    assert not ProductCategory.query.filter_by(firm_id=fkm.id, name="Gifts", active=True).first()


def test_an_existing_branch_is_moved_over(app, fkm):  # noqa: F811
    # The old layout: Gifts, Merchandise and Accessories (with socks).
    target = ProductCategory.query.filter_by(firm_id=fkm.id, name=MERCH_AND_GIFTS).one()
    target.name = "Merchandise"
    gifts = ProductCategory(firm_id=fkm.id, name="Gifts", kind="retail", emoji="🎁")
    db.session.add(gifts)
    db.session.flush()
    socks = Product.query.filter_by(firm_id=fkm.id, name="Grip Socks (Kids)").one()
    hamper = Product.query.filter_by(firm_id=fkm.id, name="Birthday Gift Hamper").one()
    clips = Product.query.filter_by(firm_id=fkm.id, name="Hair Clips Set").one()
    accessories = clips.category_id
    socks.category_id, hamper.category_id = accessories, gifts.id
    db.session.commit()

    ensure_merch_and_gifts(fkm.id)
    ensure_merch_and_gifts(fkm.id)  # safe to run twice
    target = ProductCategory.query.filter_by(firm_id=fkm.id, name=MERCH_AND_GIFTS).one()
    assert socks.category_id == target.id and hamper.category_id == target.id
    assert clips.category_id == accessories          # not socks, not a gift: stays
    assert db.session.get(ProductCategory, gifts.id).active is False


def test_gift_question_switch_is_off():
    assert gate.FREE_RETURN_GIFTS is False
