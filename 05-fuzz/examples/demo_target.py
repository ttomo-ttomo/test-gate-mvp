"""DEMO ONLY — 意図的にバグを含む対象。実プロジェクトのコードではない。

validate_message : 「最大2000文字」をUTF-16単位で数えてしまう（絵文字1001個で拒否される）
parse_age        : str.isdigit() は True でも int() できない文字（例: "²"）がある
"""
LIMIT = 2000


def validate_message(text):
    units = len(text.encode("utf-16-le", "surrogatepass")) // 2  # BUG: 文字数ではなくUTF-16単位
    if units > LIMIT:
        raise ValueError("message too long")
    return True


def accepts_iff_within_limit(text, result, exc):
    """仕様（例: 最大2000文字をコードポイントで数える）に基づく性質。人間が承認した前提で使う。"""
    accepted = exc is None
    assert accepted == (len(text) <= LIMIT), (
        f"{len(text)}文字なのに{'受理' if accepted else '拒否'}（期待は{'受理' if len(text) <= LIMIT else '拒否'}）")


def parse_age(text):
    """数字だけの文字列なら年齢(int)、そうでなければNone。例外は仕様上出さない。"""
    if text.isdigit():
        return int(text)  # BUG: "²" や "①" は isdigit() が True だが int() が ValueError
    return None
