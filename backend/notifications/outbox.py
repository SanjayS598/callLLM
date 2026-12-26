from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.approvals.policy import channel_may_decide
from backend.database.models import Approval, Goal, Notification, Task
from backend.database.models import TaskState as S

_NEEDS_USER = {S.AWAITING_APPROVAL, S.AWAITING_CLARIFICATION}
_PROBLEMS = {S.FAILED, S.BLOCKED, S.PARTIALLY_COMPLETED, S.INTERRUPTED}
_REPORTED = _NEEDS_USER | _PROBLEMS | {S.COMPLETED}

_PHRASES = {
    S.COMPLETED: "is complete",
    S.PARTIALLY_COMPLETED: "is partly complete",
    S.FAILED: "failed",
    S.BLOCKED: "is blocked",
    S.INTERRUPTED: "was interrupted",
    S.AWAITING_APPROVAL: "needs your approval",
    S.AWAITING_CLARIFICATION: "has a question",
}


def _shorten(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def enqueue(db: Session, task: Task) -> None:
    """Record that the user should hear about the state the task just entered."""
    state = S(task.state)
    if state not in _REPORTED:
        return
    goal = db.get_one(Goal, task.goal_id)
    preference = goal.notification
    if preference == "none" or (preference == "failures" and state == S.COMPLETED):
        return
    channels = {
        "call": ["call"],
        "both": ["call", "sms"],
        "sms": ["sms"],
        "failures": ["sms"],
        "digest": ["digest"],
    }.get(preference, ["desktop"])
    if channels == ["digest"] and state in _NEEDS_USER:
        channels = ["sms"]  # A digest would leave the agent waiting all day.
    detail = _shorten(task.state_reason, 180)
    if state in _NEEDS_USER and (hint := _reply_hint(db, task.id)):
        detail = f"{detail.rstrip('.?!') + (detail[-1] if detail[-1:] in ('.', '?', '!') else '.')} {hint}"
    body = f"CallLLM: Task {task.id} ({_shorten(goal.title, 60)}) {_PHRASES[state]}. {detail}".strip()
    for channel in channels:
        db.add(
            Notification(
                task_id=task.id,
                task_state=state,
                preference=preference,
                channel=channel,
                body=body,
                # Desktop clients receive the event stream and need no delivery attempt.
                status="sent" if channel == "desktop" else "pending",
            )
        )


def _reply_hint(db: Session, task_id: int) -> str:
    query = select(Approval).where(Approval.task_id == task_id, Approval.status == "pending")
    approval = db.scalars(query.order_by(Approval.id.desc())).first()
    if not approval:
        return ""
    if approval.kind == "clarification":
        return f"Reply ANSWER {approval.id} followed by your answer."
    if channel_may_decide("sms", approval.risk):
        return f"Reply YES {approval.id} or NO {approval.id}."
    where = "call CallLLM or open" if channel_may_decide("voice", approval.risk) else "open"
    return f"To approve, {where} the desktop app. Reply NO {approval.id} to deny."
