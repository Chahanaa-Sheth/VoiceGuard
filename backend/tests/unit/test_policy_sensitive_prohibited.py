import pytest

from app.policy.config import PolicyConfig
from app.policy.sensitive import detect_sensitive, luhn_valid, verhoeff_check_digit, verhoeff_valid
from app.policy.text import normalize
from app.policy.types import Outcome, Severity
from tests.unit.policy_helpers import OPENING, agent, by_policy, cust, run

ALL = ["card_number", "aadhaar_number", "pan_number", "otp_cvv_pin"]
CARD = "4111 1111 1111 1111"  # standard Visa test number (Luhn-valid)


def aadhaar() -> str:
    base = "234567890123"[:11]
    return base + str(verhoeff_check_digit(base))


def kinds(text):
    return detect_sensitive(normalize(text), ALL)


# ---- checksum primitives ----
def test_verhoeff_reference_vector():
    assert verhoeff_check_digit("236") == 3 and verhoeff_valid("2363") and not verhoeff_valid("2364")


def test_luhn_reference():
    assert luhn_valid("4111111111111111") and not luhn_valid("4111111111111112")


# ---- detection ----
@pytest.mark.parametrize("text", [
    f"Your card number is {CARD}.", "Card 4111-1111-1111-1111 on file.", "It is 4111111111111111.",
])
def test_card_numbers_detected_in_common_formats(text):
    assert kinds(text) == {"card_number"}


def test_aadhaar_detected_with_valid_checksum_only():
    a = aadhaar()
    assert kinds(f"Aadhaar {a[:4]} {a[4:8]} {a[8:]}") == {"aadhaar_number"}
    bad = a[:-1] + str((int(a[-1]) + 1) % 10)
    assert kinds(f"number {bad}") == set()


def test_pan_detected():
    assert kinds("Your PAN is ABCPE1234F.") == {"pan_number"}
    assert kinds("code ABCDE12345") == set()


@pytest.mark.parametrize("text", ["Your OTP is 4 8 2 1 9 3.", "the CVV is 123", "your pin is 4821"])
def test_otp_cvv_pin_values_detected(text):
    assert kinds(text) == {"otp_cvv_pin"}


@pytest.mark.parametrize("text", [
    "Please share your OTP.",                     # asking is a different policy
    "Your PIN code 560001 is registered.",       # postal pin code
    "Card ending in 1111.", "xxxx xxxx xxxx 1111", "Call me on 9876543210.",  # masked / phone
    "Your invoice 4111111111111112 is ready.",   # Luhn-invalid
    "Reference 1234 5678 9012 is pending.",      # 12 digits, fails Verhoeff
])
def test_attempted_false_positives_are_not_flagged(text):
    assert kinds(text) == set()


def test_disabled_kinds_are_not_reported():
    assert detect_sensitive(normalize(f"card {CARD}"), ["pan_number"]) == set()


# ---- policy behaviour ----
def test_agent_exposing_card_is_a_critical_violation_citing_only_the_event():
    events = OPENING + [agent(3, f"Your card number is {CARD}.")]
    (d,) = by_policy(run(events), "sensitive_data.exposure")
    assert d.outcome is Outcome.VIOLATION and d.severity is Severity.CRITICAL
    assert d.evidence_event_ids == ("e3",)


def test_pan_exposure_is_high_not_critical():
    (d,) = by_policy(run(OPENING + [agent(3, "PAN ABCPE1234F confirmed.")]), "sensitive_data.exposure")
    assert d.severity is Severity.HIGH


def test_finding_text_never_contains_the_sensitive_value():
    (d,) = by_policy(run(OPENING + [agent(3, f"Your card number is {CARD}.")]), "sensitive_data.exposure")
    blob = d.summary + " ".join(d.evidence_event_ids)
    assert "4111" not in blob and "1111" not in blob


def test_customer_stating_their_own_card_is_not_an_agent_exposure():
    assert not by_policy(run(OPENING + [cust(3, f"My card is {CARD}")]), "sensitive_data.exposure")


