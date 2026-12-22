# 典拠と実測値

`SKILL.md` の表と数値の出どころ。モデルが増減したとき、クライアントを更新したときに見直す。

## 典拠と確認日

| 項目 | 典拠 | 確認日 |
| --- | --- | --- |
| 各モデルの ID、単価、文脈窓、特性 | [Claude Platform のモデル一覧](https://platform.claude.com/docs/en/models/overview) | 2026-12-22 |
| キャッシュの単価（読み出しは Fable 5.2 と Opus 5.6 ともに $0.20/1M） | [Claude Platform の料金表](https://platform.claude.com/docs/en/about-claude/pricing) | 2026-12-22 |
| effort の段ごとの計測値と、使える段がモデルで違うこと | `claude-api` スキルの `shared/cost-optimization.md`（Anthropic の計測） | 2026-09-29 |
| 使える effort の段、モデルごとの既定値、5.6 での変更 | [Claude Platform の effort](https://platform.claude.com/docs/en/build-with-claude/effort)、[Claude Code のモデル設定](https://code.claude.com/docs/en/model-config#effort-and-thinking) | 2026-12-22 |
| API でキャッシュを保ったまま effort を変える機能 | [Claude Platform の Per-message effort](https://platform.claude.com/docs/en/build-with-claude/effort-per-message) | 2026-12-22 |
| Opus 5.6、Sonnet 5.6 の必要バージョンとエイリアス | [Claude Code のモデル設定](https://code.claude.com/docs/en/model-config#model-aliases)。2.1.354 以上が必要 | 2026-12-22 |
| Opus 5.6、Sonnet 5.6 の CLI での呼び出し | Claude Code 2.1.354 で `--model claude-opus-5-6` と `--model claude-sonnet-5-6` を指定して個別に実行。両方とも応答 `OK`、終了コード 0。`modelUsage` でそれぞれ指定したモデル ID を確認 | 2026-12-22 |
| モデルメニューの Opus 5.6、Sonnet 5.6 の表示 | Claude Code 2.1.333 の `additionalModelOptionsCache` では両方とも無効で、更新が必要と表示。2.1.354 以上に更新した後の `/model` は未確認 | 2026-12-22 |
| モデルメニューの Haiku の表示 | `/model` のメニュー | 2026-10-31 |
| モデルメニューの Fable の表示と値 | 未確認。2026-11-11 時点の `~/.claude.json` の `additionalModelOptionsCache` は、表示「Fable」、値 `claude-fable-5-1[1m]`、説明「Fable 5.1」のまま。メニューを開いて読み直す | — |
| `model: "fable"` が Fable 5.2 に届く | 実測。子が自分のモデル ID を `claude-fable-5-2` と回答 | 2026-11-11 |
| `model` の `"opus"`、`"sonnet"`、`"haiku"` の解決先 | 未実測（B-484） | — |
| effort 変更時にこのクライアントがキャッシュを保つか | 未実測（B-484） | — |

## キャッシュの挙動の実測値

いずれも 1 例で、前置きの大きさは接続中の MCP サーバー数と子の種別で変わる。桁の見当としてだけ使う。

| 測ったこと | 値 | 条件 |
| --- | --- | --- |
| 委譲の前後で親のキャッシュ | 前は読み 147,444・書き 581、後は読み 148,025 | 2026-09-28、Opus 5 の親 |
| 子の初回 | 書き 68,534、読み 0 | Fable 5.1、`general-purpose` |
| 同じ子の 2 回目 | 読み 70,243 | Haiku 4.5、`claude-code-guide` |
| メニューで切り替えた直後 | 読み 42,111、書き 177,905 | 2026-09-07、Opus 5 から Fable 5.1、アプリ 2.1.260 |

切り替え直後に 42,111 トークン読めている理由は不明。
「切り替え先は全量を書き直す」「最初のターンはキャッシュを使えない」と書かない。
確かめられているのは「元モデルのキャッシュを再利用できない」ことだけ。

## effort の効きの測り方

- 設定ごとに別セッションで測る。会話の途中で変えるとキャッシュが無効になり比較が歪む
- effort 以外はバイト単位で同一にし、モデルも変えない
- 難しい事例を必ず混ぜる。易しい課題では曲線が平らになり、上げる価値が見えない
- 1 件 2 件、数セントの差は雑音。繰り返し試行で確かめる
- 曲線は作業ごとでもモデルごとでもある。モデル移行と大きなプロンプト変更のあとは測り直す
