"""Standard-library regression checks for the fuzzer."""
import importlib.util
import io
import json
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("fuzz_under_test", BASE / "fuzz.py")
fz = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = fz
SPEC.loader.exec_module(fz)

DEMO = BASE / "examples" / "demo_target.py"
DEMO_SPEC = importlib.util.spec_from_file_location("fuzz_demo_target", DEMO)
demo = importlib.util.module_from_spec(DEMO_SPEC)
DEMO_SPEC.loader.exec_module(demo)


def staged(text):
    """Four nested conditions: practically unreachable by blind generation."""
    if len(text) >= 4 and text[0] in "abc":
        if text[1].isdigit():
            if text[2].isupper():
                if text[3] == " ":
                    raise RuntimeError("deep bug")


def run(target, prop=None, allow=(), kind="text", iterations=1000, seed="1", boundaries=(), slow=5.0, tracer=None):
    return fz.fuzz(target, prop, allow, kind, iterations, seed, list(boundaries), slow, tracer, [])


class FuzzTests(unittest.TestCase):
    def test_finds_emoji_limit_bug_and_minimizes_to_1001_chars(self):
        findings = run(demo.validate_message, demo.accepts_iff_within_limit, (ValueError,), boundaries=[2000])
        self.assertEqual(len(findings), 1)
        found = next(iter(findings.values()))
        text = found["minimized"]
        self.assertEqual(len(text), 1001)
        self.assertEqual(len(text.encode("utf-16-le")) // 2, 2002)

    def test_without_boundary_hint_the_limit_bug_is_not_found_in_1000_runs(self):
        # Documents why --boundary matters: blind generation rarely reaches 1000+ characters.
        self.assertEqual(run(demo.validate_message, demo.accepts_iff_within_limit, (ValueError,)), {})

    def test_finds_unicode_digit_crash_and_minimizes_to_one_char(self):
        findings = run(demo.parse_age)
        self.assertEqual(len(findings), 1)
        found = next(iter(findings.values()))
        self.assertTrue(found["minimized"].isdigit() and len(found["minimized"]) == 1)
        self.assertRaises(ValueError, int, found["minimized"])

    def test_allowed_exception_is_not_a_finding_but_other_is(self):
        self.assertEqual(run(demo.validate_message, allow=(ValueError,), boundaries=[2000]), {})
        findings = run(demo.validate_message, boundaries=[2000])
        self.assertTrue(any(sig.startswith("EXC ValueError") for sig in findings))

    def test_same_seed_same_findings(self):
        def snapshot():
            found = run(demo.parse_age, seed="7")
            return {k: (v["first"], v["count"], v["minimized"]) for k, v in found.items()}
        self.assertEqual(snapshot(), snapshot())

    def test_coverage_guidance_reaches_what_blind_generation_cannot(self):
        here = str(Path(__file__).resolve().parent)
        self.assertEqual(run(staged, iterations=30000), {})
        findings = run(staged, iterations=30000, tracer=fz.ArcCoverage([here]))
        self.assertEqual(list(findings), [f"EXC RuntimeError@test_fuzz.py:{staged.__code__.co_firstlineno + 6}"])

    def test_slow_call_is_reported(self):
        findings = run(lambda s: time.sleep(0.02), iterations=3, slow=0.01)
        self.assertEqual(list(findings), ["SLOW"])

    def test_property_error_is_not_silently_ignored(self):
        findings = run(lambda s: s, lambda x, r, e: 1 / 0, iterations=3)
        self.assertEqual(len(findings), 1)
        self.assertTrue(next(iter(findings)).startswith("PROPERR ZeroDivisionError"))

    def test_other_kinds_run(self):
        for kind in ("bytes", "int", "ints"):
            self.assertEqual(run(lambda x: x, kind=kind, iterations=300, boundaries=[10]), {})
        self.assertIn("EXC UnicodeDecodeError", next(iter(run(lambda b: b.decode("utf-8"), kind="bytes"))))

    def test_coverage_root_matches_whole_directory_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "src"
            root.mkdir()
            tracer = fz.ArcCoverage([str(root)])
            self.assertTrue(tracer.covers(str(root / "a.py")))
            self.assertFalse(tracer.covers(str(root) + "2/a.py"))
            single = root / "one.py"
            single.write_text("", encoding="utf-8")
            self.assertTrue(fz.ArcCoverage([str(single)]).covers(str(single)))

    def test_safe_prints_lone_surrogates(self):
        self.assertEqual(fz.safe("a\ud800"), "a\\ud800")
        findings = run(lambda s: s.encode("utf-8"))
        self.assertTrue(any("UnicodeEncodeError" in sig for sig in findings))


class CliTests(unittest.TestCase):
    def execute(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = fz.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_exit_codes(self):
        code, out, _ = self.execute("--target", f"{DEMO}:parse_age")
        self.assertEqual(code, 1)
        self.assertIn("EXC ValueError", out)
        code, out, _ = self.execute("--target", f"{DEMO}:validate_message", "--allow", "ValueError", "--iterations", "50")
        self.assertEqual(code, 0)
        self.assertIn("不具合は見つからなかった", out)
        self.assertEqual(self.execute("--target", "nope")[0], 2)
        self.assertEqual(self.execute("--target", f"{DEMO}:missing")[0], 2)
        self.assertEqual(self.execute("--target", f"{DEMO}:parse_age", "--allow", "NotAnError")[0], 2)
        self.assertEqual(self.execute("--target", f"{DEMO}:parse_age", "--allow", "str")[0], 2)
        self.assertEqual(self.execute("--target", f"{DEMO}:parse_age", "--iterations", "0")[0], 2)

    def test_same_arguments_same_output(self):
        args = ("--target", f"{DEMO}:parse_age", "--seed", "5")
        self.assertEqual(self.execute(*args), self.execute(*args))

    def test_emoji_case_end_to_end(self):
        code, out, _ = self.execute(
            "--target", f"{DEMO}:validate_message", "--allow", "ValueError", "--boundary", "2000",
            "--property", f"{DEMO}:accepts_iff_within_limit")
        self.assertEqual(code, 1)
        self.assertIn("1001文字 / UTF-16 2002単位", out)

    def test_save_and_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.execute("--target", f"{DEMO}:parse_age", "--save-dir", tmp)[0], 1)
            saved = list(Path(tmp).glob("finding-*.json"))
            self.assertEqual(len(saved), 1)
            self.assertEqual(json.loads(saved[0].read_text(encoding="utf-8"))["kind"], "text")
            code, out, _ = self.execute("--target", f"{DEMO}:parse_age", "--replay", str(saved[0]))
            self.assertEqual(code, 1)
            self.assertIn("EXC ValueError", out)
            saved[0].write_text(json.dumps({"kind": "text", "input": "12"}), encoding="utf-8")
            self.assertEqual(self.execute("--target", f"{DEMO}:parse_age", "--replay", str(saved[0]))[0], 0)

    def test_target_and_property_from_one_file_share_the_module(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "json.py"  # also must not replace the stdlib json module
            source.write_text(
                "calls = []\n"
                "def target(s):\n    calls.append(s)\n    return len(calls)\n"
                "def prop(x, result, exc):\n    assert result == len(calls)\n", encoding="utf-8")
            code, out, _ = self.execute("--target", f"{source}:target", "--property", f"{source}:prop",
                                        "--iterations", "20")
            self.assertEqual((code, "不具合は見つからなかった" in out), (0, True))
            import json as stdlib_json
            self.assertIs(sys.modules["json"], stdlib_json)

    def test_huge_length_boundary_is_input_error(self):
        code, _, err = self.execute("--target", f"{DEMO}:parse_age", "--boundary", "3000000000")
        self.assertEqual(code, 2)
        self.assertIn("--boundary", err)
        code, _, _ = self.execute("--target", f"{DEMO}:parse_age", "--kind", "int",
                                  "--boundary", "3000000000", "--iterations", "50")
        self.assertNotEqual(code, 2)  # for --kind int the boundary is a value, not a length

    def test_mutation_keeps_boundary_sized_inputs(self):
        import random
        _, mutate = fz.KINDS["text"]
        rng = random.Random(1)
        grown = [len(mutate(rng, "a" * 50001, [50000])) for _ in range(50)]
        self.assertGreater(max(grown), fz.MAX_LEN)

    def test_corpus_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "seed1").write_text("12", encoding="utf-8")
            self.assertEqual(self.execute("--target", f"{DEMO}:parse_age", "--corpus", tmp, "--iterations", "50")[0], 1)
            self.assertEqual(self.execute("--target", f"{DEMO}:parse_age", "--corpus", tmp + "/missing")[0], 2)
            self.assertEqual(self.execute("--target", f"{DEMO}:parse_age", "--corpus", tmp, "--kind", "int")[0], 2)



class SourceHygieneTests(unittest.TestCase):
    def test_no_invisible_or_bidi_characters_in_python_sources(self):
        # They hide what a reviewer reads (GitHub warns on them). Write \\uXXXX escapes instead.
        import unicodedata
        for path in sorted(BASE.parent.glob("0*/**/*.py")):
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                hidden = [f"U+{ord(c):04X}" for c in line
                          if c != " " and unicodedata.category(c) in ("Cf", "Mn", "Zs")]
                self.assertEqual(hidden, [], f"{path.relative_to(BASE.parent)}:{number}")


if __name__ == "__main__":
    unittest.main()
