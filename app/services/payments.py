"""How a bill was paid: cash, UPI, or Cash + UPI ("split").

A split payment stores only its UPI part; the cash part is whatever is left of
the amount. Storing one figure rather than two means the parts can never stop
adding up to the bill — and a bill that grows later (an extension, socks added
mid-play) still balances, the extra simply landing on its own method.

Every report that shows cash and UPI separately goes through ``cash_upi`` so
the Daily Summary, the monthly report, the receipt and the dashboards all
agree on where a split bill's money went.
"""

PAYMENT_METHODS = ("cash", "upi", "split")
# Methods recorded only by the Funkey Monkey modules; counted as neither cash nor UPI.
NON_CASH_METHODS = ("card", "online")
SPLIT = "split"
ERROR = "Please choose a payment method: Cash, UPI or Cash + UPI."

_LABELS = {"cash": "Cash", "upi": "UPI", "split": "Cash + UPI"}


class SplitAmountError(ValueError):
    """The UPI part of a Cash + UPI payment doesn't fit inside the amount."""


def read_upi_amount(data, key="upiAmount"):
    """The UPI part a client sent, as a float, or None when it sent none.
    Raises SplitAmountError for anything that is not a number."""
    value = data.get(key)
    if value is None or value == "":
        return None
    try:
        amount = float(value)
    except (TypeError, ValueError):
        raise SplitAmountError("Please enter the UPI amount as a number.")
    if amount != amount or amount in (float("inf"), float("-inf")):
        raise SplitAmountError("Please enter the UPI amount as a number.")
    return round(amount, 2)


def split_upi(method, upi_amount, total, *, lenient=False):
    """The UPI part to store for a payment of ``total`` by ``method``: None
    unless it is a split.

    A split needs both parts: the UPI part must be more than 0 and less than
    the amount. ``lenient`` (offline sync, where the money has already changed
    hands) clamps instead of refusing. A split of nothing (a visit the package
    paid for in full) stores 0."""
    if method != SPLIT:
        return None
    total = round(float(total or 0), 2)
    if total <= 0:
        return 0.0
    if upi_amount is None:
        if lenient:
            return 0.0
        raise SplitAmountError("For Cash + UPI, please enter how much was paid by UPI.")
    upi = round(float(upi_amount), 2)
    if lenient:
        return min(max(upi, 0.0), total)
    if upi <= 0 or upi >= total:
        raise SplitAmountError(
            f"For Cash + UPI, the UPI part must be more than Rs. 0 and less than Rs. {total:.0f}. "
            "Please correct the UPI amount."
        )
    return upi


def apportion(upi_total, amounts):
    """Spreads a bill's UPI part across its rows (one per kid), filling each
    row before the next, so every row's part fits inside its own amount."""
    left = float(upi_total or 0)
    parts = []
    for amount in amounts:
        part = round(min(left, float(amount or 0)), 2)
        parts.append(part)
        left = round(left - part, 2)
    return parts


def _upi_of(method, amount, stored_upi):
    if amount <= 0:
        return 0.0
    if method == "upi":
        return amount
    if method == SPLIT:
        return min(max(float(stored_upi or 0), 0.0), amount)
    return 0.0


def cash_upi(checkin, amount=None):
    """``(cash, upi)`` of a visit's money: the bill by the visit's own method,
    an extension and an extra gift each by the method they were paid by.

    ``amount`` (a cancelled visit's kept money) scales both parts down to it,
    keeping their proportions."""
    paid = float(checkin.paid_amount or 0)
    extension = float(checkin.extension_amount or 0) if checkin.extended else 0.0
    extension = min(extension, paid)
    # Rows from before extension_payment_method existed were counted by the
    # visit's own method, and still are.
    extension_method = checkin.extension_payment_method or checkin.payment_method
    upi = _upi_of(extension_method, extension, getattr(checkin, "extension_upi_amount", None))
    # An extra gift sold at check-out is paid by its own method too.
    gift = min(float(getattr(checkin, "extra_gift_price", 0) or 0), paid - extension)
    gift_method = getattr(checkin, "extra_gift_payment_method", None) or checkin.payment_method
    upi += _upi_of(gift_method, gift, getattr(checkin, "extra_gift_upi_amount", None))
    upi += _upi_of(checkin.payment_method, paid - extension - gift, getattr(checkin, "upi_amount", None))
    # Card / online money (gate tickets sold at the Funkey Monkey counter) is
    # neither cash nor UPI: it is left out of both, never counted as cash.
    other = 0.0
    for method, part in ((extension_method, extension), (gift_method, gift),
                         (checkin.payment_method, paid - extension - gift)):
        if method in NON_CASH_METHODS and part > 0:
            other += part
    cash = paid - upi - other
    if amount is not None:
        ratio = (float(amount) / paid) if paid > 0 else 0.0
        cash, upi = cash * ratio, upi * ratio
    return round(cash, 2), round(upi, 2)


def purchase_cash_upi(purchase):
    """``(cash, upi)`` of a package sale."""
    price = float(purchase.price_paid or 0)
    upi = _upi_of(purchase.payment_method, price, getattr(purchase, "upi_amount", None))
    return round(price - upi, 2), round(upi, 2)


def rupees(amount):
    amount = float(amount or 0)
    return f"Rs. {amount:.0f}" if amount == int(amount) else f"Rs. {amount:.2f}"


def label(method, cash=None, upi=None):
    """"Cash", "UPI", or "Cash Rs. 200 + UPI Rs. 100" when the parts are known."""
    method = (method or "cash").lower()
    if method == SPLIT and cash is not None and upi is not None:
        return f"Cash {rupees(cash)} + UPI {rupees(upi)}"
    return _LABELS.get(method, method.upper())
