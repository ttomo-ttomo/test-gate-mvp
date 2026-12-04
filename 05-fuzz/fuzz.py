#!/usr/bin/env python3
"""Deterministic fuzzer for Python callables (standard library only).

Generates many unusual inputs from a fixed seed (Unicode/emoji, boundary lengths,
control characters, extreme integers), optionally mutates inputs that reached new
code (--coverage), and reports each distinct failure once with a minimized input.

A finding is: an exception the human did NOT list in --allow, a violated
--property, or a call slower than --slow seconds. "No finding" means nothing
unexpected was seen in the inputs tried; it does not prove the target is correct.
No LLM calls, no third-party packages.
"""
from __future__ import annotations

import argparse
import builtins
import hashlib
import importlib
import importlib.util
import json
import os
import random
import sys
import time
from pathlib import Path

SHRINK_BUDGET = 2000
MAX_LEN = 20000
MAX_LENGTH_BOUNDARY = 1_000_000  # --boundary for text/bytes is a length

CHAR_CLASSES = {
    "ascii": [chr(i) for i in range(32, 127)],
    "alnum": list("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"),
    "space": list(" \t\n\r\x0b\x0c\u00a0\u3000\u200b"),
    "control": [chr(i) for i in range(0, 32)] + ["\x7f", "\x85"],
    "latin": list("éèüñßøåçÀİı"),
    "cjk": list("日本語漢字ひらがなカタカナ한글"),
    "combining": ["\u0301", "\u0308", "\u200d", "\ufe0f", "e\u0301"],
    "bidi": list("אבגدهو") + ["\u202e", "\u202d", "\u2066"],
    "digits": list("²³①٣०０１９Ⅻ½"),
    "astral": list("😀🎉👍🔥🙏🚀𠮷𝒳"),
    "zwj": ["👨\u200d👩\u200d👧\u200d👦", "🇯🇵", "👍🏽", "🏳\ufe0f\u200d🌈"],
    "surrogate": ["\ud800", "\udfff"],
}
INTERESTING_TEXT = [
    "", " ", "\x00", "\n", "\r\n", "\x1b[31m", "'", '"', "\\", "' OR '1'='1", "<script>alert(1)</script>",
    "../../etc/passwd", "%s%n", "{}", "{0}", "${x}", "null", "None", "NaN", "-0", "0", "-1", "1e999", "²", "٣",
    "０１", "é", "e\u0301", "İ", "\u200b", "\u202e", "\ufeff", "😀", "\ud800", "日本語", "\u3000",
]
INTERESTING_BYTES = [b"", b"\x00", b"\xff", b"\xef\xbb\xbf", b"\xc3\x28", b"\xed\xa0\x80", b"\xf0\x9f\x98",
                     b"%s%n", b"\r\n", b"' OR 1=1--"]
INTERESTING_INTS = [0, 1, -1, 2, 255, 256, 2 ** 15, 2 ** 31 - 1, 2 ** 31, -2 ** 31, 2 ** 63 - 1, 2 ** 63, -2 ** 63, 2 ** 64]


class InputError(Exception):
    pass


# ---------------------------------------------------------------- generation

def lengths_around(boundaries, rng):
    b = rng.choice(boundaries)
    return max(0, b + rng.choice([-1, 0, 1]))


def gen_text(rng, boundaries):
    r = rng.random()
    if r < 0.12:
        return rng.choice(INTERESTING_TEXT)
    if r < 0.40 and boundaries:
        n = lengths_around(boundaries, rng)
        pool = CHAR_CLASSES[rng.choice(list(CHAR_CLASSES))]
        if rng.random() < 0.7:  # one repeated character: the cheapest way to hit unit-counting bugs
            return rng.choice(pool) * n
        return "".join(rng.choice(pool) for _ in range(n))
    classes = rng.sample(list(CHAR_CLASSES), rng.randint(1, 3))
    pool = [c for name in classes for c in CHAR_CLASSES[name]]
    return "".join(rng.choice(pool) for _ in range(rng.choice([0, 1, 2, 3, 5, 8, 16, 32, 64])))


