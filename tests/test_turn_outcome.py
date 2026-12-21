"""回合结局（outcome）由核心统一产出，各适配层只做显示映射。"""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
import test_tool_extensions as base


def tool_call(name, **kw):
    return dict(
        role="assistant", content="", tool_calls=[dict(
            id="call-" + name, type="function",
            function=dict(name=name, arguments=json.dumps(kw)),
        )],
    )


class Outcomes(unittest.TestCase):
    setUpClass = classmethod(base.Extensions.setUpClass.__func__)

    def setUp(self):
        base.Extensions.setUp(self)
        self.a.SESSION_DIR = str(self.root / "data")
        self.ws.checkpoint_store = self.a.CheckpointStore(str(self.root / "snap"))
        self.addCleanup(self.ws.close)
        self.client = self.a.ChatClient("https://mock.invalid/v1", "", "offline", max_retries=0)

    def run_script(self, script, **opts):
        self.history = [dict(role="system", content="sys"), dict(role="user", content="做事")]
        with patch.object(self.client, "chat", side_effect=script):
            ok = self.a.run_turn(self.client, self.ws, self.history, opts.pop("max_model_calls", 8), **opts)
        return ok

    def test_completed_answer(self):
        ok = self.run_script([dict(role="assistant", content="做完了")])
        self.assertTrue(ok)
        self.assertEqual(self.client.last_turn_outcome, "completed")

    def test_stopped_by_user(self):
        cancel = self.a.threading.Event()
        cancel.set()
        ok = self.run_script([dict(role="assistant", content="不该走到")], cancel_event=cancel)
        self.assertFalse(ok)
        self.assertEqual(self.client.last_turn_outcome, "stopped")

    def test_budget_limit(self):
        # 只有 1 次模型调用，但模型要求再跑一轮工具：预算耗尽，不是「达到最大步数」
        ok = self.run_script([tool_call("list_dir"), dict(role="assistant", content="never")],
                             max_model_calls=1)
        self.assertFalse(ok)
        self.assertEqual(self.client.last_turn_outcome, "budget")

    def test_model_refusal_is_blocked_not_budget(self):
        def script(*a, **k):
            self.client.last_finish_reason = "content_filter"
            return dict(role="assistant", content="")
        ok = self.run_script(script)
        self.assertFalse(ok)
        self.assertEqual(self.client.last_turn_outcome, "blocked")

    def test_exception_is_interrupted(self):
        def script(*a, **k):
            raise RuntimeError("boom")
        with self.assertRaises(RuntimeError):
            self.run_script(script)
        self.assertEqual(self.client.last_turn_outcome, "interrupted")

    def test_chat_error_is_error(self):
        def script(*a, **k):
            raise self.a.ChatError("upstream 502")
        with self.assertRaises(self.a.ChatError):
            self.run_script(script)
        self.assertEqual(self.client.last_turn_outcome, "error")
        # 任务中心的 phase 要与「真中断」分开：模型请求失败是 failed，
        # 不是把网关/网络失败写成「! 中断」。
        a = self.a
        self.assertEqual(a.TASK_PHASE_BY_OUTCOME[a.TURN_OUTCOME_ERROR], "failed")
        self.assertEqual(
            a.TASK_PHASE_BY_OUTCOME[a.TURN_OUTCOME_INTERRUPTED], "interrupted"
        )

    def test_turn_end_event_carries_outcome(self):
        events = []
        self.ws.events.subscribe(lambda e: events.append((e.name, e.data)))
        ok = self.run_script([dict(role="assistant", content="好了")])
        self.assertTrue(ok)
        ends = [data for name, data in events if name == "turn_end"]
        self.assertTrue(ends, "should emit turn_end")
        self.assertEqual(ends[-1].get("outcome"), "completed")
        self.assertTrue(ends[-1].get("ok"))

    def test_adapters_cover_every_outcome(self):
        a = self.a
        outcomes = set(a.TURN_OUTCOMES)
        for name, table in (
            ("TASK_PHASE_BY_OUTCOME", a.TASK_PHASE_BY_OUTCOME),
            ("ACP_STOP_REASON_BY_OUTCOME", a.ACP_STOP_REASON_BY_OUTCOME),
            ("SCHEDULE_OUTCOME_ERRORS", a.SCHEDULE_OUTCOME_ERRORS),
        ):
            # completed / error 不一定都在每张表里（ACP、定时任务各有词表），
            # 但表里的键必须是规范 outcome，值不能是空的。
            self.assertTrue(set(table) <= outcomes, name)
            self.assertTrue(all(v for v in table.values()), name)
        # 任务中心 phase 必须覆盖全部 outcome，否则会退回 "stopped" 兜底。
        self.assertEqual(set(a.TASK_PHASE_BY_OUTCOME), outcomes)


if __name__ == "__main__":
    unittest.main(verbosity=2)
