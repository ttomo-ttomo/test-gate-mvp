#!/usr/bin/env python3
"""Deterministic metamorphic-relation runner (standard library only).

A metamorphic relation (MR) does not say what one output must be. It says how two
outputs must relate when the input is changed in a known way. This runner
generates many inputs from a fixed seed, applies each *human-approved* relation,
and reports violations with a minimized counterexample.

No LLM calls, no third-party packages. A passing MR does NOT prove the individual
outputs are correct; it only shows that this relation was not violated.
"""
from __future__ import annotations

import argparse
import importlib.util
import random
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

HERE = Path(__file__).resolve().parent
DEFAULT_TABLE = HERE.parent / "01-human-review" / "METAMORPHIC_RELATIONS.md"
COLUMNS = ["ID", "対象機能", "関係（入力の変換 → 出力が満たす関係）", "仕様の根拠", "承認"]
APPROVALS = {"pending", "approved", "blocked"}
ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
SHRINK_BUDGET = 500


class InputError(Exception):
    pass


class SubjectAssertion(RuntimeError):
    """The subject's own `assert` failed. Reported as ERROR, never as a relation violation."""


@dataclass(frozen=True)
class Relation:
    """One metamorphic relation implemented in code.

    generate(rng) -> source input
    check(x, rng) -> None, raising AssertionError when the relation is violated.
        `rng` is re-created from the same seed on every call, so shrinking is stable.
    shrink(x) -> iterable of smaller inputs (optional; lists/str/bytes/int/tuples
        are shrunk automatically).
    """

    id: str
    generate: Callable[[random.Random], Any]
    check: Callable[[Any, random.Random], None]
    shrink: Optional[Callable[[Any], Iterable[Any]]] = None


def from_transform(id, subject, generate, transform, relate, shrink=None) -> Relation:
    """Build the common 'change the input, compare two outputs' relation.

    transform(x, rng) -> follow-up input
    relate(source_output, follow_up_output) -> True when the relation holds
    """

    def call(value):
        try:
            return subject(value)
        except AssertionError as exc:
            raise SubjectAssertion(f"対象関数内の assert が失敗: {exc}") from exc

    def check(x, rng):
        follow_up = transform(x, rng)
        source_out, follow_out = call(x), call(follow_up)
        if not relate(source_out, follow_out):
            raise AssertionError(
                f"source output={source_out!r}\nfollow-up input={follow_up!r}\nfollow-up output={follow_out!r}")

    return Relation(id, generate, check, shrink)


def shrink_candidates(x) -> Iterable[Any]:
    """Greedy delta-debugging candidates: drop items/chunks, never edit element contents.

    Dropping can still break an input rule the generator guarantees (e.g. a list that
    must be non-empty); give the Relation its own `shrink` in that case.
    """
    if isinstance(x, tuple):
        for i, part in enumerate(x):
            for smaller in shrink_candidates(part):
                yield x[:i] + (smaller,) + x[i + 1:]
    elif isinstance(x, (list, str, bytes)):
        n = len(x)
        size = n // 2
        while size >= 1:
            for start in range(0, n, size):
                yield x[:start] + x[start + size:]
            size //= 2
    elif isinstance(x, int) and not isinstance(x, bool) and x != 0:
        yield 0
        yield x // 2
        yield x - 1 if x > 0 else x + 1


def minimize(relation: Relation, x, check_seed: str):
    shrink = getattr(relation, "shrink", None) or shrink_candidates
    tries = 0
    progress = True
    while progress and tries < SHRINK_BUDGET:
        progress = False
        for candidate in shrink(x):
            tries += 1
            if tries > SHRINK_BUDGET:
                break
            try:
                relation.check(candidate, random.Random(check_seed))
            except AssertionError:
                x, progress = candidate, True
                break
            except Exception:
                continue  # a different kind of failure; do not mix it into this one
    return x


def safe(text: str) -> str:
    """Make text printable even when a message echoes a lone surrogate from the input."""
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def short(value, limit=300) -> str:
    text = repr(value)
    return text if len(text) <= limit else text[:limit] + f"... (repr {len(text)}文字)"


def execute(relation: Relation, trials: int, seed: str):
    """Return (status, trials_run, detail). status: PASS / FAIL / ERROR."""
    for i in range(trials):
        x = relation.generate(random.Random(f"{seed}/{relation.id}/{i}/gen"))
        check_seed = f"{seed}/{relation.id}/{i}/chk"
        try:
            relation.check(x, random.Random(check_seed))
        except AssertionError as exc:
            small = minimize(relation, x, check_seed)
            lines = [f"試行 {i + 1}/{trials} で関係が成立しなかった",
                     f"最小化した入力: {short(small)}"]
            try:
                relation.check(small, random.Random(check_seed))
            except AssertionError as final:
                exc = final
            lines += [line if len(line) <= 400 else line[:400] + '...' for line in str(exc).splitlines()]
            return "FAIL", i + 1, lines
        except Exception as exc:  # the subject or the relation itself crashed
            return "ERROR", i + 1, [f"試行 {i + 1}/{trials} で例外: {type(exc).__name__}: {exc}",
                                    f"入力: {short(x)}"]
    return "PASS", trials, []


