"""Standard-library regression checks for the metamorphic-relation runner."""
import ast
import importlib.util
import io
import random
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("mr_runner_under_test", BASE / "mr.py")
mr = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = mr
sys.modules["mr"] = mr  # specs do `from mr import ...`
SPEC.loader.exec_module(mr)

DEMO_SPEC = BASE / "examples" / "demo_spec.py"
DEMO_TABLE = BASE / "examples" / "DEMO_RELATIONS.md"
HEADER = ("| ID | 対象機能 | 関係（入力の変換 → 出力が満たす関係） | 仕様の根拠 | 承認 |\n"
          "| --- | --- | --- | --- | --- |\n")

SPEC_TEXT = '''
from mr import Relation, from_transform

def ok(xs):
    return sum(xs)

def boom(xs):
    raise RuntimeError("subject crashed")

def gen(rng):
    return [rng.randint(0, 9) for _ in range(rng.randint(0, 5))]

RELATIONS = [
    from_transform("MR-OK", ok, gen, lambda x, rng: rng.sample(x, len(x)), lambda a, b: a == b),
    from_transform("MR-CRASH", boom, gen, lambda x, rng: x, lambda a, b: True),
]
'''


class RunnerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.spec = self.dir / "spec.py"
        self.spec.write_text(SPEC_TEXT, encoding="utf-8")
        self.table = self.dir / "table.md"

    def write_table(self, *rows):
        self.table.write_text("# T\n\n" + HEADER + "".join(rows), encoding="utf-8")

    def execute(self, *args, spec=None, table=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = mr.main(["--spec", str(spec or self.spec), "--table", str(table or self.table), *args])
        return code, out.getvalue(), err.getvalue()

    def test_demo_finds_the_seeded_bugs_and_passes_the_correct_one(self):
        code, out, _ = self.execute(spec=DEMO_SPEC, table=DEMO_TABLE)
        self.assertEqual(code, 1)
        self.assertIn("| MR-DEMO-01 | approved | FAIL |", out)
        self.assertIn("| MR-DEMO-02 | approved | PASS | 200 |", out)
        self.assertIn("| MR-DEMO-03 | approved | FAIL |", out)
        self.assertIn("| MR-DEMO-04 | approved | FAIL |", out)

    def test_same_seed_same_output_and_other_seed_still_finds(self):
        first = self.execute(spec=DEMO_SPEC, table=DEMO_TABLE)
        self.assertEqual(first, self.execute(spec=DEMO_SPEC, table=DEMO_TABLE))
        other = self.execute("--seed", "99", spec=DEMO_SPEC, table=DEMO_TABLE)
        self.assertIn("| MR-DEMO-04 | approved | FAIL |", other[1])

    def test_counterexample_is_minimized(self):
        demo = self._load_demo()
        relation = next(r for r in demo.RELATIONS if r.id == "MR-DEMO-04")
        status, _, lines = mr.execute(relation, 200, "1")
        self.assertEqual(status, "FAIL")
        text = "\n".join(lines)
        self.assertIn("joined=[]", text)  # one item, page size 2: the smallest failing shape
        items = text.split("items=")[1].split(" size=")[0]
        self.assertEqual(len(ast.literal_eval(items)), 1)

    def _load_demo(self):
        spec = importlib.util.spec_from_file_location("demo_spec_under_test", DEMO_SPEC)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_unapproved_relation_is_held_and_not_run(self):
        self.write_table("| MR-OK | 合計 | 並べ替えても同じ | 仕様3.1 | pending |\n")
        code, out, _ = self.execute("--only", "MR-OK")
        self.assertEqual(code, 0)
        self.assertIn("| MR-OK | pending | HOLD | 0 |", out)
        self.assertEqual(self.execute("--only", "MR-OK", "--strict")[0], 1)

    def test_missing_table_row_is_held(self):
        self.write_table()
        _, out, _ = self.execute("--only", "MR-OK")
        self.assertIn("| MR-OK | 表に行なし | HOLD |", out)

    def test_approved_passing_relation_exits_zero_even_strict(self):
        self.write_table("| MR-OK | 合計 | 並べ替えても同じ | 仕様3.1 | approved |\n")
        code, out, _ = self.execute("--only", "MR-OK", "--strict")
        self.assertEqual(code, 0)
        self.assertIn("| MR-OK | approved | PASS | 200 |", out)

    def test_explore_runs_unapproved_but_never_fails_the_build(self):
        self.write_table("| MR-DEMO-04 | ページ | 結合すると全件 | 未確認 | pending |\n")
        code, out, _ = self.execute("--explore", "--only", "MR-DEMO-04", spec=DEMO_SPEC)
        self.assertEqual(code, 0)
        self.assertIn("EXPLORE_FAIL", out)
        self.assertEqual(self.execute("--explore", "--strict", "--only", "MR-DEMO-04", spec=DEMO_SPEC)[0], 1)

    def test_crash_in_subject_is_error_not_pass(self):
        self.write_table("| MR-CRASH | x | y | 仕様 | approved |\n")
        code, out, _ = self.execute("--only", "MR-CRASH")
        self.assertEqual(code, 1)
        self.assertIn("| MR-CRASH | approved | ERROR |", out)
        self.assertIn("subject crashed", out)

    def test_table_row_without_code_is_reported(self):
        self.write_table("| MR-GHOST | x | y | 仕様 | approved |\n")
        _, out, _ = self.execute("--only", "MR-OK")
        self.assertIn("| MR-GHOST | approved | UNIMPLEMENTED |", out)

    def test_only_does_not_report_other_implemented_relations_as_missing(self):
        code, out, _ = self.execute("--only", "MR-DEMO-02", "--strict", spec=DEMO_SPEC, table=DEMO_TABLE)
        self.assertEqual(code, 0)
        self.assertNotIn("UNIMPLEMENTED", out)

    def test_assert_inside_subject_is_error_not_relation_violation(self):
        self.spec.write_text(SPEC_TEXT + (
            "def guarded(xs):\n    assert len(xs) < 3, 'internal precondition'\n    return sum(xs)\n"
            "RELATIONS.append(from_transform('MR-GUARD', guarded, gen, lambda x, rng: x[::-1], lambda a, b: a == b))\n"),
            encoding="utf-8")
        self.write_table("| MR-GUARD | x | y | 仕様 | approved |\n")
        code, out, _ = self.execute("--only", "MR-GUARD")
        self.assertEqual(code, 1)
        self.assertIn("| MR-GUARD | approved | ERROR |", out)
        self.assertIn("internal precondition", out)

    def test_message_with_lone_surrogate_is_still_reported(self):
        self.spec.write_text(
            "from mr import Relation\n"
            "def check(x, rng):\n    assert False, 'bad input: ' + x\n"
            "RELATIONS = [Relation('MR-SUR', lambda rng: 'a\\ud800', check)]\n", encoding="utf-8")
        self.write_table("| MR-SUR | x | y | 仕様 | approved |\n")
        code, out, _ = self.execute()
        self.assertEqual(code, 1)
        self.assertIn("bad input: \\ud800", out)  # minimized: the "a" is dropped

    def test_malformed_relation_objects_are_input_errors(self):
        self.write_table()
        for body in ("RELATIONS = [object()]\n", "RELATIONS = []\ndef relations():\n    raise KeyError('x')\n"):
            self.spec.write_text(body, encoding="utf-8")
            self.assertEqual(self.execute()[0], 2, body)

    def test_approved_without_basis_is_input_error(self):
        self.write_table("| MR-OK | 合計 | 並べ替えても同じ | - | approved |\n")
        code, _, err = self.execute()
        self.assertEqual(code, 2)
        self.assertIn("仕様の根拠", err)

    def test_bad_inputs_are_input_errors(self):
        self.write_table()
        self.assertEqual(self.execute(spec=self.dir / "nope.py")[0], 2)
        self.assertEqual(self.execute("--only", "MR-NONE")[0], 2)
        self.assertEqual(self.execute("--trials", "0")[0], 2)
        self.table.write_text("# no table\n", encoding="utf-8")
        self.assertEqual(self.execute()[0], 2)

    def test_default_shrink_never_edits_element_contents(self):
        self.assertTrue(all(len(c) < 3 for c in mr.shrink_candidates(["abc", "d", "e"])))
        self.assertIn(["abc", "e"], list(mr.shrink_candidates(["abc", "d", "e"])))
        self.assertEqual(list(mr.shrink_candidates(random.Random(1).random())), [])


if __name__ == "__main__":
    unittest.main()
