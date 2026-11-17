"""What reception is allowed to type, and what the server does with it.

These rules exist twice — here and in the Android app's
``core/util/Validators.kt`` + ``ui/common/TypedDate.kt`` — so the phone can
reject a bad number without a round trip. Two copies drift, so the cases below
are deliberately mirrored one-for-one by ``ValidationParityTest.kt`` on the app
side: change a rule here and that file has to change with it.

The endpoint tests at the bottom are the ones that matter for the release: a
validator that is right in isolation is worthless if the route calls the wrong
one, or calls none at all.
"""
import pytest

from app.services.validation import (
    is_full_name,
    is_valid_email,
    is_valid_gender,
    is_lookup_phone,
    is_valid_phone,
    parse_dob,
)
from conftest import headers, login, make_user

# Shared with ValidationParityTest.kt — same strings, same verdicts.
VALID_PHONES = ("9876543210", "6000000000", "7012345678", "8888888888")

# "0000000000" moved out of VALID_PHONES: an Indian mobile number begins 6-9, and the old
# "any ten digits" rule took it (and 1234567890) as real. A family saved under one can never
# be reached — it is the key reception looks them up by, and where the receipt is sent.
INVALID_PHONES = (
    "", "987654321", "98765432101", "98765 43210", "+919876543210", "98765abcde",
    "0000000000", "1234567890", "5555555555",
)

# Still findable, though: numbers saved before the rule existed have to stay reachable, so
# lookup only asks "ten digits?". Mirrors Validators.isLookupPhone.
LOOKUP_ONLY_PHONES = ("0000000000", "1234567890", "5555555555")

VALID_NAMES = ("Priya", "Priya Sharma", "Ravi Kumar Nair", "  Priya  ", "O'Brien", "Anne-Marie")
INVALID_NAMES = ("", "   ", "9876543210", "1Priya", "Priya 2", "#Priya")

VALID_EMAILS = ("a@b.co", "shoyeb@idyllicservices.in", "first.last@sub.domain.org")
INVALID_EMAILS = ("", "shoyeb", "shoyeb@", "@idyllic.in", "a b@c.in", "a@b", "a@ b.in")


@pytest.mark.parametrize("value", VALID_PHONES)
def test_a_ten_digit_number_is_a_phone(value):
    assert is_valid_phone(value)


@pytest.mark.parametrize("value", INVALID_PHONES)
def test_anything_but_ten_bare_digits_is_not(value):
    assert not is_valid_phone(value)


@pytest.mark.parametrize("value", LOOKUP_ONLY_PHONES)
def test_a_number_predating_the_rule_can_still_be_looked_up(value):
    """Tightening lookup as well would strand the very records this stops
    anyone from adding more of."""
    assert is_lookup_phone(value)
    assert not is_valid_phone(value)


@pytest.mark.parametrize("value", ("", "987654321", "98765432101", "98765abcde"))
def test_lookup_still_wants_ten_digits(value):
    assert not is_lookup_phone(value)


@pytest.mark.parametrize("value", VALID_NAMES)
def test_a_single_word_is_a_complete_name(value):
    """First+last was dropped: plenty of parents give one name, and refusing it
    stopped a real family from being registered at all."""
    assert is_full_name(value)


@pytest.mark.parametrize("value", INVALID_NAMES)
def test_a_name_cannot_start_a_word_with_a_digit_or_symbol(value):
    assert not is_full_name(value)


@pytest.mark.parametrize("value", VALID_EMAILS)
def test_an_address_with_one_at_and_a_dotted_host_is_an_email(value):
    assert is_valid_email(value)


@pytest.mark.parametrize("value", INVALID_EMAILS)
def test_anything_else_is_not_an_email(value):
    assert not is_valid_email(value)


def test_gender_is_one_of_two_stored_values():
    assert is_valid_gender("Male") and is_valid_gender("Female")
    # Case matters: these are stored verbatim and printed on the kid's row.
    assert not is_valid_gender("male")
    assert not is_valid_gender("Other")
    assert not is_valid_gender("")
    assert not is_valid_gender(None)


