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

    # objective 是必填：以前缺了会拿 plan 正文第一行顶上，正文以 `## 目标`
    # 开头时就得到「目标」这个词，等于没有目标。
    try:
        agent.normalize_plan_submission("只有一段 Markdown 计划", "")
        check("missing objective rejected", False, "no error")
    except agent.ToolError as exc:
        check("missing objective rejected", "objective is required" in str(exc), str(exc))
    legacy = agent.normalize_plan_submission("只有一段 Markdown 计划", "把登录修好")
    check("legacy plan gets one step", len(legacy["steps"]) == 1, legacy["steps"])
    check("objective kept for a body-only plan", legacy["objective"] == "把登录修好", legacy)
    derived = agent.normalize_plan_submission(
        "", "导出报表", [{"title": "加导出按钮"}],
    )
    check("plan body derived from objective and steps",
          "导出报表" in derived["plan"] and "加导出按钮" in derived["plan"], derived["plan"])
    try:
        agent.normalize_plan_submission("", "只有目标没有步骤和正文")
        check("empty plan rejected", False, "no error")
    except agent.ToolError as exc:
        check("empty plan rejected", "plan must not be empty" in str(exc), str(exc))
    try:
        agent.normalize_plan_submission("## 目标\n- 步骤", "")
        check("blank objective rejected", False, "no error")
    except agent.ToolError as exc:
        check("blank objective rejected", "objective is required" in str(exc), str(exc))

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
        "objective": "第二版目标",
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
    ws.dispatch("submit_plan", {"plan": "x", "objective": "x 的目标", "steps": [{"id": "s1", "title": "x"}]})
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
        "objective": "执行两步的目标",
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
    exec_ws.update_plan_step("s2", "done", evidence="tests pass", summary="两步都跑完了")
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
        "objective": "只做部分的目标",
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
    partial_ws.update_plan_step("s3", "done", evidence="ok", summary="选中的两步做完了")
    check("partial plan completes",
          partial_ws.plan_result["status"] == "completed", partial_ws.plan_result)

    # ---------- acceptance commands ----------
    check_exec = new_workspace()
    if check_exec.shell_state.current is not None:
        check_exec.plan_mode = True
        check_exec.plan_guard = "deny"
        check_exec.dispatch("submit_plan", {
            "plan": "带验收命令",
            "objective": "带验收命令的目标",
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
        check_exec.update_plan_step("s1", "done", evidence="ok", summary="验收命令通过")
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
        "objective": "会失败的计划的目标",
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
        objective="修订后的目标",
        steps=[{"id": "s1", "title": "重新做"}],
        reason="修复失败",
    )
    check("replan increments revision",
          fail_ws.plan_result["revision"] == old_revision + 1, fail_ws.plan_result)
    # replan 不再要求重新批准：沿用原批准范围并继续执行。
    check("replan keeps executing instead of asking again",
          fail_ws.plan_result["status"] == "approved" and fail_ws.plan_mode is False,
          (fail_ws.plan_result["status"], fail_ws.plan_mode))
    check("replan keeps the approval scope",
          "s1" in fail_ws.plan_result["approval"]["step_ids"], fail_ws.plan_result["approval"])
    check("replan resumes execution",
          fail_ws.plan_result["execution"]["status"] == "running",
          fail_ws.plan_result.get("execution"))
    check("replan keeps history",
          any(item.get("revision") == old_revision for item in fail_ws.plan_result["history"]),
          fail_ws.plan_result.get("history"))
    # 退回重写的草稿不进历史修订：用户只该看到最终方案那一版。
    draft_hist_ws = new_workspace()
    draft_hist_ws.plan_mode = True
    draft_hist_ws.dispatch("submit_plan", {
        "plan": "草稿一", "objective": "草稿目标", "steps": [{"id": "s1", "title": "做"}],
    })
    draft_hist_ws.reject_plan(feedback="再想想")
    draft_hist_ws.dispatch("submit_plan", {
        "plan": "草稿二", "objective": "草稿目标", "steps": [{"id": "s1", "title": "做"}],
    })
    check("rejected drafts stay out of revision history",
          draft_hist_ws.plan_result["history"] == [],
          draft_hist_ws.plan_result.get("history"))
    check("revision number still advances after a rejected draft",
          draft_hist_ws.plan_result["revision"] == 2, draft_hist_ws.plan_result["revision"])

    # 回滚只对"真的执行过"的版本有意义：先批准、执行失败，再 replan 出新版。
    rollback_ws = new_workspace()
    rollback_ws.plan_mode = True
    rollback_ws.plan_guard = "deny"
    rollback_ws.dispatch("submit_plan", {
        "plan": "第一版",
        "objective": "第一版目标",
        "steps": [{"id": "s1", "title": "一"}],
    })
    rollback_ws.approve_plan(mode="all")
    rollback_ws.update_plan_step("s1", "running")
    rollback_ws.update_plan_step("s1", "failed", note="x")
    rollback_ws.replan_plan(
        plan="第二版", objective="第二版目标",
        steps=[{"id": "s1", "title": "二"}], reason="重来",
    )
    old_rev = rollback_ws.plan_result["revision"]
    rolled = rollback_ws.rollback_plan(1)
    check("rollback creates new revision",
          rolled["revision"] == old_rev + 1, rolled)
    check("rollback is pending", agent.plan_is_pending(rolled), rolled)
    check("rollback re-enters plan mode", rollback_ws.plan_mode is True, rollback_ws.plan_mode)

    # ---------- replan merges into the running steps ----------
    merge_ws = new_workspace()
    merge_ws.plan_mode = True
    merge_ws.plan_guard = "deny"
    merge_ws.dispatch("submit_plan", {
        "plan": "多步",
        "objective": "多步目标",
        "steps": [{"id": f"s{i}", "title": f"第{i}步"} for i in range(1, 4)],
    })
    merge_ws.approve_plan(mode="all")
    merge_ws.update_plan_step("s1", "running")
    merge_ws.update_plan_step("s1", "done", note="已完成一", evidence="pytest ok")
    merge_ws.update_plan_step("s2", "running")
    merge_ws.update_plan_step("s2", "failed", note="炸了")
    # 模型把新步骤插在第 3 步之前，并把已完成的 s1 原样列上
    merge_ws.replan_plan(
        plan="补两步",
        objective="多步目标（修订）",
        steps=[
            {"id": "s1", "title": "第1步"},
            {"id": "s2", "title": "第2步"},
            {"title": "新加的 2.5"},
            {"title": "新加的 2.6"},
            {"id": "s3", "title": "第3步"},
        ],
        reason="第二步失败，拆细一点",
    )
    merged = merge_ws.plan_result["steps"]
    titles = [step["title"] for step in merged]
    check("replan keeps done status",
          merged[0]["status"] == "done" and merged[0]["note"] == "已完成一"
          and merged[0]["evidence"] == "pytest ok", merged[0])
    check("replan keeps failed status",
          merged[1]["status"] == "failed" and merged[1]["note"] == "炸了", merged[1])
    check("new steps land before the step they precede",
          titles == ["第1步", "第2步", "新加的 2.5", "新加的 2.6", "第3步"], titles)
    check("new steps start pending",
          all(step["status"] == "pending" for step in merged[2:4]), merged[2:4])
    check("new steps are included in the approval scope",
          all(step["id"] in merge_ws.plan_result["approval"]["step_ids"] for step in merged),
          merge_ws.plan_result["approval"])
    # 运行中的步骤在 replan 后回到 pending：老的那次执行已经不在了。
    running_ws = new_workspace()
    running_ws.plan_mode = True
    running_ws.plan_guard = "deny"
    running_ws.dispatch("submit_plan", {
        "plan": "两步", "objective": "两步目标",
        "steps": [{"id": "a", "title": "甲"}, {"id": "b", "title": "乙"}],
    })
    running_ws.approve_plan(mode="all")
    running_ws.update_plan_step("a", "running")
    running_ws.update_plan_step("a", "failed", note="错")
    running_ws.update_plan_step("b", "running")
    running_ws.replan_plan(
        plan="改", objective="两步目标改",
        steps=[{"id": "a", "title": "甲"}, {"id": "b", "title": "乙"}],
        reason="重来",
    )
    statuses = {step["id"]: step["status"] for step in running_ws.plan_result["steps"]}
    check("running step drops back to pending after replan",
          statuses.get("b") == "pending" and statuses.get("a") == "failed", statuses)
    # 模型漏写的旧步骤保留，不会被重排悄悄丢掉
    running_ws2 = new_workspace()
    running_ws2.plan_mode = True
    running_ws2.plan_guard = "deny"
    running_ws2.dispatch("submit_plan", {
        "plan": "三步", "objective": "三步目标",
        "steps": [{"id": "a", "title": "甲"}, {"id": "b", "title": "乙"}, {"id": "c", "title": "丙"}],
    })
    running_ws2.approve_plan(mode="all")
    running_ws2.update_plan_step("a", "running")
    running_ws2.update_plan_step("a", "failed", note="错")
    running_ws2.replan_plan(plan="只写两步", objective="三步目标改",
                            steps=[{"id": "a", "title": "甲"}, {"id": "b", "title": "乙"}],
                            reason="漏了丙")
    kept = [step["id"] for step in running_ws2.plan_result["steps"]]
    check("omitted steps are kept, not dropped", kept == ["a", "b", "c"], kept)

    # ---------- 用户给执行中的计划补说明、约束、加/删步骤 ----------
    edit_ws = new_workspace()
    edit_ws.plan_mode = True
    edit_ws.plan_guard = "deny"
    edit_ws.dispatch("submit_plan", {
        "plan": "编辑用", "objective": "编辑用目标",
        "steps": [{"id": "s1", "title": "一"}, {"id": "s2", "title": "二"}],
    })
    edit_ws.approve_plan(mode="all")
    edit_ws.update_plan_step("s1", "running")
    edited = edit_ws.edit_plan(add_constraint="不要改 config.json")
    check("constraint added", edited.get("constraints") == ["不要改 config.json"], edited.get("constraints"))
    check("constraint shows up in the model-facing plan text",
          "不要改 config.json" in agent.format_plan_record(edited),
          agent.format_plan_record(edited)[-200:])
    try:
        edit_ws.edit_plan(step_id="s1", step_note="正在跑，改不了")
        check("running step cannot be edited", False, "no error")
    except agent.ToolError as exc:
        check("running step cannot be edited", "is running" in str(exc), str(exc))
    edit_ws.update_plan_step("s1", "done", note="ok")
    edited = edit_ws.edit_plan(step_id="s2", step_note="注意顺序")
    step2 = next(step for step in edited["steps"] if step["id"] == "s2")
    check("step user note stored", step2.get("user_note") == "注意顺序", step2)
    check("step note shows up in the plan text",
          "用户说明: 注意顺序" in agent.format_plan_record(edited),
          agent.format_plan_record(edited)[-200:])
    check("editing does not touch step status",
          step2["status"] == "pending", step2["status"])
    added = edit_ws.edit_plan(add_step={"title": "临时加的一步"})
    new_step = added["steps"][-1]
    check("user can add a step", new_step["title"] == "临时加的一步"
          and new_step.get("added_by_user") is True, new_step)
    check("added step joins the approval scope",
          new_step["id"] in added["approval"]["step_ids"], added["approval"])
    try:
        edit_ws.edit_plan(remove_step="s1")
        check("finished step cannot be removed", False, "no error")
    except agent.ToolError as exc:
        check("finished step cannot be removed", "cannot be removed" in str(exc), str(exc))
    removed = edit_ws.edit_plan(remove_step=new_step["id"])
    check("pending step can be removed",
          [step["id"] for step in removed["steps"]] == ["s1", "s2"],
          [step["id"] for step in removed["steps"]])
    check("removed step leaves the approval scope",
          new_step["id"] not in removed["approval"]["step_ids"], removed["approval"])
    try:
        edit_ws.edit_plan()
        check("empty edit rejected", False, "no error")
    except agent.ToolError as exc:
        check("empty edit rejected", "nothing to update" in str(exc), str(exc))

    # ---------- questions ----------
    q_ws = new_workspace()
    q_ws.plan_mode = True
    q_ws.plan_guard = "deny"
    q_ws.dispatch("submit_plan", {
        "plan": "有问题",
        "objective": "有问题的目标",
        "steps": [{"id": "s1", "title": "做"}],
        "questions": [{"id": "q1", "text": "用哪个库?",
                       "recommended": "用标准库"}],
    })
    # 未回答不再拦批准：有推荐答案就按推荐走
    approved_ws = q_ws.approve_plan(
        plan_id=q_ws.plan_result["id"],
        revision=q_ws.plan_result["revision"],
        mode="all",
    )
    check("approve fills the recommended answer",
          approved_ws["questions"][0]["answer"] == "用标准库"
          and approved_ws["questions"][0]["answered_by"] == "recommended",
          approved_ws["questions"][0])
    check("approve is allowed with an unanswered question",
          approved_ws["status"] == "approved", approved_ws["status"])
    # 连推荐答案都没有时也放行，answer 保持为空
    q2_ws = new_workspace()
    q2_ws.plan_mode = True
    q2_ws.plan_guard = "deny"
    q2_ws.dispatch("submit_plan", {
        "plan": "没推荐",
        "objective": "没推荐的目标",
        "steps": [{"id": "s1", "title": "做"}],
        "questions": [{"id": "q1", "text": "随便?"}],
    })
    plain_ok = q2_ws.approve_plan(mode="all")
    check("approve without any answer or recommendation still works",
          plain_ok["status"] == "approved" and plain_ok["questions"][0]["answer"] == "",
          plain_ok["questions"][0])
    q_ws.plan_mode = True
    q_ws.plan_guard = "deny"
    q_record = q_ws.answer_plan_question("q1", "用标准库")
    check("question answer stored",
          q_record["questions"][0]["answer"] == "用标准库"
          and q_record["questions"][0]["answered_by"] == "user", q_record)
    try:
        q_ws.answer_plan_question("missing", "x")
        check("unknown question rejected", False, "no error")
    except agent.ToolError:
        check("unknown question rejected", True)

    # ---------- 最后一步必须给总结 ----------
    sum_ws = new_workspace()
    sum_ws.plan_mode = True
    sum_ws.plan_guard = "deny"
    sum_ws.dispatch("submit_plan", {
        "plan": "要总结", "objective": "要总结的计划",
        "steps": [{"id": "s1", "title": "唯一一步"}],
    })
    sum_ws.approve_plan(mode="all")
    sum_ws.update_plan_step("s1", "running")
    try:
        sum_ws.update_plan_step("s1", "done", evidence="pytest ok")
        check("last step requires summary", False, "no error")
    except agent.ToolError as exc:
        check("last step requires summary", "pass summary" in str(exc), str(exc))
    check("failed summary still leaves the step running",
          sum_ws.plan_result["steps"][0]["status"] == "running",
          sum_ws.plan_result["steps"][0]["status"])
    done_ws_result = sum_ws.update_plan_step("s1", "done", evidence="pytest ok",
                                             summary="改完并验证过了")
    check("summary accepted and the plan completes",
          sum_ws.plan_result["status"] == "completed"
          and sum_ws.plan_result["summary"] == "改完并验证过了",
          sum_ws.plan_result.get("summary"))
    check("summary shows up in the plan text",
          "总结：改完并验证过了" in agent.format_plan_record(sum_ws.plan_result),
          agent.format_plan_record(sum_ws.plan_result)[-200:])

    # ---------- 归档与跨轮次历史 ----------
    arc_ws = new_workspace()
    arc_ws.session_uuid = "abc00001"
    arc_ws.plan_mode = True
    arc_ws.plan_guard = "deny"
    arc_ws.dispatch("submit_plan", {
        "plan": "归档一", "objective": "归档目标一",
        "steps": [{"id": "s1", "title": "做"}],
    })
    arc_ws.approve_plan(mode="all")
    arc_ws.update_plan_step("s1", "running")
    arc_ws.update_plan_step("s1", "done", note="做完了", evidence="pytest ok", summary="一步完成")
    check("plan completed before archiving",
          arc_ws.plan_result["status"] == "completed", arc_ws.plan_result["status"])
    archived = arc_ws.archive_plan()
    check("archive clears the current plan", arc_ws.plan_result is None, arc_ws.plan_result)
    check("archive stores one entry", archived["archived"] == 1, archived)
    stored = agent._load_plan_archive("abc00001")["entries"]
    check("archived plan keeps its objective and steps",
          stored and stored[0]["objective"] == "归档目标一" and len(stored[0]["steps"]) == 1, stored)
    # 已结束的计划在下一轮 submit_plan 时自动归档，并作为全新一版开始
    arc2 = new_workspace()
    arc2.session_uuid = "abc00002"
    arc2.plan_mode = True
    arc2.plan_guard = "deny"
    arc2.dispatch("submit_plan", {
        "plan": "跑完的一版", "objective": "跑完目标",
        "steps": [{"id": "s1", "title": "做"}],
    })
    arc2.approve_plan(mode="all")
    arc2.update_plan_step("s1", "running")
    arc2.update_plan_step("s1", "done", note="完成", evidence="ok", summary="完成")
    check("plan is completed", arc2.plan_result["status"] == "completed",
          arc2.plan_result["status"])
    arc2.plan_mode = True
    arc2.plan_guard = "deny"
    arc2.dispatch("submit_plan", {
        "plan": "第二轮", "objective": "第二轮目标",
        "steps": [{"id": "x1", "title": "第二轮做"}],
    })
    auto_entries = agent._load_plan_archive("abc00002")["entries"]
    check("finished plan is auto-archived by the next submit",
          len(auto_entries) == 1 and auto_entries[0]["objective"] == "跑完目标"
          and auto_entries[0]["archived_reason"] == "superseded",
          [e.get("objective") for e in auto_entries])
    check("a fresh plan starts at revision 1",
          arc2.plan_result["revision"] == 1, arc2.plan_result["revision"])
    check("the new plan is not itself archived yet",
          all(e.get("objective") != "第二轮目标" for e in auto_entries),
          [e.get("objective") for e in auto_entries])
    # 删除按批次
    batches = sorted({str(e.get("archive_batch")) for e in agent._load_plan_archive("abc00001")["entries"]})
    removed = agent.delete_plan_archive("abc00001", batches=batches[:1])
    left = agent._load_plan_archive("abc00001")["entries"]
    check("deleting a batch removes it",
          removed["removed"] >= 1
          and all(str(e.get("archive_batch")) != batches[0] for e in left)
          and removed["remaining"] == len(left),
          (removed, [e.get("archive_batch") for e in left]))
    removed_all = agent.delete_plan_archive("abc00001", clear=True)
    check("clear empties the archive",
          removed_all["remaining"] == 0 and agent._load_plan_archive("abc00001")["entries"] == [],
          removed_all)
    # 未结束的计划不能归档（待批准 / 正在执行都不行）
    arc3 = new_workspace()
    arc3.session_uuid = "abc00003"
    arc3.plan_mode = True
    arc3.plan_guard = "deny"
    arc3.dispatch("submit_plan", {
        "plan": "待批准", "objective": "还没跑完",
        "steps": [{"id": "s1", "title": "做"}],
    })
    try:
        arc3.archive_plan()
        check("pending plan cannot be archived", False, "no error")
    except agent.ToolError as exc:
        check("pending plan cannot be archived",
              "archive is only for finished plans" in str(exc), str(exc))
    arc3.approve_plan(mode="all")
    try:
        arc3.archive_plan()
        check("running plan cannot be archived", False, "no error")
    except agent.ToolError as exc:
        check("running plan cannot be archived",
              "archive is only for finished plans" in str(exc), str(exc))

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
        "objective": "run turn 目标",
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
                                    "summary": "单步计划跑完",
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
        "objective": "stall 目标",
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
