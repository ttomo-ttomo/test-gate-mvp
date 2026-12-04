"""DEMO ONLY — 意図的にバグを含む対象と、そのメタモルフィック関係。

実プロジェクトの仕様・コードではない。使い方を試すための題材で、
MR-DEMO-02 だけがPASSし、他の3件は関係の違反を検出する想定。
"""
import random

from mr import Relation, from_transform

WORDS = ["red", "green", "blue", "apple", "berry", "pie", "tart", "cherry"]


# --- 対象1: 価格合計（floatで足すと順序で結果が変わる） -----------------------
def total_float(prices):
    total = 0.0
    for price in prices:
        total += price
    return total


# --- 対象2: 価格合計（整数のセントで足す。順序に依存しない） ------------------
def total_cents(cents):
    return sum(cents)


# --- 対象3: AND検索（3語以上だとANDがORになるバグ） ---------------------------
def search(docs, terms):
    match = all if len(terms) <= 2 else any  # BUG: 3語目以降でANDが崩れる
    return [d for d in docs if match(t in d.split() for t in terms)]


# --- 対象4: ページネーション（端数ページが落ちるバグ） ------------------------
def page(items, number, size):
    start = (number - 1) * size
    return items[start:start + size]


def page_count(n, size):
    return n // size  # BUG: 切り上げでなく切り捨て


def gen_prices(rng):
    return [round(rng.uniform(0.01, 999.99), 2) for _ in range(rng.randint(2, 8))]


def gen_cents(rng):
    return [rng.randint(1, 99999) for _ in range(rng.randint(2, 8))]


def gen_search(rng):
    docs = [" ".join(rng.sample(WORDS, rng.randint(1, 4))) for _ in range(rng.randint(1, 8))]
    return docs, rng.sample(WORDS, rng.randint(1, 2))


def check_search_and(x, rng):
    docs, terms = x
    extra = [w for w in WORDS if w not in terms]
    narrowed = terms + [rng.choice(extra)]
    before, after = search(docs, terms), search(docs, narrowed)
    assert set(after) <= set(before), f"AND条件を足したのに結果が増えた: {terms} -> {narrowed}\n増えた分: {sorted(set(after) - set(before))}"


def gen_pagination(rng):
    return list(range(rng.randint(0, 12))), rng.randint(1, 5)


def check_pagination(x, rng):
    items, size = x
    pages = [page(items, k, size) for k in range(1, page_count(len(items), size) + 1)]
    joined = [item for chunk in pages for item in chunk]
    assert joined == items, f"全ページを結合しても全件と一致しない: items={items} size={size} joined={joined}"


RELATIONS = [
    from_transform("MR-DEMO-01", total_float, gen_prices,
                   lambda x, rng: rng.sample(x, len(x)), lambda a, b: a == b),
    from_transform("MR-DEMO-02", total_cents, gen_cents,
                   lambda x, rng: rng.sample(x, len(x)), lambda a, b: a == b),
    Relation("MR-DEMO-03", gen_search, check_search_and),
    Relation("MR-DEMO-04", gen_pagination, check_pagination),
]
