"""Structured plan records, strict read-only tool lists, approval and persistence."""
from pathlib import Path
import importlib.util
import json
import os
import shutil
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "benben-agent.py"
spec = importlib.util.spec_from_file_location("agent_plan_structured", AGENT)
agent = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


tmp = tempfile.mkdtemp(prefix="plan-structured-")
agent.PLANS_DIR = os.path.join(tmp, "plans")
ws_root = os.path.join(tmp, "ws")
os.makedirs(ws_root, exist_ok=True)


def new_workspace():
    ws = agent.Workspace(ws_root)
    ws.interactive = False
    return ws


try:
    # ---------- normalization ----------
    record = agent.normalize_plan_submission(
        "## 计划\n摘要",
        objective="修复登录",
        steps=[
            {"id": "s1", "title": "定位", "files": ["a.py"], "verification": "跑测试"},
            {"title": "修复", "details": "改逻辑"},
            "验证结果",
        ],
        questions=["用哪个库?", {"id": "q2", "text": "是否兼容旧版?"}],
        verification=["pytest 通过"],
    )
    check("objective kept", record["objective"] == "修复登录", record)
    check("steps normalized", len(record["steps"]) == 3, record["steps"])
    check("step id auto-filled", record["steps"][1]["id"] == "step-2", record["steps"])
    check("verification list", record["steps"][0]["verification"] == ["跑测试"], record["steps"])
    check("questions normalized", len(record["questions"]) == 2, record["questions"])
    check("record is submitted", record["status"] == "submitted", record)

    legacy = agent.normalize_plan_submission("只有一段 Markdown 计划")
    check("legacy plan gets one step", len(legacy["steps"]) == 1, legacy["steps"])
    try:
        agent.normalize_plan_submission("")
        check("empty plan rejected", False, "no error")
    except agent.ToolError:
        check("empty plan rejected", True)

    # ---------- strict read-only tool list ----------
    ws = new_workspace()
    ws.plan_mode = True
    ws.plan_guard = "deny"
    strict_names = {tool["function"]["name"] for tool in agent.tool_schemas(ws)}
    check("strict hides write_file", "write_file" not in strict_names, strict_names)
    check("strict hides edit_file", "edit_file" not in strict_names, strict_names)
    check("strict hides spawn_task", "spawn_task" not in strict_names, strict_names)
    check("strict hides scheduler", "create_schedule" not in strict_names, strict_names)
    check("strict keeps run_command", "run_command" in strict_names, strict_names)
    check("strict keeps submit_plan", "submit_plan" in strict_names, strict_names)
    check("strict keeps read_file", "read_file" in strict_names, strict_names)

    class FakeMcp:
        enabled = True

        def tools_revision(self):
            return 1

        def has_resources(self):
            return False

        def has_prompts(self):
            return False

        def tool_schemas(self, read_only=False):
            read_tool = {"type": "function", "function": {"name": "mcp__fake__read", "description": "read"}}
            write_tool = {"type": "function", "function": {"name": "mcp__fake__write", "description": "write"}}
            return [read_tool] if read_only else [read_tool, write_tool]

    ws.mcp = FakeMcp()
    strict_names = {tool["function"]["name"] for tool in agent.tool_schemas(ws)}
    check("strict keeps readonly MCP tool", "mcp__fake__read" in strict_names, strict_names)
    check("strict hides mutating MCP tool", "mcp__fake__write" not in strict_names, strict_names)

    ws.plan_guard = "approve"
    approve_names = {tool["function"]["name"] for tool in agent.tool_schemas(ws)}
    check("legacy guard value cannot expose write_file", "write_file" not in approve_names, approve_names)
    check("plan mode still exposes submit_plan", "submit_plan" in approve_names, approve_names)

    # ---------- submit / approve / reject ----------
    ws.plan_mode = True
    ws.plan_guard = "deny"
    ws.plan_result = None
    result = ws.dispatch("submit_plan", {
        "plan": "摘要",
        "objective": "修复登录",
        "steps": [
            {"id": "s1", "title": "定位", "verification": ["grep"]},
            {"id": "s2", "title": "修复", "verification": ["pytest"]},
            {"id": "s3", "title": "验证", "verification": ["pytest"]},
        ],
        "verification": ["pytest 通过"],
    })
    check("submit returns id", "id=plan-" in result, result)
    check("submit stores pending", agent.plan_is_pending(ws.plan_result), ws.plan_result)

    pending = ws.plan_result
    approved = ws.approve_plan(
        plan_id=pending["id"],
        revision=pending["revision"],
        mode="steps",
        step_ids=["s1", "s3"],
    )
    check("approve marks approved", approved["status"] == "approved", approved)
    check("approve keeps record", agent.plan_status(ws.plan_result) == "approved", ws.plan_result)
    check("approve leaves plan mode", ws.plan_mode is False, ws.plan_mode)
    check("approve records steps", approved["approval"]["step_ids"] == ["s1", "s3"], approved)
    check("approve clears pending", not agent.plan_is_pending(ws.plan_result), ws.plan_result)
    execution = agent.plan_execution_message(approved, "steps", ["s1", "s3"])
    check("execution names scope", "s1, s3" in execution, execution)
    check("execution carries plan", "修复登录" in execution, execution)

    ws.plan_mode = True
    ws.plan_guard = "deny"
    ws.dispatch("submit_plan", {
        "plan": "第二版",
        "steps": [{"id": "s1", "title": "做"}],
    })
    second = ws.plan_result
    rejected = ws.reject_plan(
        plan_id=second["id"],
        revision=second["revision"],
        feedback="补测试",
    )
    check("reject marks status", rejected["status"] == "rejected", rejected)
    check("reject keeps plan mode", ws.plan_mode is True, ws.plan_mode)
    check("reject stores feedback", rejected["feedback"] == "补测试", rejected)

    # ---------- persistence ----------
    ws.plan_mode = True
    ws.plan_guard = "deny"
    ws.plan_result = approved
    ws.save_plan_state("aaaaaaaa")
    plan_path = os.path.join(agent.PLANS_DIR, "aaaaaaaa.json")
    check("plan file written", os.path.isfile(plan_path), plan_path)
    with open(plan_path, encoding="utf-8") as handle:
        saved = json.load(handle)
    check("plan file has status", saved["plan_result"]["status"] == "approved", saved)

    restored = new_workspace()
    restored.restore_plan_state("aaaaaaaa", False, "deny")
    check("restore plan result", restored.plan_result["id"] == approved["id"], restored.plan_result)
    check("restore plan guard", restored.plan_guard == "deny", restored.plan_guard)
    check("restore plan mode", restored.plan_mode is True, restored.plan_mode)

    restored.drop_plan_state("aaaaaaaa")
    check("drop removes plan file", not os.path.isfile(plan_path), plan_path)
    restored.restore_plan_state("aaaaaaaa", False, "deny")
    check("drop restores defaults", restored.plan_result is None, restored.plan_result)
    check("drop resets mode", restored.plan_mode is False, restored.plan_mode)

    # ---------- approval validation ----------
    ws.plan_mode = True
    ws.dispatch("submit_plan", {"plan": "x", "steps": [{"id": "s1", "title": "x"}]})
    try:
        ws.approve_plan(plan_id="plan-nope", revision=1)
        check("wrong plan id rejected", False, "no error")
    except agent.ToolError:
        check("wrong plan id rejected", True)
    try:
        ws.approve_plan(plan_id=ws.plan_result["id"], revision=1, mode="steps", step_ids=[])
        check("empty step selection rejected", False, "no error")
    except agent.ToolError:
        check("empty step selection rejected", True)

    # ---------- execution tracking ----------
    exec_ws = new_workspace()
    exec_ws.plan_mode = True
    exec_ws.plan_guard = "deny"
    exec_ws.dispatch("submit_plan", {
        "plan": "执行两步",
        "steps": [
            {"id": "s1", "title": "第一步"},
            {"id": "s2", "title": "第二步"},
        ],
    })
    exec_record = exec_ws.approve_plan(
        plan_id=exec_ws.plan_result["id"],
        revision=exec_ws.plan_result["revision"],
        mode="all",
    )
    check("approval initializes execution",
          exec_record["execution"]["status"] == "running", exec_record)
    check("approval initializes step status",
          all(step["status"] == "pending" for step in exec_record["steps"]), exec_record)
    try:
        exec_ws.write_file("blocked-by-plan.txt", "x")
        check("write blocked without active step", False, "no error")
    except agent.ToolError as exc:
        check("write blocked without active step", "update_plan_step" in str(exc), str(exc))
    exec_ws.update_plan_step("s1", "running")
    out = exec_ws.write_file("allowed-by-plan.txt", "x")
    check("write allowed while a step runs", "wrote" in out, out)
    check("step running updates status",
          exec_ws.plan_result["steps"][0]["status"] == "running", exec_ws.plan_result)
    try:
        exec_ws.update_plan_step("s1", "done")
        check("done requires evidence", False, "no error")
    except agent.ToolError:
        check("done requires evidence", True)
    exec_ws.update_plan_step("s1", "done", evidence="tests pass")
    exec_ws.update_plan_step("s2", "running")
    exec_ws.update_plan_step("s2", "done", evidence="tests pass")
    check("all steps complete plan",
          exec_ws.plan_result["status"] == "completed", exec_ws.plan_result)
    check("execution complete",
          exec_ws.plan_result["execution"]["status"] == "completed", exec_ws.plan_result)
    check("update tool disappears after completion",
          "update_plan_step" not in {
              item["function"]["name"] for item in agent.tool_schemas(exec_ws)
          })

    # partial approval rejects unselected steps
    partial_ws = new_workspace()
    partial_ws.plan_mode = True
    partial_ws.plan_guard = "deny"
    partial_ws.dispatch("submit_plan", {
        "plan": "只做部分",
        "steps": [
            {"id": "s1", "title": "做一"},
            {"id": "s2", "title": "不做"},
            {"id": "s3", "title": "做三"},
        ],
    })
    partial = partial_ws.approve_plan(
        plan_id=partial_ws.plan_result["id"],
        revision=partial_ws.plan_result["revision"],
        mode="steps",
        step_ids=["s1", "s3"],
    )
    check("unselected step skipped",
          partial["steps"][1]["status"] == "skipped", partial)
    try:
        partial_ws.update_plan_step("s2", "done", evidence="x")
        check("unapproved step rejected", False, "no error")
    except agent.ToolError as exc:
        check("unapproved step rejected", "not approved" in str(exc), str(exc))
    partial_ws.update_plan_step("s1", "running")
    partial_ws.update_plan_step("s1", "done", evidence="ok")
    partial_ws.update_plan_step("s3", "running")
    partial_ws.update_plan_step("s3", "done", evidence="ok")
    check("partial plan completes",
          partial_ws.plan_result["status"] == "completed", partial_ws.plan_result)

    # ---------- acceptance commands ----------
    check_exec = new_workspace()
    if check_exec.shell_state.current is not None:
        check_exec.plan_mode = True
        check_exec.plan_guard = "deny"
        check_exec.dispatch("submit_plan", {
            "plan": "带验收命令",
            "steps": [
                {"id": "s1", "title": "做", "verification_commands": ["echo ok"]},
            ],
            "acceptance_commands": ["echo ok"],
        })
        check_exec.approve_plan(
            plan_id=check_exec.plan_result["id"],
            revision=check_exec.plan_result["revision"],
            mode="all",
        )
        check_exec.update_plan_step("s1", "running")
        check_exec.update_plan_step("s1", "done", evidence="ok")
        step_checks = check_exec.plan_result["steps"][0].get("check_results")
        check("step verification command ran", bool(step_checks), check_exec.plan_result)
        checks = check_exec.plan_result["execution"]["checks"]
        check("acceptance command ran", bool(checks), check_exec.plan_result)
        check("acceptance command passed", bool(checks and checks[0]["ok"]), checks)
        check("plan completed after checks",
              check_exec.plan_result["status"] == "completed", check_exec.plan_result)
    else:
        print("skip  acceptance command checks (no shell)")

    # ---------- failure, replan, history and rollback ----------
    fail_ws = new_workspace()
    fail_ws.plan_mode = True
    fail_ws.plan_guard = "deny"
    fail_ws.dispatch("submit_plan", {
        "plan": "会失败的计划",
        "steps": [{"id": "s1", "title": "做"}],
    })
    fail_ws.approve_plan(
        plan_id=fail_ws.plan_result["id"],
        revision=fail_ws.plan_result["revision"],
        mode="all",
    )
    fail_ws.update_plan_step("s1", "running")
    fail_ws.update_plan_step("s1", "failed", note="boom")
    check("failed step marks plan failed",
          fail_ws.plan_result["status"] == "failed", fail_ws.plan_result)
    check("replan tool available after failure",
          "replan_plan" in {item["function"]["name"] for item in agent.tool_schemas(fail_ws)})
    old_revision = fail_ws.plan_result["revision"]
    fail_ws.replan_plan(
        plan="修订后的计划",
        steps=[{"id": "s1", "title": "重新做"}],
        reason="修复失败",
    )
    check("replan increments revision",
          fail_ws.plan_result["revision"] == old_revision + 1, fail_ws.plan_result)
    check("replan re-enters plan mode", fail_ws.plan_mode is True, fail_ws.plan_mode)
    check("replan is pending", agent.plan_is_pending(fail_ws.plan_result), fail_ws.plan_result)
    check("replan keeps history",
          any(item.get("revision") == old_revision for item in fail_ws.plan_result["history"]),
          fail_ws.plan_result.get("history"))
    rollback_ws = new_workspace()
    rollback_ws.plan_mode = True
    rollback_ws.plan_guard = "deny"
    rollback_ws.dispatch("submit_plan", {
        "plan": "第一版",
        "steps": [{"id": "s1", "title": "一"}],
    })
    rollback_ws.reject_plan(
        plan_id=rollback_ws.plan_result["id"],
        revision=rollback_ws.plan_result["revision"],
        feedback="改",
    )
    rollback_ws.plan_mode = True
    rollback_ws.dispatch("submit_plan", {
        "plan": "第二版",
        "steps": [{"id": "s1", "title": "二"}],
    })
    old_rev = rollback_ws.plan_result["revision"]
    rolled = rollback_ws.rollback_plan(1)
    check("rollback creates new revision",
          rolled["revision"] == old_rev + 1, rolled)
    check("rollback is pending", agent.plan_is_pending(rolled), rolled)
    check("rollback re-enters plan mode", rollback_ws.plan_mode is True, rollback_ws.plan_mode)

    # ---------- questions ----------
    q_ws = new_workspace()
    q_ws.plan_mode = True
    q_ws.plan_guard = "deny"
    q_ws.dispatch("submit_plan", {
        "plan": "有问题",
        "steps": [{"id": "s1", "title": "做"}],
        "questions": [{"id": "q1", "text": "用哪个库?"}],
    })
    try:
        q_ws.approve_plan(
            plan_id=q_ws.plan_result["id"],
            revision=q_ws.plan_result["revision"],
            mode="all",
        )
        check("unanswered question blocks approval", False, "no error")
    except agent.ToolError as exc:
        check("unanswered question blocks approval", "answer all plan questions" in str(exc), str(exc))
    q_record = q_ws.answer_plan_question("q1", "用标准库")
    check("question answer stored",
          q_record["questions"][0]["answer"] == "用标准库", q_record)
    try:
        q_ws.answer_plan_question("missing", "x")
        check("unknown question rejected", False, "no error")
    except agent.ToolError:
        check("unknown question rejected", True)

    # ---------- get_plan / update_plan_draft / request_side_effect ----------
    draft_ws = new_workspace()
    draft_ws.plan_mode = True
    draft_ws.dispatch("submit_plan", {
        "plan": "draft",
        "objective": "draft objective",
        "steps": [
            {"id": "s1", "title": "one"},
            {"id": "s2", "title": "two"},
        ],
    })
    draft_names = {item["function"]["name"] for item in agent.tool_schemas(draft_ws)}
    check("get_plan is exposed with a draft", "get_plan" in draft_names, draft_names)
    check("update_plan_draft is exposed with a draft", "update_plan_draft" in draft_names, draft_names)
    check("request_side_effect is exposed in plan mode", "request_side_effect" in draft_names, draft_names)
    got_plan = draft_ws.dispatch("get_plan", {"include_history": True})
    check("get_plan returns current plan", "draft objective" in got_plan, got_plan)
    draft_ws.update_plan_draft(step_id="s1", title="one edited", details="new detail")
    check("draft edit updates title",
          draft_ws.plan_result["steps"][0]["title"] == "one edited", draft_ws.plan_result)
    check("draft edit becomes submitted",
          draft_ws.plan_result["status"] == "submitted", draft_ws.plan_result)
    draft_ws.update_plan_draft(add_step={"title": "three"})
    check("draft add_step works", len(draft_ws.plan_result["steps"]) == 3, draft_ws.plan_result)
    draft_ws.update_plan_draft(step_id="s2", remove=True)
    check("draft remove_step works", len(draft_ws.plan_result["steps"]) == 2, draft_ws.plan_result)
    draft_ws.approval_handler = lambda action, detail: True
    side = draft_ws.dispatch("request_side_effect", {
        "action": "run echo",
        "reason": "test approval",
        "command": "echo side-effect-ok",
        "expected_effect": "nothing",
    })
    check("approved side effect runs", "side-effect-ok" in side, side)
    draft_ws.approval_handler = lambda action, detail: False
    try:
        draft_ws.dispatch("request_side_effect", {
            "action": "run echo",
            "reason": "test denial",
            "command": "echo should-not-run",
        })
        check("denied side effect rejected", False, "no error")
    except agent.ToolError as exc:
        check("denied side effect rejected", "denied" in str(exc), str(exc))

    # ---------- run_turn step event and completion ----------
    run_ws = new_workspace()
    run_ws.plan_mode = True
    run_ws.plan_guard = "deny"
    run_ws.dispatch("submit_plan", {
        "plan": "run turn",
        "steps": [{"id": "s1", "title": "step one"}],
    })
    run_ws.approve_plan(
        plan_id=run_ws.plan_result["id"],
        revision=run_ws.plan_result["revision"],
        mode="all",
    )

    class StepClient:
        last_reasoning_ignored = False
        last_usage = {}
        last_finish_reason = "stop"

        def __init__(self):
            self.calls = 0

        def chat(self, messages, tools, on_delta=None, cancel_event=None):
            self.calls += 1
            if self.calls == 1:
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_step_run",
                            "type": "function",
                            "function": {
                                "name": "update_plan_step",
                                "arguments": json.dumps({
                                    "step_id": "s1", "status": "running",
                                }),
                            },
                        },
                        {
                            "id": "call_step_done",
                            "type": "function",
                            "function": {
                                "name": "update_plan_step",
                                "arguments": json.dumps({
                                    "step_id": "s1", "status": "done",
                                    "evidence": "unit test",
                                }),
                            },
                        },
                    ],
                }
            return {"role": "assistant", "content": "finished"}

    client = StepClient()
    messages = [{"role": "system", "content": "sys"}, {"role": "user", "content": "go"}]
    events = []
    ok = agent.run_turn(
        client, run_ws, messages, 5,
        emit=lambda kind, text: events.append((kind, text)),
    )
    check("run_turn completes execution step", ok is True, ok)
    check("run_turn emits plan_step", any(kind == "plan_step" for kind, _ in events), events)
    check("run_turn plan completed",
          run_ws.plan_result["status"] == "completed", run_ws.plan_result)

    # ---------- completion enforcement ----------
    stall_ws = new_workspace()
    stall_ws.plan_mode = True
    stall_ws.plan_guard = "deny"
    stall_ws.dispatch("submit_plan", {
        "plan": "stall",
        "steps": [{"id": "s1", "title": "never updated"}],
    })
    stall_ws.approve_plan(
        plan_id=stall_ws.plan_result["id"],
        revision=stall_ws.plan_result["revision"],
        mode="all",
    )

    class IdleClient:
        last_reasoning_ignored = False
        last_usage = {}
        last_finish_reason = "stop"

        def __init__(self):
            self.calls = 0

        def chat(self, messages, tools, on_delta=None, cancel_event=None):
            self.calls += 1
            return {"role": "assistant", "content": "done"}

    idle = IdleClient()
    stall_messages = [{"role": "system", "content": "sys"}, {"role": "user", "content": "go"}]
    agent.run_turn(idle, stall_ws, stall_messages, 8)
    check("stalled plan is forced to failed",
          stall_ws.plan_result["status"] == "failed", stall_ws.plan_result)
    check("stalled plan waited for reminders", idle.calls >= 3, idle.calls)

finally:
    shutil.rmtree(tmp, ignore_errors=True)

print()
if failures:
    print("FAILURES:", ", ".join(failures))
    raise SystemExit(1)
print("all structured plan checks passed")