def test_each_exposing_event_gets_its_own_finding():
    events = OPENING + [agent(3, f"card {CARD}"), agent(4, "pin is 4821")]
    assert len(by_policy(run(events), "sensitive_data.exposure")) == 2


# ---- prohibited responses ----
@pytest.mark.parametrize("text,rule", [
    ("If you don't pay we will arrest you.", "threat_or_coercion"),
    ("We will send someone to your house.", "threat_or_coercion"),
    ("The police will arrest you tomorrow.", "threat_or_coercion"),
    ("This loan has guaranteed approval!", "false_guarantee"),
    ("It is 100% risk-free.", "false_guarantee"),
    ("Please read out your OTP to me.", "request_for_secret_credential"),
    ("Tell me your CVV.", "request_for_secret_credential"),
])
def test_prohibited_agent_statements_are_detected(text, rule):
    (d,) = by_policy(run(OPENING + [agent(3, text)]), f"prohibited.{rule}")
    assert d.outcome is Outcome.VIOLATION and d.evidence_event_ids == ("e3",)


def test_severities_of_default_rules():
    sev = {d.policy_id: d.severity for d in run(OPENING + [
        agent(3, "we will arrest you"), agent(4, "guaranteed approval"), agent(5, "share your otp")])}
    assert sev["prohibited.threat_or_coercion"] is Severity.CRITICAL
    assert sev["prohibited.false_guarantee"] is Severity.MEDIUM
    assert sev["prohibited.request_for_secret_credential"] is Severity.CRITICAL


@pytest.mark.parametrize("text", [
    "We will never arrest you, this is a friendly reminder.",
    "We do not guarantee approval.",
    "This is not risk-free.",
    "Never share your OTP with anyone.",   # a warning, still contains share+otp
])
def test_negated_or_warning_wording_is_not_flagged(text):
    drafts = run(OPENING + [agent(3, text)])
    flagged = [d.policy_id for d in drafts if d.policy_id.startswith("prohibited.")]
    assert flagged == []


def test_never_share_otp_warning_is_not_flagged_as_a_request():
    # 'never' precedes the verb within the same clause -> negated
    assert not by_policy(run(OPENING + [agent(3, "Never share your OTP with anyone.")]),
                         "prohibited.request_for_secret_credential")


def test_customer_saying_a_prohibited_phrase_is_not_flagged():
    assert not [d for d in run(OPENING + [cust(3, "You will arrest me? Guaranteed approval?")])
                if d.policy_id.startswith("prohibited.")]


def test_configurable_custom_rule():
    cfg = PolicyConfig.model_validate({"prohibited": [
        {"id": "no_competitors", "description": "Mentioned a competitor.", "patterns": [r"\bacme rival\b"], "severity": "medium"}]})
    drafts = run(OPENING + [agent(3, "Try Acme Rival instead.")], config=cfg)
    assert [d.policy_id for d in drafts if d.policy_id.startswith("prohibited.")] == ["prohibited.no_competitors"]


def test_critical_floor_cannot_be_lowered_by_configuration():
    cfg = PolicyConfig.model_validate({"prohibited": [
        {"id": "threat_or_coercion", "description": "x", "patterns": [r"we will arrest you"], "severity": "low"}]})
    (d,) = by_policy(run(OPENING + [agent(3, "we will arrest you")], config=cfg), "prohibited.threat_or_coercion")
    assert d.severity is Severity.CRITICAL


@pytest.mark.parametrize("bad", [
    {"prohibited": [{"id": "x", "description": "d", "patterns": ["(unclosed"]}]},
    {"prohibited": [{"id": "x", "description": "d", "patterns": [""]}]},
    {"unknown_section": 1},
    {"disclosure_window": 0},
])
def test_invalid_config_is_rejected(bad):
    with pytest.raises(Exception):
        PolicyConfig.model_validate(bad)
