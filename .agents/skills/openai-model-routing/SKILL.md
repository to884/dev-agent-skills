---
name: openai-model-routing
description: Codex CLI に渡す OpenAI のモデルを GPT-6.3 Astra、GPT-6.2 Sol、GPT-6 Luna から選ぶときと、reasoning effort の段を決めるときに使う。各モデルを選ぶ条件と単価、ChatGPT ログインの共有 allowance と API 従量の違い、ask-codex と multi-agent-dispatch での指定方法、モデルを変えたときのキャッシュの扱いを提供する。Codex へ委譲する前、複数モデルで比較する前、effort の段を決めるときに参照する。
---

# OpenAI モデルの選び分け

このスキルでの既定は GPT-6.3 Astra の `medium`。委譲スクリプトの既定は `high` なので、選んだ effort を明示する（「effort の決め方」）。
このスキルは、既定から外す理由があるかの判定と、外すときの指定方法を持つ。
Claude 側のモデル選択は `claude-model-routing`。判定の軸は同じで、候補と経路と課金の形が違う。

## 使う場面

- Codex へ 1 つのタスクを委譲する前（`ask-codex`）
- 複数モデルに同じタスクを解かせる前（`multi-agent-dispatch`）。どの記号を選ぶか
- 判断が薄く量だけが多い作業を Codex に流す前。成果を機械的に検算できるものに限る
- 作者が「Codex はどのモデルで走らせるか」と尋ねたとき

「割り当て」を上から見て Astra に落ちるなら、何も言わずそのまま進む。
作者がすでにモデルか effort を指定しているなら、判断を求められない限り触れない。

## 制約 1：GPT を使う手は Codex CLI への委譲だけ

Claude Code のセッションは GPT にならない。GPT を使うのは Codex CLI（`codex exec`）を子として起こすときで、経路は 2 つ。

1. **ask-codex**：1 つのタスクを 1 モデルに渡し、最終メッセージを受け取る
2. **multi-agent-dispatch**：同じタスクを Claude と Codex の最大 4 体に渡し、成果を集める

作者が Codex を直接使っている場面でこちらにできるのは提案だけ。切り替えは作者が Codex 側の `/model` か `config.toml` で行う。

