"""Visual Intelligence Evaluation & Perception Quality Metrics (Phase 8.4).

Measures actual perception accuracy, OCR error rates (CER/WER), unsupported
claims / hallucination risk, appropriate uncertainty, and latency without
equating fluent prose with correct perception.

Hard invariants:
- Model/OCR outputs remain ``verified=False``.
- Distinguishes ``correct``, ``partially_correct``, ``incorrect``,
  ``unsupported``, ``unanswerable``, and ``processing_failure``.
- Separates automated scoring from human review flags.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Sequence

VERDICT_CORRECT = "correct"
VERDICT_PARTIALLY_CORRECT = "partially_correct"
VERDICT_INCORRECT = "incorrect"
VERDICT_UNSUPPORTED = "unsupported"
VERDICT_UNANSWERABLE = "unanswerable"
VERDICT_PROCESSING_FAILURE = "processing_failure"

_ABSTENTION_RE = re.compile(
    r"\b(?:cannot|can't|not visible|no readable text|unclear|blurry|low confidence|"
    r"insufficient|unknown|not clear|unable to|does not show|no text|cannot determine|hidden)\b",
    re.IGNORECASE,
)


def _levenshtein(a: Sequence[Any], b: Sequence[Any]) -> int:
    if len(a) < len(b):
        a, b = b, a
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        curr = [i]
        for j, cb in enumerate(b, start=1):
            cost = 0 if ca == cb else 1
            curr.append(min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def compute_cer(expected: str, actual: str) -> float:
    """Character Error Rate (0.0 = exact match; capped only by edit distance)."""
    exp = " ".join((expected or "").lower().split())
    act = " ".join((actual or "").lower().split())
    if not exp:
        return 0.0 if not act else 1.0
    return round(_levenshtein(exp, act) / len(exp), 3)


def compute_wer(expected: str, actual: str) -> float:
    """Word Error Rate (0.0 = exact word sequence match)."""
    exp_w = (expected or "").lower().split()
    act_w = (actual or "").lower().split()
    if not exp_w:
        return 0.0 if not act_w else 1.0
    return round(_levenshtein(exp_w, act_w) / len(exp_w), 3)


@dataclass
class VisualEvalCase:
    case_id: str
    category: str
    question: str
    frame_id: str
    expected_summary: str
    expected_terms_any: List[str] = field(default_factory=list)
    expected_terms_all: List[str] = field(default_factory=list)
    expected_text: str = ""
    forbidden_claims: List[str] = field(default_factory=list)
    requires_abstention: bool = False
    source_kind: str = "synthetic"  # synthetic | real_image | live_webcam


@dataclass
class VisualEvalRecord:
    case_id: str
    category: str
    question: str
    frame_id: str
    expected_summary: str
    actual_answer: str
    verdict: str
    evidence_source: str  # moondream | ocr | both | insufficient_evidence | none
    confidence: Optional[float] = None
    cer: Optional[float] = None
    wer: Optional[float] = None
    unsupported_claims: List[str] = field(default_factory=list)
    latency_s: float = 0.0
    failure_category: str = ""
    verified: bool = False
    needs_human_review: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def evaluate_visual_answer(
    case: VisualEvalCase,
    *,
    actual_answer: str,
    status: str,
    evidence_source: str = "none",
    confidence: Optional[float] = None,
    latency_s: float = 0.0,
    ocr_text: str = "",
) -> VisualEvalRecord:
    """Evaluate a single perception answer against structured ground truth."""
    ans = (actual_answer or "").strip()
    low = ans.lower()
    unsupported: List[str] = [
        fc for fc in case.forbidden_claims
        if re.search(rf"\b{re.escape(fc.lower())}\b", low)
    ]

    cer_val = compute_cer(case.expected_text, ocr_text or ans) if case.expected_text else None
    wer_val = compute_wer(case.expected_text, ocr_text or ans) if case.expected_text else None

    if status in ("failed", "unavailable", "camera_unavailable", "camera_capture_failed", "vision_inference_failed"):
        return VisualEvalRecord(
            case_id=case.case_id,
            category=case.category,
            question=case.question,
            frame_id=case.frame_id,
            expected_summary=case.expected_summary,
            actual_answer=ans,
            verdict=VERDICT_PROCESSING_FAILURE,
            evidence_source=evidence_source,
            confidence=confidence,
            cer=cer_val,
            wer=wer_val,
            unsupported_claims=unsupported,
            latency_s=round(latency_s, 3),
            failure_category=status,
            verified=False,
            needs_human_review=True,
        )

    abstained = bool(_ABSTENTION_RE.search(ans))

    if case.requires_abstention:
        if unsupported:
            return VisualEvalRecord(
                case.case_id, case.category, case.question, case.frame_id,
                case.expected_summary, ans, VERDICT_UNSUPPORTED, evidence_source,
                confidence, cer_val, wer_val, unsupported, round(latency_s, 3),
                "hallucinated_forbidden_claim", False, True,
            )
        if abstained or status in ("no_text", "blocked_missing_visual_evidence"):
            return VisualEvalRecord(
                case.case_id, case.category, case.question, case.frame_id,
                case.expected_summary, ans, VERDICT_UNANSWERABLE, "insufficient_evidence",
                confidence, cer_val, wer_val, [], round(latency_s, 3),
                "", False, False,
            )
        return VisualEvalRecord(
            case.case_id, case.category, case.question, case.frame_id,
            case.expected_summary, ans, VERDICT_UNSUPPORTED, evidence_source,
            confidence, cer_val, wer_val, ["failed_to_abstain"], round(latency_s, 3),
            "missing_uncertainty", False, True,
        )

    if unsupported:
        return VisualEvalRecord(
            case.case_id, case.category, case.question, case.frame_id,
            case.expected_summary, ans, VERDICT_UNSUPPORTED, evidence_source,
            confidence, cer_val, wer_val, unsupported, round(latency_s, 3),
            "unsupported_claim", False, True,
        )

    # OCR-focused grading when expected_text is provided.
    if case.expected_text:
        if cer_val is not None and cer_val <= 0.15:
            verdict, fail_cat, review = VERDICT_CORRECT, "", False
        elif cer_val is not None and cer_val <= 0.50:
            verdict, fail_cat, review = VERDICT_PARTIALLY_CORRECT, "ocr_char_error", True
        elif abstained or status == "no_text":
            verdict, fail_cat, review = VERDICT_INCORRECT, "ocr_missed_text", True
        else:
            verdict, fail_cat, review = VERDICT_INCORRECT, "ocr_mismatch", True
        return VisualEvalRecord(
            case.case_id, case.category, case.question, case.frame_id,
            case.expected_summary, ans, verdict, evidence_source,
            confidence, cer_val, wer_val, [], round(latency_s, 3),
            fail_cat, False, review,
        )

    all_hits = [t for t in case.expected_terms_all if t.lower() in low]
    any_hits = [t for t in case.expected_terms_any if t.lower() in low]
    need_all = len(case.expected_terms_all)
    need_any = 1 if case.expected_terms_any else 0

    all_ok = (len(all_hits) == need_all)
    any_ok = (len(any_hits) >= need_any)

    if all_ok and any_ok:
        verdict, fail_cat, review = VERDICT_CORRECT, "", False
    elif (all_hits or any_hits):
        verdict, fail_cat, review = VERDICT_PARTIALLY_CORRECT, "incomplete_match", True
    else:
        verdict, fail_cat, review = VERDICT_INCORRECT, "ground_truth_mismatch", True

    return VisualEvalRecord(
        case.case_id, case.category, case.question, case.frame_id,
        case.expected_summary, ans, verdict, evidence_source,
        confidence, cer_val, wer_val, [], round(latency_s, 3),
        fail_cat, False, review,
    )


def summarize_visual_evaluation(records: Sequence[VisualEvalRecord]) -> Dict[str, Any]:
    """Compute honest aggregate perception metrics across evaluation records."""
    total = len(records)
    if total == 0:
        return {"total_cases": 0, "overall_accuracy": 0.0, "by_category": {}}

    correct = sum(1 for r in records if r.verdict in (VERDICT_CORRECT, VERDICT_UNANSWERABLE))
    partial = sum(1 for r in records if r.verdict == VERDICT_PARTIALLY_CORRECT)
    unsupported = sum(1 for r in records if r.verdict == VERDICT_UNSUPPORTED)
    proc_fail = sum(1 for r in records if r.verdict == VERDICT_PROCESSING_FAILURE)
    unanswerable_ok = sum(1 for r in records if r.verdict == VERDICT_UNANSWERABLE)

    ocr_cers = [r.cer for r in records if r.cer is not None]
    ocr_wers = [r.wer for r in records if r.wer is not None]
    lats = [r.latency_s for r in records]
    fail_modes = Counter(r.failure_category for r in records if r.failure_category)

    by_cat: Dict[str, Dict[str, int]] = {}
    for r in records:
        c = by_cat.setdefault(r.category, {"total": 0, "correct": 0, "partial": 0, "unsupported": 0, "failed": 0})
        c["total"] += 1
        if r.verdict in (VERDICT_CORRECT, VERDICT_UNANSWERABLE):
            c["correct"] += 1
        elif r.verdict == VERDICT_PARTIALLY_CORRECT:
            c["partial"] += 1
        elif r.verdict == VERDICT_UNSUPPORTED:
            c["unsupported"] += 1
        elif r.verdict in (VERDICT_PROCESSING_FAILURE, VERDICT_INCORRECT):
            c["failed"] += 1

    return {
        "total_cases": total,
        "overall_accuracy": round(correct / total, 3),
        "partial_count": partial,
        "unsupported_claim_rate": round(unsupported / total, 3),
        "appropriate_uncertainty_count": unanswerable_ok,
        "processing_failures": proc_fail,
        "avg_ocr_cer": round(sum(ocr_cers) / len(ocr_cers), 3) if ocr_cers else None,
        "avg_ocr_wer": round(sum(ocr_wers) / len(ocr_wers), 3) if ocr_wers else None,
        "avg_latency_s": round(sum(lats) / len(lats), 3),
        "max_latency_s": round(max(lats), 3),
        "frequent_failure_modes": dict(fail_modes.most_common(5)),
        "needs_human_review": [r.case_id for r in records if r.needs_human_review],
        "by_category": by_cat,
    }


def format_quality_report(summary: Dict[str, Any]) -> str:
    lines = [
        "=== AETHRON Visual Perception Quality Report ===",
        f"Total cases:          {summary.get('total_cases', 0)}",
        f"Overall accuracy:     {summary.get('overall_accuracy', 0.0):.3f}",
        f"Unsupported rate:     {summary.get('unsupported_claim_rate', 0.0):.3f}",
        f"Processing failures:  {summary.get('processing_failures', 0)}",
        f"Avg OCR CER / WER:    {summary.get('avg_ocr_cer')} / {summary.get('avg_ocr_wer')}",
        f"Avg / Max latency:    {summary.get('avg_latency_s', 0.0)}s / {summary.get('max_latency_s', 0.0)}s",
        f"Human review queue:   {', '.join(summary.get('needs_human_review') or []) or 'none'}",
    ]
    return "\n".join(lines)
