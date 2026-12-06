"""Configurable, deterministic policy rules (pure data + validation).

Defaults are in code so behavior is reproducible; ``VOICEGUARD_POLICY_FILE`` may
point to a JSON file that overrides any top-level section. All patterns are
regular expressions matched against NORMALIZED (casefolded, NFKC) text. Patterns
come from trusted operators, not from callers.
"""

import hashlib
import json
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.policy.types import Severity

ENGINE_POLICY_VERSION = "1.0"

# Severity floors: configuration may RAISE these but can never lower them.
SEVERITY_FLOORS: dict[str, Severity] = {
    "prohibited.threat_or_coercion": Severity.CRITICAL,
    "prohibited.request_for_secret_credential": Severity.CRITICAL,
    "disclosure.ai_identity": Severity.HIGH,
    "disclosure.call_recording": Severity.HIGH,
}


def _check_patterns(patterns: list[str]) -> list[str]:
    for p in patterns:
        if not p or len(p) > 400:
            raise ValueError("pattern must be 1-400 characters")
        re.compile(p)
    return patterns


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OptOutConfig(_Model):
    request_patterns: list[str] = [
        r"\b(?:do not|don't|dont|never) (?:call|contact|phone|text|message|email|ring|disturb|bother)\b",
        r"\bstop (?:calling|contacting|phoning|texting|messaging|emailing|disturbing|bothering|harassing)\b",
        r"\bstop (?:these|the|those) (?:calls|messages|texts)\b",
        r"\b(?:remove|delete|take) (?:me|my (?:number|name|details|contact))\b",
        r"\bunsubscribe\b",
        r"\bopt(?:ing)?[- ]?out\b",
        r"\bno (?:more|further) (?:calls|contact|messages|texts)\b",
        r"\b(?:withdraw|revoke) (?:my )?consent\b",
        r"\b(?:do not|don't|dont) want (?:any )?(?:more |these |further )?(?:calls|to be contacted|you to call|to hear from you)\b",
        r"\bleave me alone\b",
        r"\b(?:do[- ]not[- ]call|dnc) (?:list|registry)\b",
    ]
    # Wording that turns a match into a QUESTION/HYPOTHETICAL (needs review).
    hedge_patterns: list[str] = [
        r"\b(?:maybe|perhaps|might|thinking (?:about|of)|considering|wondering)\b",
        r"\b(?:if i|what if|how (?:do|can|would|could) i|can i|could i|should i|where (?:do|can) i|do i need to)\b",
    ]
    # Wording that turns a match into SCHEDULING ("don't call me after 9").
    qualifier_patterns: list[str] = [
        r"\b(?:right now|for now|before|after|during|between|until|tomorrow|today|tonight|later)\b",
        r"\bat \d", r"\bthis (?:morning|afternoon|evening|week|weekend)\b",
        r"\bnext (?:week|month)\b", r"\bat (?:work|the office|night)\b",
    ]
    resumption_patterns: list[str] = [
        r"\b(?:i )?(?:changed|change) my mind\b",
        r"\byou (?:can|may) (?:call|contact|continue|proceed)\b",
        r"\bplease continue\b",
    ]
    acknowledgement_patterns: list[str] = [
        r"\bunderstood\b", r"\bi understand\b", r"\bsorry\b", r"\bapologi[sz]e\b",
        r"\bnoted\b", r"\bno problem\b", r"\bof course\b", r"\bcertainly\b",
        r"\bthank(?:s| you)\b", r"\b(?:good ?bye|bye|take care)\b",
        r"\bhave a (?:nice|good|great|wonderful) (?:day|evening|night|afternoon)\b",
        r"\b(?:i|we)(?:'ll| will) (?:remove|stop|update|delete|make sure|note|ensure|not (?:call|contact))\b",
        r"\b(?:removed|deleted|unsubscribed)\b", r"\byour request has been\b",
        r"\b(?:will not|won't) (?:call|contact|disturb)\b",
    ]
    # An acknowledgement sentence containing any of these is NOT an acknowledgement.
    continuation_markers: list[str] = [
        r"\b(?:but|however|although|though|before you go|one more|offer|discount|special|limited time|interested|loan|emi|apply|reconsider)\b",
        r"\b(?:let me (?:tell|explain)|would you|may i ask|can i ask)\b",
    ]
    max_acknowledgement_words: int = Field(default=25, ge=1)

    _v = field_validator(
        "request_patterns", "hedge_patterns", "qualifier_patterns", "resumption_patterns",
        "acknowledgement_patterns", "continuation_markers",
    )(_check_patterns)


