"""Detectors for sensitive data in agent speech. Return KINDS only, never values."""

import re

from app.policy.types import Severity

_CANDIDATE = re.compile(r"(?<!\d)\d(?:[ -]?\d){11,18}(?!\d)")
_PAN = re.compile(r"\b[a-z]{3}[pchfatblj][a-z]\d{4}[a-z]\b")
_SECRET = re.compile(
    r"\b(?:otp|one[- ]time (?:password|pin|passcode|code)|cvv|cvc|pin(?! ?code)|passcode)\b"
    r"[^0-9]{0,30}?(?<!\d)(\d(?:[ -]?\d){2,7})(?!\d)"
)

KIND_SEVERITY = {
    "card_number": Severity.CRITICAL,
    "aadhaar_number": Severity.CRITICAL,
    "otp_cvv_pin": Severity.CRITICAL,
    "pan_number": Severity.HIGH,
}

# Verhoeff checksum (used by Aadhaar numbers).
_D = [[0,1,2,3,4,5,6,7,8,9],[1,2,3,4,0,6,7,8,9,5],[2,3,4,0,1,7,8,9,5,6],[3,4,0,1,2,8,9,5,6,7],
      [4,0,1,2,3,9,5,6,7,8],[5,9,8,7,6,0,4,3,2,1],[6,5,9,8,7,1,0,4,3,2],[7,6,5,9,8,2,1,0,4,3],
      [8,7,6,5,9,3,2,1,0,4],[9,8,7,6,5,4,3,2,1,0]]
_P = [[0,1,2,3,4,5,6,7,8,9],[1,5,7,6,2,8,3,0,9,4],[5,8,0,3,7,9,6,1,4,2],[8,9,1,6,0,4,3,5,2,7],
      [9,4,5,3,1,2,6,8,7,0],[4,2,8,6,5,7,3,9,0,1],[2,7,9,3,8,0,6,4,1,5],[7,0,4,6,9,1,3,2,5,8]]
_INV = [0, 4, 3, 2, 1, 5, 6, 7, 8, 9]


def verhoeff_valid(number: str) -> bool:
    c = 0
    for i, ch in enumerate(reversed(number)):
        c = _D[c][_P[i % 8][int(ch)]]
    return c == 0


def verhoeff_check_digit(number: str) -> int:
    c = 0
    for i, ch in enumerate(reversed(number)):
        c = _D[c][_P[(i + 1) % 8][int(ch)]]
    return _INV[c]


def luhn_valid(number: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(number)):
        d = int(ch)
        if i % 2 == 1:
            d = d * 2 - 9 if d * 2 > 9 else d * 2
        total += d
    return total % 10 == 0


def detect_sensitive(normalized: str, enabled: list[str]) -> set[str]:
    kinds: set[str] = set()
    for m in _CANDIDATE.finditer(normalized):
        digits = re.sub(r"\D", "", m.group())
        if len(digits) == 12 and digits[0] in "23456789" and verhoeff_valid(digits):
            kinds.add("aadhaar_number")
        elif 13 <= len(digits) <= 19 and luhn_valid(digits):
            kinds.add("card_number")
    if _PAN.search(normalized):
        kinds.add("pan_number")
    if _SECRET.search(normalized):
        kinds.add("otp_cvv_pin")
    return {k for k in kinds if k in enabled}
