"""Read explicit unit weights without guessing density or package contents."""
from decimal import Decimal
import re

FACTORS = {"kg": Decimal(1), "公斤": Decimal(1), "千克": Decimal(1),
           "t": Decimal(1000), "吨": Decimal(1000), "g": Decimal(".001"), "克": Decimal(".001")}


def weight_per_unit(unit):
    text = re.sub(r"\s+", "", str(unit or "")).lower().replace("＝", "=")
    first, _, second = text.partition("=")

    def mass(value):
        match = re.fullmatch(r"(\d+(?:\.\d+)?)?(kg|公斤|千克|t|吨|g|克)", value)
        if not match:
            return None
        result = Decimal(match[1] or "1") * FACTORS[match[2]]
        return result if result > 0 else None

    known = mass(first)
    if known:
        return known
    # Examples from legacy master data: 1瓶=2公斤, 1瓶=1公斤.
    if re.fullmatch(r"1(?:瓶|袋|桶|包|箱|件|个)", first):
        return mass(second)
    return None
