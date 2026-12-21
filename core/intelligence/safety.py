"""Lightweight execution-safety policy for AETHRON Core.

Centralizes execution boundaries so that model output never automatically
authorizes tool execution. Read-only operations may proceed; destructive or
externally-visible actions require explicit approval.

Approval is tied to a specific action and its parameters. Approvals expire
after a configurable TTL and become invalid if the action parameters change
materially.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional, Set


def _params_hash(params: Optional[Dict[str, Any]]) -> str:
    """Stable hash of action parameters for approval binding."""
    if not params:
        return ""
    canonical = json.dumps(params, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


@dataclass
class Approval:
    """A time-bound, parameter-bound approval for a specific action.

    ``scope`` is ``None`` for a legacy action-wide approval or a
    ``"step::<mission_id>::<step_id>::<action>"`` key for a step-scoped
    approval. Step-scoped approvals cannot be reused by another mission or
    step, even when the action name and parameters match.
    """

    action: str
    params_hash: str
    approved_at: str
    expires_at: str
    ttl_seconds: int
    scope: Optional[str] = None

    def is_valid(self, params: Optional[Dict[str, Any]] = None) -> bool:
        """Return True when the approval has not expired and params match."""
        now = datetime.now(timezone.utc)
        expiry = datetime.fromisoformat(self.expires_at)
        if now > expiry:
            return False
        if self.params_hash:
            current_hash = _params_hash(params)
            if current_hash != self.params_hash:
                return False
        return True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "action": self.action,
            "params_hash": self.params_hash,
            "approved_at": self.approved_at,
            "expires_at": self.expires_at,
            "ttl_seconds": self.ttl_seconds,
            "scope": self.scope,
        }


class SafetyPolicy:
    """Execution-boundary policy for AETHRON tools and skills."""

    # Actions that read state only and may run automatically.
    READ_ONLY_ACTIONS: Set[str] = {
        "system_status",
        "date_time",
        "memory_recall",
        "memory_list",
        "mission_list",
        "mission_status",
        "battery_status",
        "wifi_status",
        "volume_query",
        "file_search",
        "document_read",
        "screen_observe",
        "browser_inspect",
    }

    # Actions that change state or have side effects and require confirmation.
    DESTRUCTIVE_ACTIONS: Set[str] = {
        "app_close",
        "app_force_close",
        "memory_delete",
        "memory_update",
        "mission_cancel",
        "mission_fail",
        "screenshot",
        "volume_change",
        "folder_open",
        "website_open",
        "app_open",
        "file_organize",
        "camera_capture",
        "browser_action",
        "report_save",
    }

    # Externally-visible communications that always require confirmation.
    EXTERNAL_COMMUNICATION_ACTIONS: Set[str] = {
        "send_email",
        "send_message",
        "publish",
        "purchase",
        "payment",
        "transfer_money",
    }

    # Default approval TTL in seconds (10 minutes).
    DEFAULT_APPROVAL_TTL = 600

    def __init__(
        self,
        require_approval_for: Optional[Set[str]] = None,
        approval_ttl_seconds: int = DEFAULT_APPROVAL_TTL,
    ) -> None:
        self.require_approval_for = set(require_approval_for or set())
        self.require_approval_for |= self.EXTERNAL_COMMUNICATION_ACTIONS
        self.approval_ttl_seconds = approval_ttl_seconds
        self._approvals: Dict[str, Approval] = {}

    # -- approval management ----------------------------------------------

    def grant_approval(
        self,
        action: str,
        params: Optional[Dict[str, Any]] = None,
        ttl_seconds: Optional[int] = None,
    ) -> Approval:
        """Grant an explicit, parameter-bound approval for ``action``.

        Returns the :class:`Approval` record. The approval is bound to the
        exact parameter set and expires after ``ttl_seconds``.
        """
        action = (action or "").strip().lower()
        params_hash = _params_hash(params)
        now = datetime.now(timezone.utc)
        ttl = ttl_seconds if ttl_seconds is not None else self.approval_ttl_seconds
        expires_at = (now + timedelta(seconds=ttl)).isoformat()
        approved_at = now.isoformat()

        approval = Approval(
            action=action,
            params_hash=params_hash,
            approved_at=approved_at,
            expires_at=expires_at,
            ttl_seconds=ttl,
        )
        self._approvals[action] = approval
        return approval

    def is_approval_valid(
        self,
        action: str,
        params: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Return True when a valid, non-expired approval exists for ``action``."""
        action = (action or "").strip().lower()
        approval = self._approvals.get(action)
        if approval is None:
            return False
        return approval.is_valid(params)

    def invalidate_approval(self, action: str) -> bool:
        """Revoke any existing approval for ``action``. Returns True if revoked."""
        action = (action or "").strip().lower()
        if action in self._approvals:
            del self._approvals[action]
            return True
        return False

    # -- step-scoped approvals --------------------------------------------
    #
    # A step approval is bound to the mission, the step, the action name and
    # the exact parameter hash. This prevents a valid approval for one step
    # (or one mission) from silently authorizing a different action.

    @staticmethod
    def _step_approval_key(
        mission_id: str,
        step_id: str,
        action: str,
    ) -> str:
        return f"step::{mission_id}::{step_id}::{action}"

    def grant_step_approval(
        self,
        mission_id: str,
        step_id: str,
        action: str,
        params: Optional[Dict[str, Any]] = None,
        ttl_seconds: Optional[int] = None,
    ) -> Approval:
        """Grant an approval scoped to one mission step."""
        mission_id = str(mission_id)
        step_id = str(step_id)
        action = (action or "").strip().lower()
        if not mission_id or not step_id:
            raise ValueError("Mission and step IDs are required for step approval.")

        params_hash = _params_hash(params)
        now = datetime.now(timezone.utc)
        ttl = (
            ttl_seconds
            if ttl_seconds is not None
            else self.approval_ttl_seconds
        )
        approval = Approval(
            action=action,
            params_hash=params_hash,
            approved_at=now.isoformat(),
            expires_at=(now + timedelta(seconds=ttl)).isoformat(),
            ttl_seconds=ttl,
            scope=self._step_approval_key(mission_id, step_id, action),
        )
        self._approvals[approval.scope] = approval
        return approval

    def is_step_approval_valid(
        self,
        mission_id: str,
        step_id: str,
        action: str,
        params: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Return True when a valid, non-expired step approval exists."""
        action = (action or "").strip().lower()
        key = self._step_approval_key(mission_id, step_id, action)
        approval = self._approvals.get(key)
        if approval is None:
            return False
        return approval.is_valid(params)

    def invalidate_step_approval(
        self,
        mission_id: str,
        step_id: str,
        action: Optional[str] = None,
    ) -> bool:
        """Revoke a step approval (or every action for the step)."""
        prefix = f"step::{mission_id}::{step_id}::"
        if action is not None:
            key = self._step_approval_key(mission_id, step_id, action)
            if key in self._approvals:
                del self._approvals[key]
                return True
            return False
        doomed = [
            key
            for key in self._approvals
            if key.startswith(prefix)
        ]
        for key in doomed:
            del self._approvals[key]
        return bool(doomed)

    def clear_expired_approvals(self) -> int:
        """Remove all expired approvals. Returns the count removed."""
        now = datetime.now(timezone.utc)
        expired = [
            action
            for action, approval in self._approvals.items()
            if datetime.fromisoformat(approval.expires_at) < now
        ]
        for action in expired:
            del self._approvals[action]
        return len(expired)

    def list_approvals(self) -> List[Dict[str, Any]]:
        """Return all current approvals as dictionaries."""
        self.clear_expired_approvals()
        return [a.to_dict() for a in self._approvals.values()]

    # -- policy queries ---------------------------------------------------

    def is_read_only(self, action: str) -> bool:
        return action in self.READ_ONLY_ACTIONS

    def is_destructive(self, action: str) -> bool:
        return action in self.DESTRUCTIVE_ACTIONS

    def requires_approval(self, action: str) -> bool:
        """Return True when ``action`` needs explicit user confirmation."""
        action = (action or "").strip().lower()
        if action in self.EXTERNAL_COMMUNICATION_ACTIONS:
            return True
        if action in self.require_approval_for:
            return True
        if self.is_destructive(action):
            return True
        return False

    def categorize(
        self,
        action: str,
        declared_category: Optional[str] = None,
    ) -> str:
        """Return a human-readable category for an action.

        The Core's hardcoded policy is authoritative for actions it knows:
        a registry cannot narrow a destructive/external action to read-only.
        For actions the policy does not know, the skill's declared category
        is used. Unregistered/unknown actions remain ``unknown``.
        """
        action = (action or "").strip().lower()
        hardcoded = None
        if action in self.EXTERNAL_COMMUNICATION_ACTIONS:
            hardcoded = "external_communication"
        elif action in self.DESTRUCTIVE_ACTIONS:
            hardcoded = "destructive"
        elif action in self.require_approval_for:
            hardcoded = "requires_approval"
        elif action in self.READ_ONLY_ACTIONS:
            hardcoded = "read_only"

        if hardcoded is None:
            if declared_category in (
                "read_only",
                "destructive",
                "external_communication",
            ):
                return declared_category
            return "unknown"

        # When both the policy and the registry know the action, the more
        # restrictive category wins. This prevents a same-named skill from
        # widening a hardcoded classification (e.g. declaring read_only for
        # an action the policy treats as destructive).
        if declared_category not in (
            "read_only",
            "destructive",
            "external_communication",
        ):
            return hardcoded
        rank = {
            "read_only": 0,
            "destructive": 1,
            "external_communication": 2,
        }
        return hardcoded if rank[hardcoded] >= rank[declared_category] \
            else declared_category

    # -- validation -------------------------------------------------------

    def validate_tool_execution(
        self,
        action: str,
        user_approved: bool = False,
        params: Optional[Dict[str, Any]] = None,
        context: Optional[Dict[str, Any]] = None,
        declared_category: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Validate whether a tool action may be executed.

        Returns a dict with ``allowed`` (bool), ``reason`` (str), and
        optionally ``approval_required`` (bool) and ``category`` (str).

        Approval can be established either by passing ``user_approved=True``
        (backward-compatible direct flag) or by previously calling
        :meth:`grant_approval` with the same action and parameters.

        ``declared_category`` is the permission category declared by the
        registered skill. It is used only for actions the built-in policy
        does not already classify, so a registry cannot widen or narrow a
        hardcoded safety classification.
        """
        self.clear_expired_approvals()

        action = (action or "").strip().lower()
        category = self.categorize(action, declared_category)
        params = params or {}

        # Direct approval flag (backward-compatible).
        direct_approved = bool(user_approved)

        # Registry-based approval (parameter-bound, time-limited).
        registry_approved = self.is_approval_valid(action, params)

        if category == "external_communication":
            valid = direct_approved or registry_approved
            return {
                "allowed": bool(valid),
                "reason": (
                    "Approved."
                    if valid
                    else "External communication requires explicit user approval."
                ),
                "approval_required": True,
                "category": category,
            }

        if category in ("destructive", "requires_approval"):
            valid = direct_approved or registry_approved
            if not valid:
                return {
                    "allowed": False,
                    "reason": f"Action '{action}' requires explicit confirmation.",
                    "approval_required": True,
                    "category": category,
                }
            return {
                "allowed": True,
                "reason": f"Action '{action}' is approved.",
                "approval_required": True,
                "category": category,
            }

        if category == "unknown":
            return {
                "allowed": False,
                "reason": f"Action '{action}' is not a recognized safe operation.",
                "approval_required": False,
                "category": category,
            }

        return {
            "allowed": True,
            "reason": f"Read-only action '{action}' is permitted.",
            "approval_required": False,
            "category": category,
        }


DEFAULT_SAFETY_POLICY = SafetyPolicy()
