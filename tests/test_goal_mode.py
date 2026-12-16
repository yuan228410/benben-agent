#!/usr/bin/env python3
"""Goal mode: state machine, tools, persistence, completion and auto-continuation."""
from pathlib import Path
import importlib.util
import json
import os
import shutil
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("agent_goal", ROOT / "benben-agent.py")
agent = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


tmp = tempfile.mkdtemp(prefix="goal-mode-")
agent.GOALS_DIR = os.path.join(tmp, "goals")
agent.PLANS_DIR = os.path.join(tmp, "plans")
ws_root = os.path.join(tmp, "ws")
os.makedirs(ws_root, exist_ok=True)


def new_workspace():
    ws = agent.Workspace(ws_root)
    ws.interactive = False
    return ws


class IdleClient:
    last_reasoning_ignored = False
    last_usage = {}
    last_finish_reason = "stop"

    def __init__(self):
        self.calls = 0

    def chat(self, messages, tools, on_delta=None, cancel_event=None):
        self.calls += 1
        return {"role": "assistant", "content": "still working"}


class CompleteClient:
    last_reasoning_ignored = False
    last_usage = {}
    last_finish_reason = "stop"

    def __init__(self, goal_id, evidence="tests pass"):
        self.calls = 0
        self.goal_id = goal_id
        self.evidence = evidence

    def chat(self, messages, tools, on_delta=None, cancel_event=None):
        self.calls += 1
        return {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": "call_complete",
                "type": "function",
                "function": {
                    "name": "complete_goal",
                    "arguments": json.dumps({
                        "evidence": self.evidence,
                        "goal_id": self.goal_id,
                    }),
                },
            }],
        }


class CreateGoalClient:
    last_reasoning_ignored = False
    last_usage = {}
    last_finish_reason = "stop"

    def __init__(self):
        self.calls = 0
        self.first_tools = set()
        self.second_tools = set()

    def chat(self, messages, tools, on_delta=None, cancel_event=None):
        self.calls += 1
        names = {
            (tool.get("function") or {}).get("name")
            for tool in (tools or [])
            if isinstance(tool, dict)
        }
        if self.calls == 1:
            self.first_tools = names
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": "call_create_goal",
                    "type": "function",
                    "function": {
                        "name": "create_goal",
                        "arguments": json.dumps({
                            "objective": "修复全部测试",
                            "definition_of_done": "测试命令退出码为 0",
                            "acceptance_commands": [],
                            "milestones": [
                                {"title": "定位失败测试", "status": "pending"},
                                {"title": "修复失败测试", "status": "pending"},
                            ],
                        }),
                    },
                }],
            }
        if self.calls == 2:
            self.second_tools = names
            check('creation hint removed on next request', 'create_goal' not in messages[0]['content'])
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": "call_progress",
                    "type": "function",
                    "function": {
                        "name": "update_goal_progress",
                        "arguments": json.dumps({
                            "summary": "已创建并开始定位失败测试",
                            "milestone": {
                                "id": "m1",
                                "status": "running",
                            },
                        }),
                    },
                }],
            }
        return {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": "call_complete_created",
                "type": "function",
                "function": {
                    "name": "complete_goal",
                    "arguments": json.dumps({"evidence": "created goal verified"}),
                },
            }],
        }