def gen_bytes(rng, boundaries):
    r = rng.random()
    if r < 0.15:
        return rng.choice(INTERESTING_BYTES)
    if r < 0.40 and boundaries:
        return bytes([rng.choice([0, 0x41, 0xFF, 0xC3])]) * lengths_around(boundaries, rng)
    return bytes(rng.randrange(256) for _ in range(rng.choice([0, 1, 2, 4, 8, 16, 64])))


def gen_int(rng, boundaries):
    r = rng.random()
    if r < 0.3:
        return rng.choice(INTERESTING_INTS)
    if r < 0.6 and boundaries:
        return rng.choice(boundaries) + rng.choice([-1, 0, 1])
    return rng.randint(-1000, 1000)


def gen_ints(rng, boundaries):
    return [gen_int(rng, boundaries) for _ in range(rng.choice([0, 1, 2, 3, 5, 8]))]


# ------------------------------------------------------------------ mutation

def cap(boundaries):
    """Longest input a mutation may produce: never cut below a boundary length."""
    return max(MAX_LEN, max(boundaries, default=0) + 1)


def mutate_seq(rng, x, fresh, unit):
    """Shared edit operators for str (unit=str), bytes and list."""
    x = list(x)
    for _ in range(rng.choice([1, 1, 2, 3])):
        op = rng.randrange(6)
        if op == 0 and x:
            del x[rng.randrange(len(x))]
        elif op == 1:
            x.insert(rng.randint(0, len(x)), fresh())
        elif op == 2 and x:
            x[rng.randrange(len(x))] = fresh()
        elif op == 3 and x and len(x) < MAX_LEN // 4:
            i = rng.randrange(len(x))
            j = min(len(x), i + rng.randint(1, 8))
            x[i:i] = x[i:j] * rng.randint(1, 3)
        elif op == 4 and len(x) > 1:
            i = rng.randrange(len(x) - 1)
            x[i], x[i + 1] = x[i + 1], x[i]
        elif op == 5 and x:
            x = x[:rng.randint(0, len(x))]
    return unit(x)


