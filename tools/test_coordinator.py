"""Offline integration tests. Real local Git and Cargo, deterministic model stand-ins."""
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch

from coordinator import assignment, coordinate, locate, mapping
from evaluate_team import GOAL, TARGETS, fixture
from project_repair import repair, run


class LocalRoles:
    plan = json.dumps(dict(zip("AB", GOAL.split(", and "))))
    verdict = "PASS"

    def __init__(self):
        self.prompts = []
        self.answers = {"pct": "pct.clamp(0, 100)", "units": "units.clamp(1, 25)"}

    def ask(self, role, payload):
        self.prompts.append((role, payload))
        return {"plan": self.plan, "audit": self.verdict}[role]

    def code(self, home, work, target, task, feedback):
        self.prompts.append(("code", feedback))
        return self.answers[target.names[0]]


class TeamTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        fixture(self.root)
        self.roles = LocalRoles()
        home = patch.object(Path, "home", return_value=self.root / ".git" / "cache")
        home.start()
        self.addCleanup(home.stop)

    def team(self):
        result = coordinate(self.root, GOAL, TARGETS, self.roles)
        self.assertEqual(run(["git", "status", "--porcelain"], self.root), "")
        return result

    def change_test(self, assertion):
        (self.root / "src/lib.rs").write_text(
            "pub mod discount;\npub mod quantity;\n#[test] fn check() { " + assertion + " }\n")
        run(["git", "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
             "commit", "-qam", "Change contract"], self.root)

    def test_pair_and_cache_rerun_checks_and_audit(self):
        first = self.team()
        self.assertEqual(first["controls"], {"A": "test", "B": "test"})
        self.assertEqual(first["patch"].count("diff --git"), 2)
        self.assertEqual([role for role, _ in self.roles.prompts], ["plan", "code", "code", "audit"])
        self.assertEqual(set(self.roles.prompts[-1][1]), {"goal", "proposals"})
        second = self.team()
        self.assertEqual(second["patch"], first["patch"])
        self.assertEqual(second["worker_jobs"], 0)
        self.assertEqual(second["review_calls"], 1)
        self.assertEqual(second["controls"], first["controls"])

    def test_unseen_three_file_restock_case(self):
        goal = ("Clamp stock counts to 0 through 500 inclusive, and "
                "increase replenishment by 5 using saturating addition, and "
                "enforce package sizes between 2 and 12 inclusive.")
        scope = ["src/stock.rs:stock", "src/replenish.rs:replenish", "src/pack.rs:pack"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            fixture(root, case="restock")
            self.roles.plan = json.dumps(dict(zip("ABC", goal.split(", and "))))
            self.roles.answers = {"count": "count.clamp(0, 500)",
                                  "amount": "amount.saturating_add(5)",
                                  "size": "size.clamp(2, 12)"}
            first = coordinate(root, goal, scope, self.roles)
            self.assertEqual(first["controls"], dict(A="test", B="test", C="test"))
            self.assertEqual(first["patch"].count("diff --git"), 3)
            self.assertEqual(first["worker_jobs"], 3)
            again = coordinate(root, goal, scope, self.roles)
            self.assertEqual(again["patch"], first["patch"])
            self.assertEqual(again["worker_jobs"], 0)
            self.assertEqual(again["review_calls"], 1)
            self.assertEqual(run(["git", "status", "--porcelain"], root), "")

    def test_expired_bundle_must_pass_changed_tests(self):
        self.assertIsNotNone(self.team()["patch"])
        self.change_test("assert_eq!(discount::discount(200), 80); assert_eq!(quantity::quantity(0), 1);")
        result = self.team()
        self.assertEqual(result["attempts"][0]["source"], "memory")
        self.assertEqual(result["attempts"][0]["failed"], "test")
        self.assertEqual(result["review_calls"], 0)
        self.assertEqual(result["worker_jobs"], 4)
        self.assertIsNone(result["patch"])

    def test_coverage_for_only_one_target_withholds_whole_patch(self):
        self.change_test("assert_eq!(discount::discount(200), 100);")
        result = self.team()
        self.assertEqual(result["controls"], {"A": "test", "B": "passed"})
        self.assertEqual(result["review_calls"], 0)
        self.assertIsNone(result["patch"])

    def test_reviewer_has_veto_and_rejection_is_not_cached(self):
        self.roles.verdict = "PASS with reservations"
        self.assertIsNone(self.team()["patch"])
        self.roles.verdict = "FAIL"
        retry = self.team()
        self.assertEqual(retry["worker_jobs"], 2)
        self.assertIsNone(retry["patch"])

    def test_untracked_source_withholds_patch(self):
        original_code = self.roles.code
        def create_extra(home, work, target, task, feedback):
            (work / "src/unexpected.rs").write_text("// unexpected source\n")
            return original_code(home, work, target, task, feedback)
        self.roles.code = create_extra
        with self.assertRaisesRegex(ValueError, "Untracked files"):
            self.team()
        self.assertNotIn("audit", [role for role, _ in self.roles.prompts])
        self.assertEqual(run(["git", "status", "--porcelain"], self.root), "")

    def test_invalid_expression_is_never_built(self):
        self.roles.answers["units"] = 'units; panic!()'
        with patch("coordinator.evaluate", return_value={"failed": "test"}) as check:
            result = self.team()
            check.assert_called_once()
        self.assertIsNone(result["patch"])
        self.assertEqual(result["review_calls"], 0)

    def test_missing_and_duplicate_targets_fail_closed(self):
        for bad in ['{"A":"a","A":"b","B":"c"}', '{"A":true,"B":"ok"}', '["a","b"]']:
            with self.assertRaises(ValueError):
                mapping(bad, {"A": None, "B": None})
        self.roles.plan = '{"A":"one"}'
        result = self.team()
        self.assertEqual(result["worker_jobs"], 0)
        self.assertIsNone(result["patch"])

    def test_planner_cannot_introduce_or_drop_limits(self):
        for phrase in ["apply this discount to the price", "Clamp discount percentages"]:
            with self.assertRaises(ValueError):
                assignment(json.dumps(dict(A=phrase, B=GOAL.split(", and ")[1])),
                           {"A": None, "B": None}, GOAL)

    def test_scope_and_dirty_checkout(self):
        with self.assertRaises(ValueError):
            coordinate(self.root, GOAL, [TARGETS[0]] * 2, self.roles)
        for spec in ["../outside.rs:x", "src/lib.rs:order_bounds", "src/discount.rs:other"]:
            with self.assertRaises(ValueError):
                locate(self.root, spec)
        (self.root / "src/link.rs").symlink_to("discount.rs")
        with self.assertRaises(ValueError):
            locate(self.root, "src/link.rs:discount")
        with self.assertRaises(ValueError):
            self.team()
        self.assertFalse(self.roles.prompts)

    def test_green_baseline_skips_team_but_single_refactor_works(self):
        self.change_test("assert_eq!(discount::discount(5), 5);")
        self.assertIsNone(self.team()["patch"])
        self.assertFalse(self.roles.prompts)
        with patch("project_repair.propose", return_value="pct.clamp(0, 100)"):
            result = repair(self.root, "src/discount.rs", 2, ["pct"], "Clamp to 100", "unused")
        self.assertIn("pct.clamp", result["patch"])