# ---------------------------------------------------------------------- dob ---

def test_a_typed_date_of_birth_is_read_as_day_first():
    """Reception types DD/MM/YYYY off a form. 12/04/2019 is 12 April, never
    4 December — the two can only be told apart by this rule, and getting it
    wrong shifts a kid's age by months."""
    parsed = parse_dob("12/04/2019")
    assert (parsed.year, parsed.month, parsed.day) == (2019, 4, 12)


def test_a_stored_iso_date_is_still_read():
    """Every value already in the database is ISO, as is anything an older
    client sends."""
    parsed = parse_dob("2019-04-12")
    assert (parsed.year, parsed.month, parsed.day) == (2019, 4, 12)


def test_the_two_formats_cannot_be_confused_for_each_other():
    # Neither format is a legal reading of the other, so nothing is silently
    # reinterpreted: 2019-04-12 has no DD/MM/YYYY reading and vice versa.
    assert parse_dob("04-12-2019") is None
    assert parse_dob("2019/04/12") is None


def test_a_leap_day_is_accepted_only_in_a_leap_year():
    assert parse_dob("29/02/2020") is not None
    assert parse_dob("29/02/2019") is None


@pytest.mark.parametrize("value", ["", "   ", None, "12/04", "12/04/20", "31/02/2019", "32/01/2019", "abc"])
def test_an_incomplete_or_impossible_date_has_no_reading(value):
    assert parse_dob(value) is None


def test_the_future_is_not_rejected_here_but_at_the_route():
    """``parse_dob`` only parses. "Not tomorrow" is a route rule (and a client
    rule), which is where the test for it lives — worth pinning so nobody
    assumes this function already covers it."""
    assert parse_dob("01/01/2099") is not None


# ---------------------------------------------------------------- the routes ---

def auth_for(client, firms):
    make_user("admin@fkm.in", "super_admin", None)
    return headers(login(client, "admin@fkm.in"), firms[0].id)


def test_registering_a_parent_needs_a_number_but_not_a_name(client, firms):
    """A family is identified by its phone, so a record with only a number is
    complete — the parent's name is captured when they give one."""
    auth = auth_for(client, firms)

    nameless = client.post("/api/customers", json={"name": "", "phone": "9876543210"}, headers=auth)
    assert nameless.status_code == 201, nameless.get_json()

    bad_phone = client.post("/api/customers", json={"name": "Priya", "phone": "98765"}, headers=auth)
    assert bad_phone.status_code == 400
    assert "10-digit" in bad_phone.get_json()["error"]

    bad_name = client.post(
        "/api/customers", json={"name": "9876543210", "phone": "9000000002"}, headers=auth
    )
    assert bad_name.status_code == 400
    assert "parent's name" in bad_name.get_json()["error"]

    bad_email = client.post(
        "/api/customers",
        json={"name": "Priya", "phone": "9000000003", "email": "priya@"},
        headers=auth,
    )
    assert bad_email.status_code == 400
    assert "email" in bad_email.get_json()["error"]

    duplicate = client.post("/api/customers", json={"phone": "9876543210"}, headers=auth)
    assert duplicate.status_code == 409, "one family, one phone number, chain-wide"


