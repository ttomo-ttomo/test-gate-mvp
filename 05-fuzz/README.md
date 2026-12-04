# Fuzzテスト（Fuzz Testing）

> 全体像は [../README.md](../README.md)。実行は標準ライブラリだけの [fuzz.py](fuzz.py)。

## 何をするか

人間やAIが列挙しなかった**想定外の入力**を大量に自動生成し、不具合が出ないかを探索する。入力を変えるテストであり、実装を変えるミューテーションテストとは別物。

```text
   生成 ──┐                    ┌─ 想定外の例外    ─┐
 (Unicode,│   ┌────────┐       ├─ プロパティ違反   ├─▶ 不具合として報告
  境界長, ├──▶│ 対象関数 │──────▶┤  (任意)           │    └─ 最小化した入力を保存
  極端な整数)└────────┘       └─ 遅すぎる呼び出し ─┘
   変異 ──┘  ▲
   (--coverage: 新しい行遷移に届いた入力を元にする)
```

**具体例:** 「最大2000文字」のチャット入力欄。実装がUTF-16単位で数えていると、絵文字1001個（2002単位）が拒否される。「2000文字ちょうど」「2001文字」のような人間が思いつく境界例は通るが、**絵文字だけの1001文字**は通らない。`--boundary 2000` を付けると、1999・2000・2001文字の長さを、絵文字・結合文字・全角などの文字種ごとに重点的に試す。

## 30秒で試す（デモ）

意図的にバグを入れたデモ対象で確認できる。デモは実プロジェクトのコードではない。

```bash
# 例1: 2000文字制限（絵文字1001個で拒否される）
python3 test-gate-mvp/05-fuzz/fuzz.py \
  --target test-gate-mvp/05-fuzz/examples/demo_target.py:validate_message \
  --allow ValueError --boundary 2000 \
  --property test-gate-mvp/05-fuzz/examples/demo_target.py:accepts_iff_within_limit
```

```text
| 1 | `PROP@demo_target.py:19` | 11 | 137回目 | 1001文字なのに拒否（期待は受理） |
最小化した入力: '👍👍𝒳😀…'...  [1001文字 / UTF-16 2002単位 / UTF-8 4004バイト]
```

```bash
# 例2: 数字だけなら年齢を返す関数。例外は仕様上出さない
python3 test-gate-mvp/05-fuzz/fuzz.py \
  --target test-gate-mvp/05-fuzz/examples/demo_target.py:parse_age
```

```text
| 1 | `EXC ValueError@demo_target.py:26` | 10 | 6回目 | ValueError: invalid literal for int() with base 10: '①' |
最小化した入力: '①'  [1文字 / UTF-16 1単位 / UTF-8 3バイト]
```

`str.isdigit()` は「①」「²」で `True` だが `int()` できない。人間は「0〜9以外の数字」を思いつきにくい。

## 自分のプロジェクトで使う

対象は **入力を1つ受け取るPython関数**（`module:function` または `file.py:function`）。HTTP APIやCLIは、その入口の関数（バリデーション、パーサ、変換）に絞って渡す。

```bash
python3 test-gate-mvp/05-fuzz/fuzz.py --target myapp.messages:validate \
  --allow myapp.errors.ValidationError --boundary 2000 --iterations 5000
```

| オプション | 意味 |
| --- | --- |
| `--target` | 対象。カレントディレクトリがimport基点（`--path` で追加） |
| `--kind` | 入力の型: `text`（既定）/ `bytes` / `int` / `ints`（整数のリスト） |
| `--allow` | **仕様で許可した例外**（カンマ区切り。例 `ValueError,myapp.errors.ValidationError`）。これ以外の例外はすべて不具合 |
| `--property` | `(入力, 結果, 例外)` を受け取り、違反なら `AssertionError` を投げる関数。省略するとクラッシュ検出だけ |
| `--boundary N` | 仕様上の境界値（繰り返し可）。前後1の長さ・値を重点的に試す。`text`/`bytes` では長さなので 0〜1,000,000、`int`/`ints` では値なので制限なし |
| `--iterations N` / `--seed S` | 試行回数（既定1000）/ 再現用シード（既定 `1`）。同じ値なら同じ入力列 |
| `--coverage` | 新しい行遷移（`sys.settrace` で計測）に届いた入力を変異の元にする。遅くなる。計測対象は既定で対象ファイルのあるディレクトリ（`--cover-root` でディレクトリまたはファイルを指定） |
| `--slow SEC` | この秒数を超えた呼び出しを不具合にする（既定1.0）。**終了後に判定するだけで打ち切らない**ので、無限ループは検出できない。`--coverage` 時は計測の遅れも含むので、しきい値を緩める |
| `--corpus DIR` | 初期入力を置いたディレクトリ（`text`/`bytes`）。実運用で壊れた入力などを入れる |
| `--save-dir DIR` / `--replay FILE` | 最小化した入力をJSONで保存 / 1件だけ再実行して直ったか確認 |