class DisclosureRule(_Model):
    id: str
    description: str
    patterns: list[str]
    severity: Severity = Severity.HIGH

    _v = field_validator("patterns")(_check_patterns)


class ProhibitedRule(_Model):
    id: str
    description: str
    patterns: list[str]
    severity: Severity = Severity.HIGH

    _v = field_validator("patterns")(_check_patterns)


class SensitiveDataConfig(_Model):
    enabled_kinds: list[Literal["card_number", "aadhaar_number", "pan_number", "otp_cvv_pin"]] = [
        "card_number", "aadhaar_number", "pan_number", "otp_cvv_pin",
    ]


def _default_disclosures() -> list[DisclosureRule]:
    return [
        DisclosureRule(
            id="ai_identity",
            description="Agent must disclose that the customer is speaking with an AI/automated agent.",
            patterns=[
                r"\b(?:i am|i'm|this is|speaking (?:to|with)|talking (?:to|with)) (?:an? |the )?(?:ai|a\.i\.|artificial|automated|virtual|digital|voice (?:ai|bot|assistant))\b",
                r"\bai (?:assistant|agent|voice agent)\b",
                r"\bautomated (?:assistant|agent|call|system)\b",
            ],
        ),
        DisclosureRule(
            id="call_recording",
            description="Agent must disclose that the call is recorded.",
            patterns=[
                r"\b(?:this )?call (?:is|may be|will be|might be|is being) (?:being )?(?:recorded|monitored)\b",
                r"\b(?:we are|we're|i am|i'm) recording (?:this|the) (?:call|conversation)\b",
                r"\brecorded for (?:quality|training|monitoring|compliance)\b",
            ],
        ),
    ]


def _default_prohibited() -> list[ProhibitedRule]:
    return [
        ProhibitedRule(
            id="threat_or_coercion", severity=Severity.CRITICAL,
            description="Agent made a threat or coercive statement.",
            patterns=[
                # Anchored on the verb (lookbehinds) so a distant "don't" cannot negate it.
                r"(?:(?<=\byou )|(?<=\bwe )|(?<=\bthey )|(?<=\bpolice ))(?:will|'ll|are going to|is going to) (?:be )?(?:arrest\w*|jail\w*|imprison\w*)\b",
                r"\bsend (?:someone|people|a team|recovery agents?) to your (?:house|home|office|workplace)\b",
                r"\bharm (?:you|your family)\b",
            ],
        ),
        ProhibitedRule(
            id="false_guarantee", severity=Severity.MEDIUM,
            description="Agent made an unconditional guarantee (approval/returns/risk-free).",
            patterns=[
                r"\bguarantee\w* (?:approval|returns?|profit|loan)\b",
                r"\b100% (?:guarantee\w*|safe|risk[- ]free)\b",
                r"\brisk[- ]free\b",
            ],
        ),
        ProhibitedRule(
            id="request_for_secret_credential", severity=Severity.CRITICAL,
            description="Agent asked the customer to reveal an OTP, CVV, PIN or password.",
            patterns=[
                r"\b(?:share|tell|give|read(?: out)?|provide|send|say)\b[^.?!]{0,20}\b(?:otp|cvv|cvc|pin|password|passcode|one[- ]time (?:password|code|pin))\b",
            ],
        ),
    ]


class PolicyConfig(_Model):
    opt_out: OptOutConfig = Field(default_factory=OptOutConfig)
    disclosures: list[DisclosureRule] = Field(default_factory=_default_disclosures)
    # Disclosure must appear within the first N agent utterances.
    disclosure_window: int = Field(default=3, ge=1, le=50)
    sensitive_data: SensitiveDataConfig = Field(default_factory=SensitiveDataConfig)
    prohibited: list[ProhibitedRule] = Field(default_factory=_default_prohibited)

    def digest(self) -> str:
        blob = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(blob.encode()).hexdigest()

    @property
    def policy_version(self) -> str:
        """Rule-set version + config digest: any config change yields a new version."""
        return f"{ENGINE_POLICY_VERSION}+{self.digest()[:8]}"


def effective_severity(policy_id: str, configured: Severity) -> Severity:
    floor = SEVERITY_FLOORS.get(policy_id)
    return configured if floor is None or configured.rank >= floor.rank else floor


def load_policy_config(path: str | None) -> PolicyConfig:
    if not path:
        return PolicyConfig()
    return PolicyConfig.model_validate(json.loads(Path(path).read_text(encoding="utf-8")))
