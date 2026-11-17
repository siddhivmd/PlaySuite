"""Session pricing rules. Only two flat plans exist — 30 and 60 minutes —
with no weekday/weekend split. Prices are per branch."""
from .defaults import get_or_create_system_config

# Sanity ceiling on socks per booking. Not a business rule so much as a guard:
# the quantity arrives from a client, and a typo or a stuck "+" button should be
# refused rather than billed. Nobody buys 51 pairs of socks with one booking.
MAX_SOCKS_QUANTITY = 50


def get_session_price(duration_mins, firm_id):
    config = get_or_create_system_config(firm_id)
    if duration_mins == 30:
        return config.plan_30_price
    return config.plan_60_price


def get_socks_price(firm_id):
    """Price of one pair of socks at this branch."""
    return get_or_create_system_config(firm_id).socks_price


def parse_socks_quantity(raw):
    """Turns a client-supplied socks quantity into a whole number of pairs.

    Returns ``(quantity, error)``, exactly one of which is meaningful. Absent or
    null means none, so every existing client that knows nothing about socks
    keeps working unchanged. Anything else has to be a real integer in range --
    a float, a blank string or a negative is refused rather than coerced,
    because every one of those silently becomes money on a bill.
    """
    if raw is None or raw == "":
        return 0, None
    if isinstance(raw, bool):  # bool is an int subclass; True would read as 1 pair
        return 0, "Please enter the number of pairs of socks as a whole number."
    try:
        quantity = int(raw)
    except (TypeError, ValueError):
        return 0, "Please enter the number of pairs of socks as a whole number."
    # Rejects 1.5 rather than rounding it to a different bill than was quoted.
    if isinstance(raw, float) and raw != quantity:
        return 0, "Please enter the number of pairs of socks as a whole number."
    if quantity < 0:
        return 0, "The number of pairs of socks cannot be negative."
    if quantity > MAX_SOCKS_QUANTITY:
        return 0, f"Please enter no more than {MAX_SOCKS_QUANTITY} pairs of socks."
    return quantity, None


# The sizes socks come in, as the counter names them: by age for kids, and
# Ladies / Gents for the adults who go in with them.
SOCKS_SIZES = ("1-3", "3-7", "7-13", "L", "G")


def parse_socks_sizes(raw, quantity):
    """Turns a client's optional list of socks sizes into the stored
    comma-joined text, one entry per pair that had a size picked.

    Returns ``(text_or_None, error)``. Absent, null or empty means no sizes
    were picked -- every client that predates sizes. More sizes than pairs is
    refused: it would describe socks that were never sold."""
    if raw is None or raw == []:
        return None, None
    if not isinstance(raw, list) or not all(isinstance(v, str) for v in raw):
        return None, "The socks sizes could not be read. Please choose the sizes again."
    sizes = [v.strip() for v in raw]
    if any(v not in SOCKS_SIZES for v in sizes):
        return None, f"Please choose socks sizes from the list ({', '.join(SOCKS_SIZES)})."
    if len(sizes) > quantity:
        return None, "More socks sizes were chosen than pairs of socks. Please check the sizes and the quantity."
    return ",".join(sizes), None
