"""Public Mission Engine interface."""

from core.missions.mission_store import MissionStore


class MissionEngine:
    def __init__(self, db_path=None):
        self.store = MissionStore(db_path)

    def create(self, title, description="", steps=None,
               requires_approval=False, goal_text="",
               source="manual", clarification_state=None,
               status="queued"):
        return self.store.create_mission(
            title, description, steps, requires_approval,
            goal_text=goal_text, source=source,
            clarification_state=clarification_state,
            status=status,
        )

    def list(self, status=None, limit=50):
        return self.store.list_missions(status, limit)

    def get_active(self, limit=20):
        return self.store.get_active_missions(limit=limit)

    def get_needing_attention(self, limit=20):
        return self.store.list_missions_needing_attention(limit=limit)

    def get(self, mission_id):
        return self.store.get_mission(mission_id)

    def start(self, mission_id):
        return self.store.start_mission(mission_id)

    def pause(self, mission_id):
        return self.store.pause_mission(mission_id)

    def cancel(self, mission_id):
        return self.store.cancel_mission(mission_id)

    def start_step(self, step_id):
        return self.store.start_step(step_id)

    def complete_step(self, step_id, result="", verification_outcome=None):
        return self.store.finish_step(
            step_id, result, verification_outcome=verification_outcome
        )

    def fail_step(self, step_id, error, verification_outcome=None,
                  fail_mission=True):
        return self.store.fail_step(
            step_id, error, verification_outcome=verification_outcome,
            fail_mission=fail_mission,
        )

    def skip_step(self, step_id, reason=""):
        return self.store.skip_step(step_id, reason=reason)

    def block_step(self, step_id, reason=""):
        return self.store.block_step(step_id, reason=reason)

    def recover(self):
        return self.store.recover_interrupted()

    def next_step(self, mission_id):
        return self.store.next_ready_step(mission_id)

    def get_ready_steps(self, mission_id):
        return self.store.get_ready_steps(mission_id)

    def get_blocked_by_failure_steps(self, mission_id):
        return self.store.get_blocked_by_failure_steps(mission_id)

    # -- mission status transitions --------------------------------------

    def set_mission_status(self, mission_id, status, error=""):
        return self.store.set_mission_status(mission_id, status, error)

    def plan_complete(self, mission_id):
        return self.store.plan_complete(mission_id)

    def request_approval(self, mission_id):
        return self.store.request_approval(mission_id)

    def approve_mission(self, mission_id):
        return self.store.approve_mission(mission_id)

    def complete_mission(self, mission_id):
        return self.store.complete_mission(mission_id)

    def finalize_mission(self, mission_id, status, outcome="", report="",
                         error=""):
        return self.store.finalize_mission(
            mission_id, status, outcome=outcome, report=report, error=error
        )

    def update_mission_report(self, mission_id, report, outcome=""):
        return self.store.update_mission_report(
            mission_id, report, outcome=outcome
        )

    def set_clarification_state(self, mission_id, state):
        return self.store.set_clarification_state(mission_id, state)

    # -- audit history ---------------------------------------------------

    def record_event(self, mission_id, event_type, step_id=None,
                     actor="core", detail=""):
        return self.store.record_event(
            mission_id, event_type, step_id=step_id, actor=actor, detail=detail
        )

    def get_events(self, mission_id, limit=100):
        return self.store.get_mission_events(mission_id, limit=limit)

    # -- step execution detail tracking ----------------------------------

    def update_step_details(self, step_id, skill_name=None, input_params=None):
        return self.store.update_step_details(
            step_id, skill_name=skill_name, input_params=input_params
        )

    def update_step_approval(self, step_id, approval_status,
                             params_hash=None):
        return self.store.update_step_approval(
            step_id, approval_status, params_hash=params_hash
        )

    def increment_step_retry(self, step_id):
        return self.store.increment_step_retry(step_id)

    def get_step(self, step_id):
        return self.store.get_step(step_id)

    def get_pending_steps(self, mission_id):
        return self.store.get_pending_steps(mission_id)

    def get_steps_by_status(self, mission_id, status):
        return self.store.get_steps_by_status(mission_id, status)
