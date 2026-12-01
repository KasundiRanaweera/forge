"""PlanController.submit in isolation: every branch, the exact result, the exact log records."""
import pytest

from forge.core.types import PermissionMode as M
from forge.orchestrator.plan import PlanController, plan_to_todos


class FakePolicy:
    def __init__(self, mode):
        self.mode = mode

    def set_mode(self, mode):
        self.mode = mode


class FakeRecorder:
    def __init__(self):
        self.records = []

    def log(self, rec):
        self.records.append(rec)


class FakeSession:
    def __init__(self, recorder=True):
        self.events, self.todos, self.stop_requested = [], None, None
        if recorder:
            self.recorder = FakeRecorder()

    def emit(self, ev):
        self.events.append(ev)

    def set_todos(self, todos):
        self.todos = todos


def controller(reply, mode=M.PLAN, recorder=True, after=M.ACCEPT_EDITS):
    async def review(plan):
        review.seen = plan
        return reply
    s, p = FakeSession(recorder), FakePolicy(mode)
    return PlanController(s, p, review, after), s, p, review


async def test_not_in_plan_mode():
    c, s, p, _ = controller(("approve", ""), mode=M.ASK)
    r = await c.submit("1. a", "id1")
    assert (r.call_id, r.ok, r.error.code) == ("id1", False, "NOT_IN_PLAN_MODE")
    assert r.error.message == "ExitPlanMode is only used in plan mode."
    assert r.error.hint == "Carry on with the work; use TodoWrite to track steps."
    assert p.mode == M.ASK and s.todos is None


async def test_approve():
    c, s, p, review = controller(("approve", "ignored text"))
    r = await c.submit("Steps:\n1. a\n2. b", "id2")
    assert review.seen == "Steps:\n1. a\n2. b"
    assert (r.call_id, r.ok, r.error) == ("id2", True, None)
    assert r.content == ("The user approved the plan. Permission mode is now accept-edits. Work through "
                         "the to-do list in order and keep it updated with TodoWrite.\n\n<approved_plan>\n"
                         "Steps:\n1. a\n2. b\n</approved_plan>")
    assert c.approved_plan == "Steps:\n1. a\n2. b" and p.mode == M.ACCEPT_EDITS
    assert s.events == [{"type": "mode", "mode": "accept-edits"}]
    assert s.recorder.records == [{"type": "mode", "mode": "accept-edits"},
                                  {"type": "plan", "plan": "Steps:\n1. a\n2. b"}]
    assert s.todos == [{"content": "a", "status": "in_progress"}, {"content": "b", "status": "pending"}]


async def test_edit_uses_the_edited_plan_and_after_mode():
    c, s, p, _ = controller(("edit", "1. x"), after=M.ASK)
    r = await c.submit("1. a", "id3")
    assert r.ok and " The user edited it; follow the edited version below." in r.content
    assert "Permission mode is now ask." in r.content and "<approved_plan>\n1. x\n</approved_plan>" in r.content
    assert c.approved_plan == "1. x" and p.mode == M.ASK
    assert s.recorder.records[1] == {"type": "plan", "plan": "1. x"}


async def test_edit_with_empty_text_keeps_the_original_plan():
    c, _, _, _ = controller(("edit", "   "))
    r = await c.submit("1. a", "id")
    assert c.approved_plan == "1. a" and "edited" in r.content


async def test_approve_without_recorder():
    c, s, _, _ = controller(("approve", ""), recorder=False)
    assert (await c.submit("1. a", "id")).ok
    assert not hasattr(s, "recorder")


async def test_reject_with_feedback_stays_in_plan_mode():
    c, s, p, _ = controller(("reject", "add tests"))
    r = await c.submit("1. a", "id4")
    assert (r.call_id, r.ok, r.error.code) == ("id4", False, "PLAN_REJECTED")
    assert r.error.message == "The user rejected the plan with this feedback: add tests"
    assert r.error.hint == "Stay in plan mode, address the feedback, and submit a revised plan."
    assert p.mode == M.PLAN and s.stop_requested is None and c.approved_plan is None


async def test_reject_without_feedback_stops():
    c, s, p, _ = controller(("reject", "  "))
    r = await c.submit("1. a", "id5")
    assert (r.call_id, r.ok, r.error.code) == ("id5", False, "PLAN_REJECTED")
    assert (r.error.message, r.error.hint) == ("The user rejected the plan.", "Stop and wait for the user.")
    assert s.stop_requested == "plan_rejected" and p.mode == M.PLAN and s.todos is None


@pytest.mark.parametrize("plan, steps", [
    ("1. a\n2. b", ["a", "b"]),
    ("1) a\n  2)   b  ", ["a", "b"]),
    ("1. a\nnote\n1. c", ["c"]),                    # the last list wins
    ("1. a\n   detail\n2. b", ["a", "b"]),          # indented lines don't end a list
    ("1. a\n\n2. b", ["a", "b"]),                   # blank lines don't end a list
    ("- [ ] a\n* [x] b\n- [X] c\n- [] d", ["a", "b", "c", "d"]),
    ("- a\n- b", ["Carry out the approved plan"]),
    ("", ["Carry out the approved plan"]),
    ("1. **bold** `code` __u__", ["bold code u"]),
    ("1.a", ["Carry out the approved plan"]),       # needs a space after the number
])
def test_plan_to_todos_exact(plan, steps):
    todos = plan_to_todos(plan)
    assert [t["content"] for t in todos] == steps
    assert all(t["status"] == "pending" for t in todos)