def load_check_module():
    path = HERE.parent / "03-analyzer" / "check.py"
    spec = importlib.util.spec_from_file_location("test_gate_check", path)
    if spec is None or spec.loader is None or not path.is_file():
        raise InputError(f"表の読み取りに必要なファイルがありません: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def read_table(path: Path) -> dict:
    check = load_check_module()
    try:
        _, rows = check.table(path, COLUMNS)
    except check.InputError as exc:
        raise InputError(str(exc)) from exc
    table = {}
    for row, _ in rows:
        rid = row["ID"]
        if rid.startswith("MR-EXAMPLE"):
            continue
        if not ID_PATTERN.fullmatch(rid) or rid in table:
            raise InputError(f"無効または重複した関係ID: {rid}")
        if row["承認"] not in APPROVALS:
            raise InputError(f"承認値が不正: {rid}={row['承認']}")
        if row["承認"] == "approved" and row["仕様の根拠"] in ("", "-"):
            raise InputError(f"承認済みなのに仕様の根拠がない: {rid}")
        table[rid] = row
    return table


def load_relations(spec_path: Path, extra_paths: list) -> list:
    if not spec_path.is_file():
        raise InputError(f"関係定義ファイルがありません: {spec_path}")
    for entry in [str(HERE), str(spec_path.parent), *extra_paths]:
        if entry not in sys.path:
            sys.path.insert(0, entry)
    sys.modules.setdefault("mr", sys.modules[__name__])  # lets specs `from mr import ...`
    spec = importlib.util.spec_from_file_location("mr_user_spec", spec_path)
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        raise InputError(f"関係定義を読み込めない: {type(exc).__name__}: {exc}") from exc
    try:
        relations = list(module.relations() if hasattr(module, "relations") else getattr(module, "RELATIONS", []))
    except Exception as exc:
        raise InputError(f"relations() が失敗: {type(exc).__name__}: {exc}") from exc
    seen = set()
    for relation in relations:
        if not all(hasattr(relation, name) for name in ("id", "generate", "check")):
            raise InputError("RELATIONS の要素は Relation（id / generate / check を持つ）である必要がある")
        if not isinstance(relation.id, str) or not ID_PATTERN.fullmatch(relation.id) or relation.id in seen:
            raise InputError(f"無効または重複した関係ID: {relation.id}")
        seen.add(relation.id)
    return relations


def run(args) -> int:
    table = read_table(args.table)
    relations = load_relations(args.spec, args.path)
    implemented = {r.id for r in relations}  # before --only narrows the list
    if args.only:
        relations = [r for r in relations if r.id in args.only]
        missing = set(args.only) - {r.id for r in relations}
        if missing:
            raise InputError(f"指定した関係がコードにない: {', '.join(sorted(missing))}")
    print(f"seed={args.seed} trials={args.trials}")
    print("| ID | 承認 | 結果 | 試行 | 備考 |")
    print("| --- | --- | --- | --- | --- |")
    details, failed, incomplete = [], False, not relations
    if not relations:
        print("| - | - | HOLD | 0 | 関係が未登録 |")
    for relation in sorted(relations, key=lambda r: r.id):
        row = table.get(relation.id)
        approval = row["承認"] if row else "表に行なし"
        if approval != "approved" and not args.explore:
            incomplete = True
            print(f"| {relation.id} | {approval} | HOLD | 0 | 人間が承認するまで実行しない |")
            continue
        status, count, lines = execute(relation, args.trials, args.seed)
        note = "成立しなかった関係あり" if status == "FAIL" else "例外" if status == "ERROR" else "違反は見つからなかった"
        if approval != "approved":
            incomplete = True
            status = "EXPLORE_" + status
            note = "未承認の探索実行。仕様の関係と確認できるまで不具合とは扱わない"
        else:
            failed = failed or status != "PASS"
        print(f"| {relation.id} | {approval} | {status} | {count} | {note} |")
        if lines:
            details.append((relation.id, status, lines))
    for rid in sorted(set(table) - implemented):
        incomplete = True
        print(f"| {rid} | {table[rid]['承認']} | UNIMPLEMENTED | 0 | 表にあるがコードにない |")
    for rid, status, lines in details:
        print(f"\n### {rid} {status}\n")
        print("```text\n" + safe("\n".join(lines)) + "\n```")
    print("\nPASS は「この関係の違反が見つからなかった」だけで、個々の出力が正しい証明ではない。")
    return 1 if failed or (args.strict and incomplete) else 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="承認済みメタモルフィック関係を多数の入力で検証する")
    parser.add_argument("--spec", type=Path, required=True, help="RELATIONS を定義したPythonファイル")
    parser.add_argument("--table", type=Path, default=DEFAULT_TABLE, help="人間が承認する関係の表")
    parser.add_argument("--trials", type=int, default=200, help="関係ごとの入力数（既定200）")
    parser.add_argument("--seed", default="1", help="再現用シード（同じ値なら同じ入力列）")
    parser.add_argument("--only", action="append", default=[], metavar="MR_ID", help="指定した関係だけ実行")
    parser.add_argument("--path", action="append", default=[], help="import用に追加するディレクトリ")
    parser.add_argument("--explore", action="store_true", help="未承認の関係も探索として実行（CI判定には使わない）")
    parser.add_argument("--strict", action="store_true", help="HOLD・未実装・探索実行・関係0件も終了1")
    args = parser.parse_args(argv)
    if args.trials < 1:
        print("INPUT_ERROR: --trials は1以上", file=sys.stderr)
        return 2
    try:
        return run(args)
    except (InputError, OSError, UnicodeError) as exc:
        print(f"INPUT_ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