def test_registering_a_kid_takes_a_typed_date_and_dob_and_gender_are_optional(client, firms):
    """DOB and gender may be skipped (Oct 2026), but anything typed must still
    be a real date and a real gender."""
    auth = auth_for(client, firms)
    parent = client.post("/api/customers", json={"phone": "9876543210"}, headers=auth).get_json()

    created = client.post(
        "/api/children",
        json={"parentId": parent["id"], "name": "Aarav", "dob": "12/04/2019", "gender": "Male"},
        headers=auth,
    )
    assert created.status_code == 201, created.get_json()
    assert created.get_json()["dob"] == "2019-04-12", "stored and returned as ISO"

    for payload, expected in (
        ({"name": "Aarav", "dob": "31/02/2019", "gender": "Male"}, "DD/MM/YYYY"),
        ({"name": "Aarav", "dob": "01/01/2099", "gender": "Male"}, "future"),
        ({"name": "Aarav", "dob": "12/04/2019", "gender": "Boy"}, "gender"),
        ({"name": "1Aarav", "dob": "12/04/2019", "gender": "Male"}, "child's name"),
        ({"name": "Aarav", "dob": "31/12/1999", "gender": "Male"}, "2000"),
    ):
        response = client.post(
            "/api/children", json={"parentId": parent["id"], **payload}, headers=auth
        )
        assert response.status_code == 400, payload
        assert expected in response.get_json()["error"], payload

    bare = client.post("/api/children", json={"parentId": parent["id"], "name": "Kiara"}, headers=auth)
    assert bare.status_code == 201, bare.get_json()
    assert bare.get_json()["dob"] is None
    assert bare.get_json()["gender"] == "", "blank, never null -- the 1.5 app reads a string"

    # The floor is inclusive — 01/01/2000 itself is a valid DOB.
    on_the_floor = client.post(
        "/api/children",
        json={"parentId": parent["id"], "name": "Ishaan", "dob": "01/01/2000", "gender": "Male"},
        headers=auth,
    )
    assert on_the_floor.status_code == 201, on_the_floor.get_json()


def test_the_same_kid_cannot_be_registered_twice_under_one_number(client, firms):
    """Same name + DOB + gender under the same mobile number is the same kid
    registered again, not a second kid — this used to be silently accepted."""
    auth = auth_for(client, firms)
    parent = client.post("/api/customers", json={"phone": "9876543210"}, headers=auth).get_json()
    payload = {"parentId": parent["id"], "name": "Aarav", "dob": "12/04/2019", "gender": "Male"}

    first = client.post("/api/children", json=payload, headers=auth)
    assert first.status_code == 201

    again = client.post("/api/children", json=payload, headers=auth)
    assert again.status_code == 409
    assert "already registered" in again.get_json()["error"]

    # Case only, otherwise identical — still the same kid.
    same_kid_different_case = client.post(
        "/api/children", json={**payload, "name": "AARAV"}, headers=auth
    )
    assert same_kid_different_case.status_code == 409

    # A genuinely different kid — different name, or different DOB, or
    # different gender — is never blocked by this.
    different_name = client.post(
        "/api/children", json={**payload, "name": "Ishaan"}, headers=auth
    )
    assert different_name.status_code == 201

    different_dob = client.post(
        "/api/children", json={**payload, "dob": "01/01/2020"}, headers=auth
    )
    assert different_dob.status_code == 201

    different_gender = client.post(
        "/api/children", json={**payload, "gender": "Female"}, headers=auth
    )
    assert different_gender.status_code == 201

    # Same kid, different parent — a mobile number is what scopes the
    # duplicate check, not name+DOB+gender on their own.
    other_parent = client.post("/api/customers", json={"phone": "9876543211"}, headers=auth).get_json()
    same_kid_other_number = client.post(
        "/api/children", json={**payload, "parentId": other_parent["id"]}, headers=auth
    )
    assert same_kid_other_number.status_code == 201


def test_a_session_only_takes_a_payment_method_the_books_report_on(client, firms):
    """The Daily Summary splits takings into Cash and UPI and nothing else, so a
    third method would be collected and then never appear in any total."""
    auth = auth_for(client, firms)
    parent = client.post("/api/customers", json={"phone": "9876543210"}, headers=auth).get_json()
    kid = client.post(
        "/api/children",
        json={"parentId": parent["id"], "name": "Aarav", "dob": "12/04/2019", "gender": "Male"},
        headers=auth,
    ).get_json()
    payload = {"customerId": parent["id"], "childIds": [kid["id"]], "plannedDuration": 30}

    refused = client.post(
        "/api/checkins", json={**payload, "paymentMethod": "card"}, headers=auth
    )
    assert refused.status_code == 400
    assert "Cash, UPI" in refused.get_json()["error"]

    # Case and padding are tolerated — the value is normalised, not rejected.
    accepted = client.post(
        "/api/checkins", json={**payload, "paymentMethod": " UPI "}, headers=auth
    )
    assert accepted.status_code == 201, accepted.get_json()
    assert accepted.get_json()[0]["paymentMethod"] == "upi"


