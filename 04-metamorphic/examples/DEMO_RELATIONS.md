# DEMO_RELATIONS — デモ専用の承認表

> `demo_spec.py` を試すための表。**実プロジェクトの仕様ではない**。実際の表は [01-human-review/METAMORPHIC_RELATIONS.md](../../01-human-review/METAMORPHIC_RELATIONS.md)。

| ID | 対象機能 | 関係（入力の変換 → 出力が満たす関係） | 仕様の根拠 | 承認 |
| --- | --- | --- | --- | --- |
| MR-DEMO-01 | 価格合計（float） | 入力の並び順を変えても合計は同じ | デモ用（根拠なし） | approved |
| MR-DEMO-02 | 価格合計（整数セント） | 入力の並び順を変えても合計は同じ | デモ用（根拠なし） | approved |
| MR-DEMO-03 | AND検索 | 検索語を足すと結果集合は増えない | デモ用（根拠なし） | approved |
| MR-DEMO-04 | ページネーション | 全ページを結合すると全件と一致する | デモ用（根拠なし） | approved |
