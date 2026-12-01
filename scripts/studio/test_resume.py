"""Offline regression checks for the approved development retry."""
import json
import tempfile
import unittest
from unittest.mock import Mock, patch

import engine


class RetryTests(unittest.TestCase):
    def test_approved_bonus_scenario_and_new_draft(self):
        def checks(mission, score):
            return [{"do": "text", "selector": selector, "value": value}
                    for selector, value in [("#mission-text", mission), ("#score", score)]]
        drag = {"do": "drag", "selector": "#start", "target": "#end"}
        first = checks("two", "90")
        second = checks("three", "180")
        case = {"seed": {"dot-chain-v1": {"level": 1}}, "steps": [drag, *first, drag, *second]}
        plan = {"tests": [case]}
        self.assertIs(engine.bonus_case(plan), case)
        with self.assertRaises(engine.Stop):
            engine.bonus_case(plan, require_restore=True)
        case["steps"] = [drag, *first, {"do": "reload"}, *first, drag, *second]
        self.assertIs(engine.bonus_case(plan, require_restore=True), case)

    def test_issue25_targeted_plan_repair(self):
        visible = {"do": "visible", "selector": "#mission"}
        click = {"do": "click", "selector": "#start"}
        check = {"do": "text", "selector": "#mission", "value": "다음 미션"}
        good = [visible, click, check]
        for original, replacement, success in [
            ([visible, click], good, True),
            ([visible, click, visible], good, True),
            ([visible, click], [visible, click, visible], False),
        ]:
            scenario = {"name": "보너스 갱신", "seed": {"game": "seed"}, "steps": original}
            other = {"name": "다른 조작", "steps": good}
            plan = {"mode": "update-game", "summary": "미션 갱신", "entry": "index.html",
                    "steps": [{"goal": "미션 갱신", "files": {"script.js": "write"}}],
                    "tests": [other, scenario]}
            ai = Mock()
            ai.ask.side_effect = [{"reports": dict.fromkeys(engine.ROLES, "검토"), "plan": plan}, {"2": replacement}]
            with self.subTest(original=original, success=success):
                if success:
                    fixed, _ = engine.build_plan(ai, "미션 갱신", {}, {})
                    self.assertEqual(fixed, plan | {"tests": [other, scenario | {"steps": good}]})
                else:
                    with self.assertRaises(engine.ScenarioStepsError):
                        engine.build_plan(ai, "미션 갱신", {}, {})
                self.assertEqual(ai.ask.call_count, 2)
                self.assertEqual(ai.ask.call_args.args[1]["scenarios"], {"2": scenario})
                self.assertNotIn("previous_plan", ai.ask.call_args.args[1])

    def test_collect_and_correct_multiple_scenarios_once(self):
        click = {"do": "click", "selector": "#start"}
        check = {"do": "text", "selector": "#mission", "value": "다음"}
        good = [click, {"do": "reload"}, check]
        tests = [{"name": "문구", "steps": [click, click, click]},
                 {"name": "유지", "steps": good},
                 {"name": "새로고침", "steps": [click, {"do": "reload", "extra": "bad"}, check]}]
        plan = {"mode": "update-game", "summary": "갱신", "entry": "index.html",
                "steps": [{"goal": "갱신", "files": {"script.js": "write"}}], "tests": tests}
        ai = Mock()
        ai.ask.side_effect = [{"reports": dict.fromkeys(engine.ROLES, "검토"), "plan": plan}, {"1": good, "3": good}]
        fixed, _ = engine.build_plan(ai, "갱신", {}, {})
        payload = ai.ask.call_args.args[1]
        self.assertEqual(set(payload["scenarios"]), {"1", "3"})
        self.assertIn("단계 2", payload["errors"][3][0])
        self.assertIn("extra", payload["errors"][3][0])
        self.assertIn("허용 필드 ['do']", payload["errors"][3][0])
        self.assertEqual(fixed["tests"][1], tests[1])
        self.assertEqual(ai.ask.call_count, 2)

    def test_planning_resume_avoids_completed_roles(self):
        plan = {"mode": "update-game", "summary": "보너스 미션", "entry": "index.html",
                "steps": [{"goal": "게임 변경", "files": {"script.js": "write"}}],
                "tests": [{"name": "무관한 시험", "steps": [
                    {"do": "click", "selector": "#mute-btn"}, {"do": "reload"},
                    {"do": "text", "selector": "#mute-btn", "value": "음소거 켜짐"}]}]}
        task = "다음 보너스 미션"
        ai = Mock()
        ai.ask.side_effect = [{"reports": dict.fromkeys(engine.ROLES, "검토"), "plan": plan}, plan, plan]
        with tempfile.TemporaryDirectory() as folder, patch.dict(engine.os.environ, STUDIO_PLAN_FILE=folder+"/plan.json"):
            for expected in (2, 3):
                with self.assertRaisesRegex(engine.Stop, "연속 두 드래그"):
                    engine.build_plan(ai, task, {}, {})
                self.assertEqual(ai.ask.call_count, expected)

    def test_wait_for_tokens_before_retry(self):
        error = engine.GroqRateLimit({"Retry-After": "5", "x-ratelimit-reset-tokens": "41.79s"})
        with patch.object(engine, "request", side_effect=[error, {"ok": True}]), patch.object(engine.time, "sleep") as wait:
            self.assertEqual(engine.request_groq("url", {}, {}), {"ok": True})
            wait.assert_called_once_with(42)

    def test_unauthorized_file_rejected(self):
        with self.assertRaises(engine.Stop):
            engine.apply_file_response({"files": {"a.js": "a", "b.js": "b"}}, {"a.js": "write"}, {}, True)

    def test_budget_before_network(self):
        host = "api.groq.com"
        with patch.dict(engine.generation_counts, {host: engine.GENERATION_LIMITS[host]}), patch.object(engine.urllib.request, "urlopen") as network:
            with self.assertRaises(engine.Stop):
                engine.request("https://" + host, "POST", {}, {})
            network.assert_not_called()

    def test_resume_after_qa_environment_failure(self):
        plan = {"steps": [{"files": {"index.html": "write"}}], "mode": "update-game", "tests": []}
        base = {"index.html": b"old"}
        original = Mock()
        original.ask.side_effect = [{"files": {"index.html": "candidate"}}, {"issues": []}]
        identity = [8, 123, "456", "base"]
        with tempfile.TemporaryDirectory() as folder:
            checkpoint = engine.Checkpoint(folder, identity)
            with self.assertRaisesRegex(engine.Stop, "environment"):
                engine.deploy_candidate(original, plan, "", base, Mock(side_effect=engine.Stop("environment")), print, checkpoint=checkpoint)
            self.assertEqual(original.ask.call_count, 2)
            with self.assertRaises(engine.Stop):
                engine.Checkpoint(folder, identity[:-1] + ["other"])
            resumed = Mock()
            assets, _, repairs = engine.deploy_candidate(resumed, plan, "", base, lambda *_: (True, "pass"), print,
                                                        checkpoint=engine.Checkpoint(folder, identity))
            resumed.ask.assert_not_called()
            self.assertEqual((assets["index.html"], repairs), (b"candidate", 0))

    def test_repair_size_uses_serialized_utf8_before_transport(self):
        data = {"browser_result": "시험", "source": {"game.js": "한" * 50}}
        with patch.dict(engine.os.environ, {"GROQ_API_KEY": "fixture", "STUDIO_REPAIR_BYTES": "4096"}), patch.object(engine, "request_groq") as network:
            network.return_value = {"choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]}
            engine.Groq().ask("fixture", data, 100)
            size = len(engine.canonical(network.call_args.args[2]).encode())
            network.reset_mock()
            with patch.dict(engine.os.environ, {"STUDIO_REPAIR_BYTES": str(size - 1)}):
                with self.assertRaisesRegex(engine.Stop, "전송 전 중단"):
                    engine.Groq().ask("fixture", data, 100)
            network.assert_not_called()
            with patch.dict(engine.os.environ, {"STUDIO_REPAIR_BYTES": str(size)}):
                engine.Groq().ask("fixture", data, 100)
            network.assert_called_once()

    def test_repair_gate_uses_same_case_and_keeps_regression(self):
        evidence = {"case": "short"}
        plan = {"tests": [{"name": "long"}, {"name": "short"}], "dot_chain_regression": True}
        qa = Mock(return_value=(True, "PASS"))
        engine.verify_repair(qa, {"game.js": b"candidate"}, plan, evidence)
        self.assertEqual(qa.call_args.args[1], {"tests": [{"name": "short"}], "dot_chain_regression": True})
        self.assertEqual(len(plan["tests"]), 2)
        qa.return_value = False, "legacy drag failed"
        with self.assertRaisesRegex(engine.Stop, "기존 후보 유지"):
            engine.verify_repair(qa, {}, plan, evidence)

    def test_restored_rejected_repair_skips_provider_until_evidence_changes(self):
        scope = {"index.html": "write"}
        plan = {"steps": [{"files": scope}], "mode": "update-game", "tests": []}
        base = {"index.html": b"old"}
        ai = Mock()
        ai.ask.return_value = {"files": {"index.html": "ineffective"}}
        with tempfile.TemporaryDirectory() as folder:
            checkpoint = engine.Checkpoint(folder, ["trial"])
            checkpoint.save(base, scope, 1, 0, [])
            def resume(log):
                restored = engine.Checkpoint(folder, ["trial"])
                qa = Mock(return_value=(False, log))
                engine.deploy_candidate(ai, plan, "", base, qa, lambda *_: None, checkpoint=restored)

            with self.assertRaises(engine.RejectedRepair):
                resume("failed case A")
            self.assertEqual(ai.ask.call_count, 1)
            with self.assertRaisesRegex(engine.Stop, "재호출을 중단"):
                resume("failed case A")
            self.assertEqual(ai.ask.call_count, 1)
            with self.assertRaises(engine.RejectedRepair):
                resume("failed case B")
            self.assertEqual(ai.ask.call_count, 2)
            restored = engine.Checkpoint(folder, ["trial"])
            self.assertEqual(restored.state["files"], {"index.html": "old"})

    def test_level_two_short_chain_is_independent(self):
        original = {"level": 2, "score": 1900, "moves": 5, "missionProgress": {"longChain": False}}
        plan = {"tests": [{"seed": {"dot-chain-v1": json.dumps(original)}}]}
        negative = engine.level_two_negative(plan)
        self.assertEqual(negative["seed"]["dot-chain-v1"]["score"], 1980)
        self.assertEqual(negative["steps"][0]["target"], "[data-pos='1']")
        self.assertEqual(json.loads(plan["tests"][0]["seed"]["dot-chain-v1"]), original)


if __name__ == "__main__":
    unittest.main()