## 人間が決めること

| 決めること | 理由 | 記録先 |
| --- | --- | --- |
| `--allow` に何を入れるか | 「この入力は ValueError で拒否してよい」は仕様の判断。実装が出している例外を全部許可すると、見つかるはずの不具合も消える | 仕様の正本。未定なら `OPEN_QUESTIONS.md` |
| `--property` の中身 | 「2000文字以下は受理」の「文字」が何の単位かは仕様の判断（`OPEN_QUESTIONS.md` の記入例 Q-EXAMPLE-01 と同じ論点） | 承認した受入条件と同じ根拠 |
| 見つかった入力が不具合か | 例外や遅さは「兆候」。仕様に照らして人間が判断する | PR/Issue |

プロパティを書くときは、実装の挙動から逆算しない。デモの `accepts_iff_within_limit` は「コードポイントで数える」という仕様を**仮定**した例で、実プロジェクトでは承認された仕様に置き換える。

## 結果の読み方

| シグネチャ | 意味 |
| --- | --- |
| `EXC 型@ファイル:行` | `--allow` にない例外。同じ型・同じ行は1件にまとめて回数を出す |
| `PROP@ファイル:行` | `--property` が `AssertionError` を投げた |
| `PROPERR 型@…` | プロパティ関数自身の例外（プロパティのバグ） |
| `SLOW` | `--slow` を超えた |

文字列の入力は「N文字 / UTF-16 M単位 / UTF-8 Kバイト」を併記する。単位の食い違いが一目で分かる。終了コード: `0` 見つからなかった、`1` 見つかった、`2` 引数・対象の不備。

**見つかった入力は、人間が不具合と判断したら通常の受入条件テストへ追加する。** Fuzzの探索結果は、直した後も回帰として残す。

## 限界

- 「見つからなかった」は、試した入力の範囲だけの話。正しさの証明ではない。
- 期待値（オラクル）がないとクラッシュしか見つからない。出力の正しさを見たいときは `--property` か、[メタモルフィックテスト](../04-metamorphic/README.md)を併用する。
- `--boundary` を付けないと、1000文字を超える入力はほとんど作られない。デモの例1は、付けずに1000回回しても見つからない（テストで確認済み）。**仕様上の境界値は人間が渡す。**
- `--coverage` は行遷移の新規性だけを見る素朴な実装で、AFL++等ほど強くない。深い条件（4段のネスト等）には届くが、数千〜1万回以上かかることがある。
- 対象は同期のPython関数のみ。外部通信・DB・ファイルを触る関数は、隔離した環境かモックで使う。副作用のある関数を本番に向けて回さない。

## 代替手段・先行例

| 手段 | 向き | このMVPとの違い |
| --- | --- | --- |
| [Hypothesis](https://hypothesis.readthedocs.io/)（Python） | プロパティベーステスト。型に沿った生成と縮小が強力 | 外部パッケージ。生成器・縮小は本MVPより高機能 |
| [Atheris](https://github.com/google/atheris)（Python） | カバレッジ誘導のPython向けFuzzer（libFuzzerベース） | 外部パッケージ。強力だが導入・実行環境の制約が多い |
| AFL++ / libFuzzer | C/C++等のネイティブコード | 言語が違う。本MVPの対象外 |
| [Schemathesis](https://schemathesis.readthedocs.io/) | OpenAPI/GraphQL仕様からAPIをFuzz | HTTP APIそのものを試すならこちら。本MVPは関数単位 |

本MVPは「依存ゼロで1機能に当てる」ための最小版。本格的に回すなら、上の専用ツールへ移し、`--allow` と `--property` に相当する人間の判断（上の表）はそのまま持ち越せる。

## テスト

```bash
python3 -m unittest discover -s test-gate-mvp/05-fuzz/tests -v
```