def mutate_int(rng, x):
    return rng.choice([x + 1, x - 1, x * 2, -x, x ^ (1 << rng.randrange(66)), x + rng.randint(-16, 16), x // 2])


KINDS = {
    "text": (
        gen_text,
        lambda rng, x, b: mutate_seq(
            rng, x, lambda: rng.choice(rng.choice([CHAR_CLASSES["alnum"], CHAR_CLASSES["ascii"], INTERESTING_TEXT, CHAR_CLASSES["astral"]])) or "\x00",
            "".join)[:cap(b)],
    ),
    "bytes": (
        gen_bytes,
        lambda rng, x, b: mutate_seq(rng, x, lambda: rng.randrange(256), bytes)[:cap(b)],
    ),
    "int": (gen_int, lambda rng, x, b: mutate_int(rng, x)),
    "ints": (
        gen_ints,
        lambda rng, x, b: mutate_seq(rng, x, lambda: gen_int(rng, b), list)
        if not x or rng.random() < 0.5 else [mutate_int(rng, v) if rng.random() < 0.3 else v for v in x],
    ),
}


# ---------------------------------------------------------------- minimizing

def shrink_candidates(x):
    if isinstance(x, (str, bytes, list)):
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


def minimize(x, still_fails):
    tries, progress = 0, True
    while progress and tries < SHRINK_BUDGET:
        progress = False
        for candidate in shrink_candidates(x):
            tries += 1
            if tries > SHRINK_BUDGET:
                break
            if still_fails(candidate):
                x, progress = candidate, True
                break
    return x


# ---------------------------------------------------------------- coverage

class ArcCoverage:
    """Line-arc coverage of files under the given prefixes, via sys.settrace."""

    def __init__(self, roots):
        roots = [os.path.abspath(r) for r in roots]
        self.files = {r for r in roots if os.path.isfile(r)}
        # trailing separator: root "/app/src" must not match "/app/src2/x.py"
        self.prefixes = tuple(os.path.join(r, "") for r in roots if r not in self.files)
        self.current = set()

    def covers(self, filename):
        return filename in self.files or filename.startswith(self.prefixes)

    def _global(self, frame, event, arg):
        filename = frame.f_code.co_filename
        if not self.covers(filename):
            return None
        last = [frame.f_code.co_firstlineno]

        def local(frame, event, arg):
            if event == "line":
                self.current.add((filename, last[0], frame.f_lineno))
                last[0] = frame.f_lineno
            return local

        return local

    def call(self, fn, x):
        self.current = set()
        previous = sys.gettrace()
        sys.settrace(self._global)
        try:
            return fn(x)
        finally:
            sys.settrace(previous)


# --------------------------------------------------------------- execution

def safe(text):
    """Make text printable even when it echoes a lone surrogate from the input."""
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def innermost(tb):
    while tb.tb_next:
        tb = tb.tb_next
    return f"{os.path.basename(tb.tb_frame.f_code.co_filename)}:{tb.tb_lineno}"


def evaluate(target, prop, allow, x, slow, tracer=None):
    """Run one input. Return (signature or None, message)."""
    started = time.perf_counter()
    result = exc = None
    try:
        result = tracer.call(target, x) if tracer else target(x)
    except allow as caught:
        exc = caught
    except (Exception, SystemExit) as caught:
        first = (str(caught).splitlines() or [""])[0]
        return f"EXC {type(caught).__name__}@{innermost(caught.__traceback__)}", safe(f"{type(caught).__name__}: {first[:200]}")
    elapsed = time.perf_counter() - started
    if prop is not None:
        try:
            prop(x, result, exc)
        except AssertionError as failed:
            first = (str(failed).splitlines() or ["(メッセージなし)"])[0]
            return f"PROP@{innermost(failed.__traceback__)}", safe(first[:300])
        except Exception as caught:
            return f"PROPERR {type(caught).__name__}@{innermost(caught.__traceback__)}", safe(f"プロパティ関数が例外: {caught}")
    if elapsed > slow:
        return "SLOW", f"{elapsed:.2f}秒かかった（しきい値 {slow}秒）"
    return None, ""


def describe(x):
    if isinstance(x, str):
        units = len(x.encode("utf-16-le", "surrogatepass")) // 2
        size = len(x.encode("utf-8", "surrogatepass"))
        head = x if len(x) <= 60 else x[:60]
        return f"{head!r}{'...' if len(x) > 60 else ''}  [{len(x)}文字 / UTF-16 {units}単位 / UTF-8 {size}バイト]"
    text = repr(x)
    return text if len(text) <= 200 else text[:200] + f"... (repr {len(text)}文字)"


def fuzz(target, prop, allow, kind, iterations, seed, boundaries, slow, tracer, corpus):
    generate, mutate = KINDS[kind]
    rng = random.Random(seed)
    pool = list(corpus)
    seen_arcs = set()
    findings = {}  # signature -> dict

    def check(x):
        return evaluate(target, prop, allow, x, slow, tracer)

    for i in range(iterations):
        if pool and rng.random() < 0.5:
            x = mutate(rng, rng.choice(pool), boundaries)
        else:
            x = generate(rng, boundaries)
        signature, message = check(x)
        if signature:
            found = findings.setdefault(signature, {"first": i + 1, "count": 0, "input": x, "message": message})
            found["count"] += 1
        elif tracer and not tracer.current <= seen_arcs:
            seen_arcs |= tracer.current
            pool.append(x)
    for signature, found in findings.items():
        found["minimized"] = found["input"]
        if signature == "SLOW":  # re-running a slow call up to 2000 times is not worth it
            continue
        quiet = lambda c: evaluate(target, prop, allow, c, slow)
        found["minimized"] = minimize(found["input"], lambda c, s=signature: quiet(c)[0] == s)
        found["message"] = quiet(found["minimized"])[1] or found["message"]
    return findings


# ------------------------------------------------------------------ loading

_LOADED = {}  # resolved path -> module, so --target and --property share one module


def load_file_module(path: Path):
    if path not in _LOADED:
        if str(path.parent) not in sys.path:
            sys.path.insert(0, str(path.parent))
        name = f"_fuzz_file_{path.stem}_{hashlib.sha256(str(path).encode()).hexdigest()[:8]}"
        module_spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(module_spec)
        sys.modules[name] = module  # a private name: never replaces e.g. the stdlib `json`
        module_spec.loader.exec_module(module)
        _LOADED[path] = module
    return _LOADED[path]


def load_callable(spec: str, extra_paths):
    if ":" not in spec:
        raise InputError(f"対象は module:function または file.py:function の形で指定: {spec}")
    where, name = spec.rsplit(":", 1)
    for entry in extra_paths:
        if entry not in sys.path:
            sys.path.insert(0, entry)
    try:
        if where.endswith(".py") or os.sep in where:
            path = Path(where).resolve()
            if not path.is_file():
                raise InputError(f"ファイルがありません: {path}")
            module = load_file_module(path)
        else:
            module = importlib.import_module(where)
        fn = getattr(module, name)
    except (ImportError, AttributeError, SyntaxError) as exc:
        raise InputError(f"{spec} を読み込めない: {type(exc).__name__}: {exc}") from exc
    if not callable(fn):
        raise InputError(f"{spec} は呼び出せない")
    return fn, getattr(module, "__file__", None)


def resolve_exceptions(names):
    classes = []
    for name in names:
        if hasattr(builtins, name):
            cls = getattr(builtins, name)
        else:
            module_name, _, class_name = name.rpartition(".")
            try:
                cls = getattr(importlib.import_module(module_name), class_name)
            except (ImportError, AttributeError, ValueError) as exc:
                raise InputError(f"--allow の例外クラスを解決できない: {name}") from exc
        if not (isinstance(cls, type) and issubclass(cls, Exception)):
            raise InputError(f"--allow は例外クラスのみ: {name}")
        classes.append(cls)
    return tuple(classes)


def encode_input(x):
    return x.hex() if isinstance(x, bytes) else x


def decode_input(kind, value):
    return bytes.fromhex(value) if kind == "bytes" else value


def read_corpus(path: Path, kind):
    if kind not in ("text", "bytes"):
        raise InputError("--corpus は --kind text / bytes のみ")
    if not path.is_dir():
        raise InputError(f"--corpus はディレクトリを指定: {path}")
    items = []
    for entry in sorted(path.iterdir()):
        if entry.is_file():
            data = entry.read_bytes()
            items.append(data if kind == "bytes" else data.decode("utf-8", "replace"))
    return items


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="seed固定のFuzzテスト（想定外の入力で不具合が出ないか探索する）")
    parser.add_argument("--target", required=True, help="module:function または file.py:function。引数は入力1つ")
    parser.add_argument("--kind", choices=sorted(KINDS), default="text", help="入力の型（既定 text）")
    parser.add_argument("--iterations", type=int, default=1000, help="試行回数（既定1000）")
    parser.add_argument("--seed", default="1", help="再現用シード（同じ値なら同じ入力列）")
    parser.add_argument("--allow", default="", help="仕様で許可した例外クラス（カンマ区切り）。それ以外は不具合")
    parser.add_argument("--property", dest="prop", help="module:function。(input, result, exception) を受け取り、違反なら AssertionError")
    parser.add_argument("--boundary", type=int, action="append", default=[], help="仕様上の境界値（例 2000）。前後1の長さ・値を重点的に試す")
    parser.add_argument("--slow", type=float, default=1.0, help="この秒数を超えた呼び出しを不具合として報告（実行後に判定。打ち切りはしない）")
    parser.add_argument("--coverage", action="store_true", help="新しい行遷移に到達した入力を変異の元にする（遅くなる）")
    parser.add_argument("--cover-root", action="append", default=[], help="カバレッジ計測するディレクトリ（既定: 対象ファイルのあるディレクトリ）")
    parser.add_argument("--corpus", type=Path, help="初期入力のファイルを置いたディレクトリ（text/bytes）")
    parser.add_argument("--path", action="append", default=[], help="import用に追加するディレクトリ（既定: カレントディレクトリ）")
    parser.add_argument("--save-dir", type=Path, help="見つけた最小入力をJSONで保存するディレクトリ")
    parser.add_argument("--replay", type=Path, help="保存したJSONを1件だけ再実行")
    args = parser.parse_args(argv)
    if args.iterations < 1:
        print("INPUT_ERROR: --iterations は1以上", file=sys.stderr)
        return 2
    try:
        target, target_file = load_callable(args.target, args.path or [os.getcwd()])
        prop = load_callable(args.prop, args.path or [os.getcwd()])[0] if args.prop else None
        allow = resolve_exceptions([n.strip() for n in args.allow.split(",") if n.strip()])
        corpus = read_corpus(args.corpus, args.kind) if args.corpus else []
        if args.kind in ("text", "bytes"):
            for b in args.boundary:
                if not 0 <= b <= MAX_LENGTH_BOUNDARY:
                    raise InputError(f"--kind {args.kind} の --boundary は長さなので 0〜{MAX_LENGTH_BOUNDARY}: {b}")
        if args.replay:
            data = json.loads(args.replay.read_text(encoding="utf-8"))
            x = decode_input(data["kind"], data["input"])
            signature, message = evaluate(target, prop, allow, x, args.slow)
            print(f"{signature or 'OK'}: {message}\n入力: {describe(x)}")
            return 1 if signature else 0
        tracer = None
        if args.coverage:
            roots = args.cover_root or ([os.path.dirname(os.path.abspath(target_file))] if target_file else [])
            if not roots:
                raise InputError("--coverage には --cover-root が必要")
            tracer = ArcCoverage(roots)
        findings = fuzz(target, prop, allow, args.kind, args.iterations, args.seed,
                        args.boundary, args.slow, tracer, corpus)
        if args.save_dir and findings:
            args.save_dir.mkdir(parents=True, exist_ok=True)
    except (InputError, OSError, UnicodeError, ValueError, KeyError) as exc:
        print(f"INPUT_ERROR: {exc}", file=sys.stderr)
        return 2

    print(f"seed={args.seed} iterations={args.iterations} kind={args.kind} target={args.target}")
    print(f"許可した例外: {', '.join(c.__name__ for c in allow) or 'なし'} / プロパティ: {args.prop or 'なし'}")
    if not findings:
        print("\n不具合は見つからなかった（試した入力の範囲のみ。正しさの証明ではない）")
        return 0
    print("\n| # | シグネチャ | 回数 | 初回 | 概要 |")
    print("| --- | --- | --- | --- | --- |")
    for n, (signature, found) in enumerate(findings.items(), 1):
        print(f"| {n} | `{signature}` | {found['count']} | {found['first']}回目 | {found['message'].replace('|', '/')} |")
    for n, (signature, found) in enumerate(findings.items(), 1):
        print(f"\n### {n}. {signature}\n\n最小化した入力: {describe(found['minimized'])}")
        if args.save_dir:
            name = hashlib.sha256(signature.encode()).hexdigest()[:8]
            path = args.save_dir / f"finding-{name}.json"
            path.write_text(json.dumps({"kind": args.kind, "signature": signature,
                                        "input": encode_input(found["minimized"])}), encoding="utf-8")
            print(f"保存: {path}（`--replay` で再実行）")
    print("\n再現: 同じ引数で再実行（seed固定）。見つかった入力は人間が仕様と照らして不具合か判断し、"
          "確定した期待値は通常の受入テストへ追加する。")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
