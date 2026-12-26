from __future__ import annotations

from backend.database.models import Goal, Task


def _bullets(items: list) -> str:
    return "\n".join(f"- {i}" for i in items)


def goal_prompt(goal: Goal, task: Task) -> str:
    ws = goal.workspace
    parts = [f"# Goal: {goal.title}", goal.instructions]
    if goal.acceptance_criteria:
        parts.append("## Acceptance criteria\n" + _bullets(goal.acceptance_criteria))
    if goal.constraints:
        parts.append("## Constraints\n" + _bullets(goal.constraints))
    if ws.instructions:
        parts.append("## Project instructions\n" + ws.instructions)
    checks = [*ws.lint_commands, *ws.test_commands, *ws.build_commands]
    if task.autonomy == "read_only":
        rules = ["This task is read-only. Investigate and answer; do not modify anything."]
    else:
        rules = [
            "Work only inside the current directory, which is an isolated checkout for this task.",
            "Leave your changes uncommitted. Do not push, merge, or deploy.",
        ]
        if checks:
            rules.append("These commands will be run to verify the result:\n" + _bullets(checks))
    rules += [
        "Read CLAUDE.md or AGENTS.md first if either exists, for project conventions.",
        "If you need a decision only the user can make, ask. Never invent credentials.",
        "Finish with a short plain-language summary: what changed, and anything left undone.",
    ]
    parts.append("## Working rules\n" + _bullets(rules))
    return "\n\n".join(parts)


def fix_prompt(failures: list[tuple[str, str]]) -> str:
    body = "\n\n".join(f"$ {command}\n{output[-6000:]}" for command, output in failures)
    return (
        "Verification failed. Fix the underlying problems without weakening or deleting tests, "
        f"then summarize what you changed.\n\n{body}"
    )


RESUME_PROMPT = (
    "Your previous run was stopped before it finished. Check the current state of the files first, "
    "because the last action may or may not have completed, then continue with the goal."
)
