"""Employee Detail Form: the fields that must be filled (S, 2026-12-24).

The form page marks them with a *; it reads the list from here. Visa and Emirates ID details are not known when the
person joins, so they are not in it. The home country bank details are mandatory only for workers (SPW) and home staff
(SPP). Whether someone is SPE, SPW or SPP is chosen when they move to E-Visa, so before that the form can be saved
without the bank details, and the move is what needs them.
"""

from typing import Any

Fields = tuple[tuple[str, str], ...]  # field, the name used in messages

REQUIRED: Fields = (
    ("date_of_birth", "date of birth"),
    ("gender", "gender"),
    ("marital_status", "marital status"),
    ("emergency_contact_1", "emergency number 1"),
    ("home_address", "home address"),
    ("home_city_country", "pin code, city and country"),
    ("passport_expiry", "passport expiry date"),
)
HOME_BANK: Fields = (
    ("home_bank_account_no", "home country bank account number"),
    ("home_bank_name", "home country bank name"),
    ("home_bank_code", "home country bank IFSC / SWIFT / routing code"),
)
HOME_BANK_CATEGORIES = ("B", "C")  # SPW and SPP


def required(category: str) -> Fields:
    """The mandatory fields for someone of this category ("" = not chosen yet)."""
    return REQUIRED + HOME_BANK if category in HOME_BANK_CATEGORIES else REQUIRED


def missing(form: dict[str, Any], fields: Fields) -> list[str]:
    """The names of the fields still empty."""
    return [label for field, label in fields if not form.get(field)]