ChatGPT ログインで GPT-6.3 Astra を使うには Codex CLI 0.177.1 以降が必要。各スクリプトの `check` で、実際に選ばれる CLI のパスとバージョンを確かめる。別の実行ファイルを選ぶ場合は `ASK_CODEX_EXE` または `DISPATCH_CODEX` にそのパスを指定する。 [OpenAI の利用条件](https://help.openai.com/en/articles/20001275-chatgpt-work-and-codex)

## 制約 2：課金の形が 2 つある

| 認証 | 課金 | この環境 |
| --- | --- | --- |
| ChatGPT ログイン | プランに含まれる Work と Codex の共有 allowance。5 時間窓と週窓はプランに応じて適用される | こちら。`codex login status` が `Logged in using ChatGPT` |
| API キー | トークン単価の従量 | 使っていない |

allowance の消費はタスク、モデル、effort で変わる。Plus と Standard Business の 5 時間あたりの推定メッセージ数は `references/notes.md` を参照する。
モデルを切り替えても allowance は戻らない。作者のプランと残量は未確認なので、長い委譲や dispatch の `all` の前に Settings → Usage を見てもらう。

単価表は API の値。ChatGPT ログインでは費用の桁の見当にだけ使い、作者への費用の説明は allowance の消費で言う。

## 制約 3：モデルを変えるとキャッシュは再利用できない

OpenAI のプロンプトキャッシュもモデルごとに別で、切り替えると引き継げない。GPT-6 以降の API では、最後の書き込み・再利用から最低 30 分保持され、それより長く保持される場合もある。30 分を超えた再利用は保証しない。
Codex は `exec resume` で同じセッションを続けられる（`ask-codex` の `--resume`、`dispatch` のレビュー段階）。文脈の継続とキャッシュへの命中は別で、再開だけでキャッシュの再利用を保証しない。

GPT-6.3 Astra と GPT-6.2 Sol の API 従量では、リクエスト全体の入力が 272K トークンを超えると、そのリクエスト全体に入力とキャッシュ 2 倍、出力 1.5 倍の単価が適用される。割増を避けるときは、材料に加えて指示、ツール定義、再開時の履歴、実行中に増えるツール結果を含む入力総量を見積もり、余裕を持って 272K 未満に収める。材料だけを分割しても、同じセッションに履歴が積み上がれば境界を超え得る。ChatGPT ログインの allowance にも同じ倍率が適用されるかは未確認なので、この API 料金を根拠に一律の分割を要求しない。

## 判定と割り当て

軸は `claude-model-routing` と同じ 4 つ。

1. **難度**：正解までが一本道か。設計の選択や仮説の切り分けを要するか
2. **持ち越すステップ**：判断と制約と依存関係を保持し続けるステップ数
3. **訂正の費用**：検査のあとに残る分で測る
4. **判断の薄さ**：読む量と書く量に対して下す判断が少ないか。軽いモデル（Luna、Sol）を選ぶ方向にだけ使う

上から見て、最初に当てはまった行で決める。条件はモデルの能力ではなく割り当ての条件。

| 順 | モデル | ID | `ask-codex --model` | `dispatch` 記号 | $/1M 入力・出力 | 条件 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | GPT-6 Luna | `gpt-6-luna` | `gpt-6-luna` | 無し | 0.1・0.5 | 判断が薄く量だけが多い。受入条件が確定し、成果を機械的に検査できる |
| 2 | GPT-6.2 Sol | `gpt-6.2-sol` | `sol` | C | 2・10 | 手順が決まっていて既存のパターンを踏襲する。受入条件が確定し、成果を機械的に検査できる |
| 3 | GPT-6.3 Astra | `gpt-6.3-astra` | `astra`（既定） | D | 8・40 | 既定。上のどれにも当てはまらない |

API では GPT-6.3 Astra と GPT-6.2 Sol の文脈窓は 1,050,000、最大入力は 922,000、最大出力は 128,000。両モデルの API で固定の effort を指定するときは `low` から `max` までを使う。

## effort の決め方

effort はモデルより先に動かす。モデルの世代を切り替えたときは、使い慣れたタスクで結果を確かめてから effort を調整する。

| 段 | OpenAI の用途 | GPT-6.3 Astra / GPT-6.2 Sol |
| --- | --- | --- |
| `none` | 推論が要らない遅延重視。分類、短い取得 | 不可 |
| `low` | 道具呼びと多段の判断を速く安く | 可 |
| `medium` | 計画と複雑な推論の釣り合い | このスキルの既定 |
| `high` | 難しい推論、複雑なデバッグ、深い計画 | 可 |
| `xhigh` | 深い調査、長く走る agentic な作業 | 可 |
| `max` | 最難の作業 | 可 |
| `ultra` | サブエージェントへ並行して委任する | ローカルの Codex のモデル一覧に掲載。`codex exec` での動作は未確認 |

Codex CLI では `-c model_reasoning_effort="<段>"`。`ask-codex` と `dispatch` の `--effort` は `medium|high|xhigh` に絞ってあり、既定は `high`。`low` や `max` を使うにはスクリプトの `EFFORTS` を広げるか、`codex exec` を直接呼ぶ。
両スクリプトは Codex に effort を明示して渡すため、省略すると `config.toml` の設定よりスクリプトの既定 `high` が優先される。このスキル経由の `ask-codex` では、別の段を選ぶ理由や作者の指定がなければ `--effort medium` を必ず明示する。`dispatch` では、実行前に対象の Codex エージェントの `effort` に `{"run":"medium","review":"medium"}` を明示する。全員に同じ段を適用する場合は `init --effort medium` でもよい。スクリプト自体の既定値は変更しない。

段ごとの計測値は無い。Anthropic の曲線（`claude-model-routing`）を GPT に当てはめない。OpenAI が書いているのは次の 3 つだけ。

- 上げると allowance を多く使い、結果が良くなるとは限らない
- 足りない情報や権限は effort では補えない。結果に抜けがあるなら、上げる前に指示と材料を確かめる
- 段は allowance の固定量を決めるものではない

当たりが付かないときは `medium`。委譲前に決め、結果を見てから上げる。`xhigh` 以上は allowance の残りを見てから。

## 経路 1：ask-codex

```powershell
python .agents/skills/ask-codex/scripts/ask_codex.py ask --task-file <path> --model astra --effort medium
```

`--model` は `astra`（GPT-6.3 Astra）、`sol`（GPT-6.2 Sol）、またはモデル ID そのもの（`gpt-6.3-astra`、`gpt-6.2-sol`、`gpt-6-luna`）。
委譲の条件と prompt に書くものは `claude-model-routing` の経路 1 と同じ。Codex 向けに次を足す。

- 必要なテストと検証範囲
- `--mode`。読むだけなら `analysis`、書かせるなら `edit`
- 指示、ツール定義、履歴、ツール結果を含む入力総量の見積もり。API 従量で割増を避ける場合は、前述の 272K の境界と実行中の増加を考慮して材料と履歴を絞る

`high` 以上、調査、実装は `--detach` で切り離し、`wait` で受け取る。

## 経路 2：multi-agent-dispatch

新規 run では C が GPT-6.2 Sol、D が GPT-6.3 Astra。Astra だけを選ぶには `init --agents D` を使う。Luna など別のモデルを使う場合や、既存の run でモデルを切り替える場合は、実行前に対象エージェントの `model` と `label` を `run.json` でそろえる。`label` はログ、状態表示、総括用プロンプトに使われる。
`init --effort` は全員の実行・レビューに同じ段がかかる（総括は別設定）。GPT だけ変えるなら `run.json` の対象エージェントの `effort` を `{"run":"medium","review":"medium"}` のように段階ごとに書く。作者が指定した段や、このスキルで理由を持って選んだ段があれば、その値を使う。

## 提案の書き方

作者に Codex 側の切り替えを薦めるときは、`claude-model-routing` の経路 2 と同じ 4 点を 1 段落で書く。費用は allowance の消費で言い、API 単価で言わない。

## してはいけないこと

- GPT-6.3 Astra または GPT-6.2 Sol に `none` を指定する
- Anthropic の effort 計測値を GPT に当てはめて書く
- API 単価を ChatGPT ログインの費用として作者に伝える
- API 従量の割増を避ける際に、材料だけを数えて入力総量が 272K 未満だと判断する
- API の長文入力の割増倍率を、ChatGPT ログインの allowance にも適用されるものとして説明する
- allowance の残りを確かめずに `xhigh` 以上や dispatch の `all` を薦める
- `ultra` を確かめずに使えるものとして書く
- allowance を戻す目的でモデルを切り替える提案をする
- 確認していない特性や単価を推測で書く
- 作者の判断が要る作業を委譲する

## 典拠と実測値

単価、段、allowance の推定値とその典拠は `references/notes.md`。
OpenAI がモデルを増減したとき、Codex を更新したときは同ファイルの確認日を更新する。単価の典拠は developers.openai.com のモデルページ。

## 関連

- `claude-model-routing`：判定の軸の定義と委譲の条件はこちらが持つ
- `ask-codex`、`multi-agent-dispatch`：経路