def test_the_type_ahead_waits_for_three_characters(client, firms):
    """Register Kid searches as the user types; one or two characters would
    match most of the chain and mean nothing."""
    auth = auth_for(client, firms)
    client.post("/api/customers", json={"name": "Priya", "phone": "9876543210"}, headers=auth)

    assert client.get("/api/customers/search?q=98", headers=auth).get_json() == []
    assert len(client.get("/api/customers/search?q=987", headers=auth).get_json()) == 1
    assert len(client.get("/api/customers/search?q=riy", headers=auth).get_json()) == 1


def test_type_ahead_matches_phone_parent_or_kid_name(client, firms):
    """A phone prefix, a piece of the parent's name or a piece of a kid's name
    all surface the same family."""
    auth = auth_for(client, firms)
    customer = client.post(
        "/api/customers", json={"name": "Priya Sharma", "phone": "9876543210"}, headers=auth
    ).get_json()
    client.post(
        "/api/children",
        json={"parentId": customer["id"], "name": "Aarav", "dob": "2019-05-01", "gender": "Male"},
        headers=auth,
    )

    for q in ("987", "Priya", "sharma", "aar"):
        found = client.get(f"/api/customers/search?q={q}", headers=auth).get_json()
        assert [c["id"] for c in found] == [customer["id"]], q
    assert client.get("/api/customers/search?q=Kumar", headers=auth).get_json() == []


def test_a_same_named_kid_is_blocked_only_at_a_firm_the_family_is_known_to(client, firms):
    """Two different DOB/gender combos are not "the same kid" by the existing
    chain-wide check, but a same-named sibling still clutters *this* firm's
    Customers list once the family has actually checked in here."""
    auth0 = auth_for(client, firms)  # firms[0]
    auth1 = headers(login(client, "admin@fkm.in"), firms[1].id)

    parent = client.post("/api/customers", json={"phone": "9000000010"}, headers=auth0).get_json()
    first = client.post(
        "/api/children",
        json={"parentId": parent["id"], "name": "Aarav", "dob": "12/04/2019", "gender": "Male"},
        headers=auth0,
    )
    assert first.status_code == 201, first.get_json()
    checked_in = client.post(
        "/api/checkins",
        json={"customerId": parent["id"], "childIds": [first.get_json()["id"]], "plannedDuration": 30, "paymentMethod": "cash"},
        headers=auth0,
    )
    assert checked_in.status_code == 201, checked_in.get_json()

    # Same name, deliberately different DOB/gender so the existing chain-wide
    # check (name+dob+gender) does not fire — isolating this new check.
    blocked = client.post(
        "/api/children",
        json={"parentId": parent["id"], "name": "Aarav", "dob": "01/01/2020", "gender": "Female"},
        headers=auth0,
    )
    assert blocked.status_code == 409
    assert "already registered at this branch" in blocked.get_json()["error"]

    # A whitespace/case variant of the same name is caught too.
    blocked_variant = client.post(
        "/api/children",
        json={"parentId": parent["id"], "name": "  AARAV  ", "dob": "02/02/2021", "gender": "Female"},
        headers=auth0,
    )
    assert blocked_variant.status_code == 409

    # A different name is never blocked.
    different_name = client.post(
        "/api/children",
        json={"parentId": parent["id"], "name": "Ishaan", "dob": "03/03/2022", "gender": "Male"},
        headers=auth0,
    )
    assert different_name.status_code == 201, different_name.get_json()

    # This family has never checked in at firms[1] — no list there to clutter.
    allowed_elsewhere = client.post(
        "/api/children",
        json={"parentId": parent["id"], "name": "Aarav", "dob": "04/04/2023", "gender": "Female"},
        headers=auth1,
    )
    assert allowed_elsewhere.status_code == 201, allowed_elsewhere.get_json()
