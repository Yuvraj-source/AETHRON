"""General-Purpose Goal-to-Action Execution Contract & Verification (Phase 9.2.1).

Prevents goal-fidelity failures where a tool executes hardcoded defaults and
reports ``completed_verified`` without fulfilling the user's actual intent.

Reusable across filesystem, browser, document, and future task categories:
- Preserves ``original_goal``, ``explicit_parameters``, ``defaults_used``,
  ``missing_parameters``, ``constraints``, and ``expected_postconditions``.
- Blocks execution if required parameters are missing or if actual tool
  arguments contradict explicit user-specified values.
- Verifies resulting artifacts strictly against ``expected_postconditions``
  derived from the original user goal (never self-referential tool defaults).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple


@dataclass
class ExecutionContract:
    original_goal: str
    action_kind: str
    target_location: str = ""
    explicit_parameters: Dict[str, Any] = field(default_factory=dict)
    defaults_used: Dict[str, Any] = field(default_factory=dict)
    missing_parameters: List[str] = field(default_factory=list)
    constraints: List[str] = field(default_factory=list)
    expected_postconditions: List[Dict[str, Any]] = field(default_factory=list)
    actual_arguments: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def validate_contract_before_execution(contract: ExecutionContract) -> Optional[str]:
    """Validate parameter integrity before invoking any executor.

    Returns an error/clarification message if invalid, else ``None``.
    """
    if contract.missing_parameters:
        return (
            "Clarification required — missing explicit parameter(s): "
            + ", ".join(contract.missing_parameters)
        )
    # Never allow defaults or executor arguments to silently override explicit user values.
    for key, expected in contract.explicit_parameters.items():
        if key in contract.actual_arguments and contract.actual_arguments[key] != expected:
            return (
                f"Parameter integrity violation for '{key}': expected user value "
                f"'{expected}', got '{contract.actual_arguments[key]}'."
            )
    return None


def verify_postconditions(
    contract: ExecutionContract,
    *,
    docx_validator: Optional[Callable[[Path], bool]] = None,
) -> Tuple[bool, List[str]]:
    """Verify actual resulting state against the original goal's postconditions."""
    mismatches: List[str] = []
    for pc in contract.expected_postconditions:
        kind = pc.get("type", "")
        raw_path = pc.get("path", "")
        if not raw_path:
            continue
        p = Path(raw_path)
        if kind == "dir_exists":
            if not p.is_dir():
                mismatches.append(f"Expected directory does not exist: {p}")
        elif kind == "file_exists":
            if not p.is_file():
                mismatches.append(f"Expected file does not exist: {p}")
        elif kind == "docx_valid":
            if not p.is_file():
                mismatches.append(f"Expected Word document does not exist: {p}")
            elif docx_validator is not None and not docx_validator(p):
                mismatches.append(f"File is not a valid OOXML DOCX container: {p}")
        elif kind == "expected_name":
            want = str(pc.get("name", ""))
            if want and p.name.lower() != want.lower():
                mismatches.append(f"Artifact name mismatch: expected '{want}', got '{p.name}'")
    return (len(mismatches) == 0), mismatches
