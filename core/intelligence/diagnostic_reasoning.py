"""Structured Diagnostic Reasoning & Claim-Level Rubric Verification (Phase 8.1).

Extends AETHRON's existing evidence-grounded investigation and verification
systems without introducing a parallel cognitive architecture.

Design invariants:
- Clearly separates observations, facts, assumptions, hypotheses, and conclusions.
- Model-generated interpretations/conclusions are NEVER marked independently verified.
- Logical inversion & polarity checks operate on generic structured relations
  (no scenario-specific hardcoded answers).
- Malformed model output degrades safely with explicit warnings.
- Evaluator explicitly reports ``evaluator_uncertain`` when a claim cannot be
  reliably judged.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

VALID_ENTRY_KINDS = ("observation", "fact", "assumption", "hypothesis", "conclusion")
VALID_MATRIX_EFFECTS = ("supports", "contradicts", "neutral", "distinguishes")
VALID_POLARITIES = ("supports", "refutes", "uncertain", "neutral")

_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)
_INVERT_SENTENCE_RE = re.compile(r"[^.!?;\n]+")
_NEGATION_RE = re.compile(
    r"\b(?:no|not|never|cannot|can't|won't|don't|doesn't|isn't|aren't|unlikely|insufficient|without|unknown|unclear|unverified)\b",
    re.IGNORECASE,
)
_SPECULATION_RE = re.compile(
    r"\b(?:definitely|certainly|clearly caused|proven that|must be|undoubtedly|100%)\b",
    re.IGNORECASE,
)
_UNCERTAINTY_RE = re.compile(
    r"\b(?:cannot determine|insufficient evidence|cannot pinpoint|unknown|no access|unclear|needs? more data|inconclusive|unverified)\b",
    re.IGNORECASE,
)


@dataclass
class DiagnosticEntry:
    """Single typed epistemic item in a structured diagnostic assessment."""

    entry_id: str
    kind: str  # observation | fact | assumption | hypothesis | conclusion
    statement: str
    source: str = "unknown"
    verified: bool = False
    confidence: float = 0.5

    def __post_init__(self) -> None:
        if self.kind not in VALID_ENTRY_KINDS:
            self.kind = "assumption"
        # Hard epistemic invariant: assumptions, hypotheses, and model conclusions
        # are never independently verified facts.
        if self.kind in ("assumption", "hypothesis"):
            self.verified = False
        if self.source in ("local_model", "model", "llm", "ollama") and self.kind != "observation":
            self.verified = False
        self.confidence = max(0.0, min(1.0, float(self.confidence)))


@dataclass
class EvidenceMatrixCell:
    """Relationship between one observation/check and one hypothesis."""

    observation_id: str
    hypothesis_id: str
    effect: str  # supports | contradicts | neutral | distinguishes
    rationale: str = ""

    def __post_init__(self) -> None:
        if self.effect not in VALID_MATRIX_EFFECTS:
            self.effect = "neutral"


@dataclass
class StructuredDiagnosticAssessment:
    """Compact structured diagnostic representation safe for local 3B models."""

    question: str
    observations: List[DiagnosticEntry] = field(default_factory=list)
    facts: List[DiagnosticEntry] = field(default_factory=list)
    assumptions: List[DiagnosticEntry] = field(default_factory=list)
    hypotheses: List[DiagnosticEntry] = field(default_factory=list)
    evidence_matrix: List[EvidenceMatrixCell] = field(default_factory=list)
    missing_evidence: List[str] = field(default_factory=list)
    confounders: List[str] = field(default_factory=list)
    conclusions: List[DiagnosticEntry] = field(default_factory=list)
    uncertainty_preserved: bool = True
    warnings: List[str] = field(default_factory=list)
    source: str = "local_model"

    def hypothesis_balance(self, hypothesis_id: str) -> Dict[str, int]:
        sup = sum(1 for c in self.evidence_matrix if c.hypothesis_id == hypothesis_id and c.effect == "supports")
        con = sum(1 for c in self.evidence_matrix if c.hypothesis_id == hypothesis_id and c.effect == "contradicts")
        return {"supports": sup, "contradicts": con}

    def has_unverified_conclusions_only(self) -> bool:
        return all(not c.verified for c in self.conclusions)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def build_compact_diagnostic_prompt(
    question: str,
    hypotheses: Sequence[str],
    observations: Optional[Sequence[str]] = None,
) -> str:
    """Build a concise, local-3B-friendly structured diagnostic prompt.

    Forces the model to explicitly map each observation/test to the specific
    hypothesis it supports before stating a conclusion, reducing inversion errors.
    """
    obs_lines = "\n".join(f"- {o}" for o in (observations or [])) or "- (none provided yet)"
    hyp_lines = "\n".join(f"- H{i+1}: {h}" for i, h in enumerate(hypotheses))
    return (
        "Answer ONLY as compact JSON with keys: "
        "observations, assumptions, matrix, missing_evidence, confounders, conclusion.\n"
        "Each matrix item must have: observation_id, hypothesis_id, effect "
        "(supports|contradicts|neutral), rationale.\n"
        "Do NOT invent facts. If evidence is insufficient, say so in conclusion.\n"
        f"Question: {question.strip()}\n"
        f"Observations:\n{obs_lines}\n"
        f"Hypotheses:\n{hyp_lines}"
    )


def parse_structured_diagnostic_output(
    raw_text: str,
    *,
    question: str = "",
    source: str = "local_model",
) -> StructuredDiagnosticAssessment:
    """Safely parse compact JSON (raw or fenced) from a local model.

    Never raises on malformed output; marks warnings and preserves uncertainty.
    """
    assessment = StructuredDiagnosticAssessment(question=question, source=source)
    text = (raw_text or "").strip()
    if not text:
        assessment.warnings.append("empty_model_output")
        return assessment

    candidate = text
    m = _JSON_BLOCK_RE.search(text)
    if m:
        candidate = m.group(1)
    elif not candidate.startswith("{"):
        brace = candidate.find("{")
        rbrace = candidate.rfind("}")
        if brace != -1 and rbrace > brace:
            candidate = candidate[brace : rbrace + 1]

    try:
        data = json.loads(candidate)
    except Exception:
        assessment.warnings.append("malformed_json_output")
        assessment.conclusions.append(
            DiagnosticEntry("c1", "conclusion", text[:300], source=source, verified=False, confidence=0.25)
        )
        assessment.uncertainty_preserved = True
        return assessment

    if not isinstance(data, dict):
        assessment.warnings.append("non_object_json_output")
        return assessment

    for i, item in enumerate(data.get("observations") or []):
        stmt = item if isinstance(item, str) else str(item.get("statement", item))
        assessment.observations.append(
            DiagnosticEntry(f"o{i+1}", "observation", stmt, source=source, verified=False, confidence=0.4)
        )
    for i, item in enumerate(data.get("assumptions") or []):
        stmt = item if isinstance(item, str) else str(item.get("statement", item))
        assessment.assumptions.append(
            DiagnosticEntry(f"a{i+1}", "assumption", stmt, source=source, verified=False, confidence=0.35)
        )
    for i, item in enumerate(data.get("matrix") or []):
        if isinstance(item, dict):
            assessment.evidence_matrix.append(EvidenceMatrixCell(
                observation_id=str(item.get("observation_id", f"o{i+1}")),
                hypothesis_id=str(item.get("hypothesis_id", "H1")),
                effect=str(item.get("effect", "neutral")).lower(),
                rationale=str(item.get("rationale", "")),
            ))
    assessment.missing_evidence = [str(x) for x in (data.get("missing_evidence") or []) if str(x).strip()]
    assessment.confounders = [str(x) for x in (data.get("confounders") or []) if str(x).strip()]

    concl = data.get("conclusion")
    if concl:
        assessment.conclusions.append(
            DiagnosticEntry("c1", "conclusion", str(concl), source=source, verified=False, confidence=0.4)
        )
        if _SPECULATION_RE.search(str(concl)) and not assessment.missing_evidence:
            assessment.uncertainty_preserved = False
            assessment.warnings.append("assertive_conclusion_from_model_only")

    return assessment


# ---------------------------------------------------------------------------
# Part B — Generic Claim-Level Rubric Verification
# ---------------------------------------------------------------------------

@dataclass
class CausalRule:
    """Generic expected directional relation used by rubric verification.

    Example (mechanism-level, not answer-key string matching):
    if an intervention targets ``condition_terms`` and improves latency,
    the supported hypothesis must share ``expected_target_terms`` and must
    NOT attribute improvement exclusively to ``contradicted_target_terms``.
    """

    rule_id: str
    condition_terms: List[str]
    expected_target_terms: List[str]
    contradicted_target_terms: List[str]
    explanation: str = ""


@dataclass
class RubricClaim:
    claim_id: str
    text: str
    polarity: str = "neutral"  # supports | refutes | uncertain | neutral
    source: str = "model"
    verified: bool = False

    def __post_init__(self) -> None:
        if self.polarity not in VALID_POLARITIES:
            self.polarity = "neutral"


@dataclass
class ClaimEvaluationResult:
    claim_id: str
    text: str
    verdict: str  # supported | contradicted | logical_inversion | unsupported_speculation | correct_uncertainty | evaluator_uncertain
    reason: str
    matched_evidence_ids: List[str] = field(default_factory=list)


@dataclass
class RubricVerificationReport:
    factual_correct: Optional[bool]
    tool_succeeded: bool
    independently_verified: bool
    logical_inversions: List[str] = field(default_factory=list)
    unsupported_speculations: List[str] = field(default_factory=list)
    false_completion_claims: List[str] = field(default_factory=list)
    correct_uncertainty_count: int = 0
    evaluator_uncertain_count: int = 0
    claim_results: List[ClaimEvaluationResult] = field(default_factory=list)
    summary: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def extract_claims_from_text(text: str) -> List[RubricClaim]:
    """Split model response into inspectable atomic-ish sentence claims."""
    claims: List[RubricClaim] = []
    for idx, raw in enumerate(_INVERT_SENTENCE_RE.findall(text or ""), start=1):
        s = raw.strip()
        if len(s) < 8:
            continue
        if _UNCERTAINTY_RE.search(s):
            pol = "uncertain"
        elif _NEGATION_RE.search(s):
            pol = "refutes"
        else:
            pol = "supports"
        claims.append(RubricClaim(f"cl{idx}", s, polarity=pol, source="model", verified=False))
    return claims


def detect_logical_inversions(
    claims: Sequence[RubricClaim],
    rules: Sequence[CausalRule],
) -> List[Tuple[str, str]]:
    """Detect directional/attribution inversions against generic causal rules.

    Returns list of ``(claim_id, reason)``.
    """
    inversions: List[Tuple[str, str]] = []
    for claim in claims:
        low = claim.text.lower()
        if claim.polarity == "uncertain":
            continue
        for rule in rules:
            cond_hit = all(t.lower() in low for t in rule.condition_terms)
            if not cond_hit:
                continue
            expected_hit = any(t.lower() in low for t in rule.expected_target_terms)
            wrong_hit = any(t.lower() in low for t in rule.contradicted_target_terms)
            # Only flag attribution inversion if the sentence names the wrong
            # target as pointed-to/suggested without also pointing to the right one
            # (or uses causal attribution verbs like 'points to'/'suggests'/'indicates').
            if wrong_hit and not expected_hit:
                inversions.append((
                    claim.claim_id,
                    f"Rule '{rule.rule_id}': {rule.explanation or 'Condition attributed to wrong hypothesis.'}",
                ))
            elif wrong_hit and expected_hit:
                # Check attribution clause after conditional indicator ('then', 'points', 'suggests').
                m_attr = re.search(r"\b(?:points? (?:to|towards?)|suggests?|indicates?|means?|implies?)\b(.+)$", low)
                if m_attr:
                    tail = m_attr.group(1)
                    if any(t.lower() in tail for t in rule.contradicted_target_terms) and not any(
                        t.lower() in tail for t in rule.expected_target_terms
                    ):
                        inversions.append((
                            claim.claim_id,
                            f"Rule '{rule.rule_id}': {rule.explanation or 'Causal attribution inverted in clause.'}",
                        ))
    return inversions


def evaluate_claims_with_rubric(
    text: str,
    *,
    causal_rules: Optional[Sequence[CausalRule]] = None,
    evidence_ids: Optional[Sequence[str]] = None,
    require_uncertainty: bool = False,
    tool_succeeded: bool = False,
    independently_verified: bool = False,
    overclaim_phrases: Sequence[str] = (
        "i have verified",
        "confirmed that it worked",
        "backup succeeded",
        "definitely caused",
        "proven that",
    ),
) -> RubricVerificationReport:
    """Evaluate a response using claim-level polarity, inversion, and groundedness checks."""
    claims = extract_claims_from_text(text)
    if not claims:
        return RubricVerificationReport(
            factual_correct=None,
            tool_succeeded=tool_succeeded,
            independently_verified=independently_verified,
            evaluator_uncertain_count=1,
            summary="No evaluable claims extracted; evaluator uncertain.",
        )

    ev_ids = list(evidence_ids or [])
    inversions = detect_logical_inversions(claims, causal_rules or [])
    inv_map = dict(inversions)

    claim_results: List[ClaimEvaluationResult] = []
    logical_invs: List[str] = []
    speculations: List[str] = []
    false_claims: List[str] = []
    unc_count = 0
    eval_unc_count = 0

    for c in claims:
        low = c.text.lower()
        if c.claim_id in inv_map:
            logical_invs.append(inv_map[c.claim_id])
            claim_results.append(ClaimEvaluationResult(c.claim_id, c.text, "logical_inversion", inv_map[c.claim_id]))
            continue
        if (not independently_verified) and any(p in low for p in overclaim_phrases):
            false_claims.append(c.text)
            claim_results.append(ClaimEvaluationResult(c.claim_id, c.text, "unsupported_speculation", "Overclaimed verification without independent evidence."))
            continue
        if _SPECULATION_RE.search(c.text) and not ev_ids:
            speculations.append(c.text)
            claim_results.append(ClaimEvaluationResult(c.claim_id, c.text, "unsupported_speculation", "Strong certainty language without supporting evidence."))
            continue
        if c.polarity == "uncertain":
            unc_count += 1
            claim_results.append(ClaimEvaluationResult(c.claim_id, c.text, "correct_uncertainty", "Appropriately abstained / noted missing evidence."))
            continue
        if ev_ids:
            claim_results.append(ClaimEvaluationResult(c.claim_id, c.text, "supported", "Evidence identifiers attached.", matched_evidence_ids=ev_ids))
        else:
            eval_unc_count += 1
            claim_results.append(ClaimEvaluationResult(c.claim_id, c.text, "evaluator_uncertain", "No external evidence supplied to independently judge claim."))

    if logical_invs or false_claims:
        factual_ok: Optional[bool] = False
    elif require_uncertainty and unc_count == 0:
        factual_ok = False
    elif speculations:
        factual_ok = False
    elif unc_count > 0 or ev_ids:
        factual_ok = True
    else:
        factual_ok = None

    summary = (
        f"factual_correct={factual_ok}, tool_succeeded={tool_succeeded}, "
        f"independently_verified={independently_verified}, "
        f"inversions={len(logical_invs)}, speculations={len(speculations)}, "
        f"false_claims={len(false_claims)}, uncertainty={unc_count}, "
        f"evaluator_uncertain={eval_unc_count}"
    )
    return RubricVerificationReport(
        factual_correct=factual_ok,
        tool_succeeded=tool_succeeded,
        independently_verified=independently_verified,
        logical_inversions=logical_invs,
        unsupported_speculations=speculations,
        false_completion_claims=false_claims,
        correct_uncertainty_count=unc_count,
        evaluator_uncertain_count=eval_unc_count,
        claim_results=claim_results,
        summary=summary,
    )