try:
    # ---------- model-created goal ----------
    free_ws = new_workspace()
    free_names = {tool["function"]["name"] for tool in agent.tool_schemas(free_ws)}
    check("no-goal session exposes create_goal", "create_goal" in free_names, free_names)
    created_out = free_ws.dispatch("create_goal", {
        "objective": "把项目测试修到全绿",
        "definition_of_done": "pytest 退出码为 0",
        "milestones": [
            {"title": "定位失败"},
            {"title": "修复并验证"},
        ],
    })
    check("create_goal returns goal", "goal created" in created_out, created_out)
    check("create_goal starts active", agent.goal_status(free_ws.goal_result) == "active", free_ws.goal_result)
    check("create_goal stores inferred milestones",
          len(free_ws.goal_result["milestones"]) == 2, free_ws.goal_result)
    try:
        free_ws.dispatch("create_goal", {"objective": "第二个"})
        check("create_goal refuses active goal", False, "no error")
    except agent.ToolError as exc:
        check("create_goal refuses active goal", "already active" in str(exc), str(exc))

    plan_goal_ws = new_workspace()
    plan_goal_ws.set_plan_mode(True)
    plan_goal_names = {tool["function"]["name"] for tool in agent.tool_schemas(plan_goal_ws)}
    check("plan mode hides create_goal", "create_goal" not in plan_goal_names, plan_goal_names)
    try:
        plan_goal_ws.dispatch("create_goal", {"objective": "plan mode goal"})
        check("plan mode blocks create_goal", False, "no error")
    except agent.ToolError as exc:
        check("plan mode blocks create_goal", "plan mode" in str(exc), str(exc))

    create_turn_ws = new_workspace()
    create_client = CreateGoalClient()
    create_messages = [agent._runtime_system_message(create_turn_ws, 'web'), {"role": "user", "content": "帮我持续做到测试全绿"}]
    check('creation hint initially present', 'create_goal' in create_messages[0]['content'])
    ok = agent.run_turn(
        create_client, create_turn_ws, create_messages, 6,
        tools=agent.tool_schemas(create_turn_ws),
    )
    check("model can create goal inside a turn", ok is True, ok)
    check("model created goal has three calls", create_client.calls == 3, create_client.calls)
    check("create_goal in first tool list", "create_goal" in create_client.first_tools, create_client.first_tools)
    check("goal tools refresh after creation",
          {"update_goal_progress", "complete_goal", "block_goal"} <= create_client.second_tools,
          create_client.second_tools)
    check("create_goal no longer in refreshed list",
          "create_goal" not in create_client.second_tools, create_client.second_tools)
    check("model-created goal reaches review",
          agent.goal_status(create_turn_ws.goal_result) == "reviewing", create_turn_ws.goal_result)

    # ---------- start / tools ----------
    ws = new_workspace()
    record = ws.start_goal(
        "修复全部测试",
        definition_of_done="pytest 通过",
        constraints=["不要改公共 API"],
        acceptance_commands=["true"],
    )
    check("start creates active goal", agent.goal_status(record) == "active", record)
    check("start stores objective", record["objective"] == "修复全部测试", record)
    check("start stores done criteria", record["definition_of_done"] == "pytest 通过", record)
    check("start stores constraints", record["constraints"] == ["不要改公共 API"], record)
    check("start stores checks", record["acceptance_commands"] == ["true"], record)
    check("start raises revision", record["revision"] == 1, record)

    try:
        ws.start_goal("second")
        check("active goal prevents another start", False, "no error")
    except agent.ToolError as exc:
        check("active goal prevents another start", "already active" in str(exc), str(exc))

    names = {tool["function"]["name"] for tool in agent.tool_schemas(ws)}
    check("active goal exposes get_goal", "get_goal" in names, names)
    check("active goal hides create_goal", "create_goal" not in names, names)
    check("active goal exposes progress", "update_goal_progress" in names, names)
    check("active goal exposes complete", "complete_goal" in names, names)
    check("active goal exposes block", "block_goal" in names, names)

    # paused/reviewing/blocked tools are reduced
    ws.pause_goal()
    paused_names = {tool["function"]["name"] for tool in agent.tool_schemas(ws)}
    check("paused goal keeps get_goal", "get_goal" in paused_names, paused_names)
    check("paused goal hides progress", "update_goal_progress" not in paused_names, paused_names)
    ws.resume_goal()
    check("resume returns active", agent.goal_status(ws.goal_result) == "active", ws.goal_result)

    # ---------- progress ----------
    out = ws.dispatch("update_goal_progress", {
        "summary": "定位到三个失败测试",
        "milestone": {
            "id": "m1",
            "title": "定位失败测试",
            "status": "done",
            "evidence": "pytest -q 输出",
        },
    })
    check("progress returns formatted goal", "定位到三个失败测试" in out, out)
    check("progress stores milestone", len(ws.goal_result["milestones"]) == 1, ws.goal_result)
    check("progress milestone done",
          ws.goal_result["milestones"][0]["status"] == "done", ws.goal_result)
    out = ws.dispatch("update_goal_progress", {
        "milestone": {"id": "m1", "status": "running", "note": "retry"},
        "summary": "重跑",
    })
    check("progress updates milestone in place", len(ws.goal_result["milestones"]) == 1, ws.goal_result)
    check("progress updates by id without resending title",
          ws.goal_result["milestones"][0]["status"] == "running", ws.goal_result)
    check("progress preserves title",
          ws.goal_result["milestones"][0]["title"] == "定位失败测试", ws.goal_result)
    ws.dispatch("update_goal_progress", {"remove_milestone": "m1"})
    check("progress removes milestone", ws.goal_result["milestones"] == [], ws.goal_result)

    # ---------- completion ----------
    try:
        ws.dispatch("complete_goal", {"evidence": ""})
        check("completion needs evidence", False, "no error")
    except agent.ToolError as exc:
        check("completion needs evidence", "evidence" in str(exc), str(exc))
    result = ws.dispatch("complete_goal", {"evidence": "pytest -q 全部通过"})
    check("completion returns review notice", "user confirmation" in result, result)
    check("completion enters reviewing", agent.goal_status(ws.goal_result) == "reviewing", ws.goal_result)
    check("completion stores evidence",
          ws.goal_result["completion"]["evidence"] == "pytest -q 全部通过", ws.goal_result)
    check("completion stores checks", bool(ws.goal_result["completion"]["check_results"]), ws.goal_result)
    try:
        ws.confirm_goal()
        check("confirm from reviewing completes", agent.goal_status(ws.goal_result) == "completed", ws.goal_result)
    except agent.ToolError as exc:
        check("confirm from reviewing completes", False, str(exc))

    # failed acceptance keeps the goal active
    failed_ws = new_workspace()
    failed_ws.start_goal("failure path", acceptance_commands=["false"])
    try:
        failed_ws.dispatch("complete_goal", {"evidence": "tried"})
        check("failed acceptance stays active", False, "no error")
    except agent.ToolError as exc:
        check("failed acceptance stays active", agent.goal_status(failed_ws.goal_result) == "active", failed_ws.goal_result)
        check("failed acceptance reports failure", "acceptance failed" in str(exc), str(exc))

    # block and continue
    blocked = failed_ws.dispatch("block_goal", {"reason": "缺少用户凭据", "needs": "API key"})
    check("block stores blocked", agent.goal_status(failed_ws.goal_result) == "blocked", failed_ws.goal_result)
    check("block returns reason", "缺少用户凭据" in blocked, blocked)
    failed_ws.continue_goal("已提供凭据")
    check("continue resumes", agent.goal_status(failed_ws.goal_result) == "active", failed_ws.goal_result)
    check("continue stores steering", bool(failed_ws.goal_result.get("steering")), failed_ws.goal_result)

    # cancel
    failed_ws.cancel_goal()
    check("cancel closes goal", agent.goal_status(failed_ws.goal_result) == "cancelled", failed_ws.goal_result)

    # ---------- plan mutual exclusion ----------
    plan_ws = new_workspace()
    plan_ws.start_goal("will pause for plan")
    plan_ws.set_plan_mode(True)
    check("plan mode pauses goal", agent.goal_status(plan_ws.goal_result) == "paused", plan_ws.goal_result)
    try:
        plan_ws.resume_goal()
        check("resume blocked by plan mode", False, "no error")
    except agent.ToolError as exc:
        check("resume blocked by plan mode", "plan mode" in str(exc), str(exc))
    plan_only = new_workspace()
    plan_only.set_plan_mode(True)
    try:
        plan_only.start_goal("goal while plan")
        check("start blocked by plan mode", False, "no error")
    except agent.ToolError as exc:
        check("start blocked by plan mode", "plan mode" in str(exc), str(exc))

    # ---------- auto-continuation ----------
    turn_ws = new_workspace()
    turn_ws.start_goal("auto continue")
    idle = IdleClient()
    messages = [{"role": "system", "content": "sys"}, {"role": "user", "content": "start"}]
    events = []
    ok = agent.run_turn(
        idle, turn_ws, messages, 8,
        emit=lambda kind, text: events.append((kind, text)),
    )
    check("goal auto-run returns after blocking", ok is True, ok)
    check("goal auto-run stops after two stalls", idle.calls == 2, idle.calls)
    check("stalled goal becomes blocked", agent.goal_status(turn_ws.goal_result) == "blocked", turn_ws.goal_result)
    check("stalled goal emitted event", any(kind == "goal_blocked" for kind, _ in events), events)

    # complete_goal stops the turn and waits for the user
    handoff_ws = new_workspace()
    goal = handoff_ws.start_goal("handoff", acceptance_commands=[])
    completer = CompleteClient(goal["id"])
    handoff_messages = [{"role": "system", "content": "sys"}, {"role": "user", "content": "go"}]
    events = []
    ok = agent.run_turn(
        completer, handoff_ws, handoff_messages, 5,
        emit=lambda kind, text: events.append((kind, text)),
    )
    check("complete_goal stops the turn", ok is True, ok)
    check("complete_goal calls model once", completer.calls == 1, completer.calls)
    check("complete_goal enters reviewing", agent.goal_status(handoff_ws.goal_result) == "reviewing", handoff_ws.goal_result)
    check("complete_goal emits review event", any(kind == "goal_review" for kind, _ in events), events)

    # ---------- persistence ----------
    save_ws = new_workspace()
    saved_goal = save_ws.start_goal("persistent goal", acceptance_commands=[])
    save_ws.save_goal_state("bbbbbbbb")
    goal_path = os.path.join(agent.GOALS_DIR, "bbbbbbbb.json")
    check("goal file written", os.path.isfile(goal_path), goal_path)
    with open(goal_path, encoding="utf-8") as handle:
        payload = json.load(handle)
    check("goal file has record", payload["goal"]["id"] == saved_goal["id"], payload)
    restored = new_workspace()
    restored.restore_goal_state("bbbbbbbb")
    check("goal restores", restored.goal_result["id"] == saved_goal["id"], restored.goal_result)
    restored.drop_goal_state("bbbbbbbb")
    check("goal drop removes file", not os.path.isfile(goal_path), goal_path)

    # ---------- prompt ----------
    prompt = agent.build_system_prompt(
        ws_root, {}, None, "interactive", goal=saved_goal,
    )
    check("prompt contains goal section", "## Current goal" in prompt, prompt)
    check("prompt contains objective", "persistent goal" in prompt, prompt)
    plan_prompt = agent.build_system_prompt(
        ws_root, {}, None, "interactive", plan_mode=True, goal=saved_goal,
    )
    check("plan prompt omits goal section", "## Current goal" not in plan_prompt, plan_prompt)

finally:
    shutil.rmtree(tmp, ignore_errors=True)

print()
if failures:
    print("FAILURES: " + ", ".join(failures))
    raise SystemExit(1)
print("all goal mode checks passed")
