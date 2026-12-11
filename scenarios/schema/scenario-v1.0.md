# シナリオスキーマ v1.0

固定事件と生成事件は同じJSONスキーマを使う。VM-3aでは構造と局所制約を検証する。

## 共通入力規則

- UTF-8、BOMなし、最大131,072バイト。ルートは単一JSONオブジェクト。オブジェクトと配列の入れ子はルートを1として最大16階層。
- 各オブジェクトで許可するキーは以下に示すもののみ。`?` の付いたフィールドだけ省略できる。余分なキー、必須キー欠落、重複キー、`null`、浮動小数、非有限数を拒否する。整数位置では真偽値を拒否する。
- `text(N)` はUnicodeコードポイントで1〜N文字。前後の空白を除いて空の文字列、LF以外の制御文字、孤立サロゲートを拒否する。長さは空白を含む元の文字列に適用し、値を補正しない。
- IDはASCIIで大文字小文字を区別し、文字列全体を指定の書式に照合する。宣言・参照とも同じ書式を使う。宣言IDはコレクション内で一意。推理候補IDは項目内で一意とし、別項目では再利用できる。ID参照配列に重複は置けない。

| ID | 書式 |
|---|---|
| 事件、事実、証言、証拠 | それぞれ `CASE-`、`FT-`、`TS-`、`CL-` とASCII数字3桁。末尾の `000` は禁止 |
| 人物、回答候補 | `[a-z][a-z0-9]*(?:_[a-z0-9]+)*`、最大48文字 |
| 意図、ルール | 同じ小文字書式で、それぞれ `ask_`、`rule_` が必須。接頭辞を含めて最大48文字 |
| 背景、立ち絵 | 同じ小文字書式で、それぞれ `bg_`、`portrait_` が必須。接頭辞を含めて最大48文字 |

アセットフィールドの値はIDに限る。パス、URL、ドライブ指定、相対移動、拡張子付き名前は拒否する。

## ルートの14キー

| キー | 値 |
|---|---|
| `schema_version` | 文字列 `"1.0"` |
| `metadata` | 下記のメタデータ |
| `world` | 下記の舞台 |
| `characters` | 人物の配列1〜3件 |
| `public_overview` | `text(1200)` |
| `truth` | 下記の真相 |
| `facts` | 事実の配列1〜24件 |
| `testimonies` | 証言の配列0〜12件 |
| `clues` | 証拠の配列3〜5件 |
| `intents` | 意図の配列1〜24件 |
| `deduction_vocabulary` | 下記の推理語彙 |
| `disclosure_rules` | 開示ルールの配列1〜20件 |
| `deduction_rules` | 下記の推理ルール |
| `endings` | 下記の結果文 |

### メタデータ・舞台・真相

| 親キー | フィールド | 値 |
|---|---|---|
| `metadata` | `id` | 事件ID |
| | `title` | `text(80)` |
| | `source` | `"fixed"` または `"generated"` |
| | `genre` | `"mystery"` |
| | `difficulty` | `"standard"` |
| | `estimated_minutes` | 整数10〜15 |
| `world` | `setting`、`location`、`missing_item` | それぞれ `text(120)` |
| | `background_asset_id` | 背景ID |
| | `incident_type` | `"loss"` または `"theft"` |
| `truth` | `actor_id` | 人物ID |
| | `method_id`、`motive_id`、`location_id` | それぞれ候補ID |
| | `summary` | `text(1200)` |

`world.location` はプレイヤーが調査する単一の舞台。`truth.location_id` は事件時点の保管場所を表す。資料には他の場所も記述できる。

### 人物・事実・証言・証拠・意図

| 要素 | フィールド | 値 |
|---|---|---|
| 人物 | `id` | 人物ID |
| | `name` | `text(60)` |
| | `role` | `text(80)` |
| | `interactive` | 真偽値 |
| | `personality` | `text(600)` |
| | `portrait_asset_id?` | 立ち絵ID |
| 事実 | `id` | 事実ID |
| | `canonical_text` | `text(800)` |
| 証言 | `id` | 証言ID |
| | `speaker_id` | 人物ID |
| | `canonical_text` | `text(800)` |
| | `truthfulness` | 文字列 `"true"`、`"false"`、`"mixed"` |
| | `contradicts_fact_ids` | 事実IDの配列0〜8件 |
| 証拠 | `id` | 証拠ID |
| | `title` | `text(100)` |
| | `canonical_evidence` | `text(1000)` |
| | `fact_ids` | 事実IDの配列0〜8件 |
| | `testimony_ids` | 証言IDの配列0〜8件 |
| | `required` | 真偽値 |
| 意図 | `id` | 意図ID |
| | `label` | `text(80)` |
| | `description` | `text(240)` |

`interactive: true` の人物は正確に1件で、その人物の `portrait_asset_id` は必須。各証拠の `fact_ids` と `testimony_ids` の合計は1件以上。

事実は客観事実、証言は発言、証拠は公開資料の単位とする。虚偽の証言による事実の上書きは禁止。質問意図は中立な分類候補で、開示条件は別に定義する。

### 推理語彙・推理ルール・結果文

- `deduction_vocabulary` の全キーは `actor`、`method`、`motive`、`location`。候補は `actor` が1〜3件、他の項目はそれぞれ2〜8件。候補オブジェクトの全キーは `id`、`label: text(100)`、`aliases: text(100)` の配列0〜8件。 `id` は `actor` では人物ID、他では候補ID。推理語彙は項目ごとの中立候補で、正解IDは `truth` に置く。
- `deduction_rules` の全キーは `actor`、`method`、`motive`、`location`。各項目の全キーは `points`（整数25）、`evidence_clue_ids`（証拠IDの配列1〜5件）。
- `endings` の全キーは `complete`、`partial`、`unresolved`。各結果の全キーは `title: text(100)`、`text: text(1200)`。得点帯は完全解決100点、部分解決50・75点、未解決0・25点。得点帯を設定するJSONキーは設けない。採点は正解数のみで、取得証拠数による加減点は行わない。

### 開示ルールと条件

開示ルールの全キーは `id`（ルールID）、`target_clue_id`（証拠ID）、`conditions`（条件ノード）。条件オブジェクトのキーは各形式に示すものだけを許す。

| 形式 | 制約 |
|---|---|
| `{"type":"initial"}` | 条件ツリーの根のみ |
| `{"type":"clue_discovered","clue_id":"CL-001"}` | `clue_id` は証拠ID |
| `{"type":"intent_matches","intent_ids":["ask_example"]}` | 意図IDの配列1〜8件 |
| `{"all":[条件ノード, 条件ノード, ...]}` | 子2〜8件 |
| `{"any":[条件ノード, 条件ノード, ...]}` | 子2〜8件 |

条件ツリーは根を1として最大4階層、1ルール最大32ノード。

後続の評価では、同じ証拠を対象とする複数ルールにORを適用し、`intent_matches` は意図集合の交差が1件以上なら成立とする。開始時に `initial` の対象を登録する。調査中の `clue_discovered` はターン開始時の確定済み集合を参照し、同じターンで取得した証拠は次ターンから前提に使える。証拠に紐づく証言は確定時に登録し、同一IDの再登録を防ぐ。

## 検証と責務

`game.scenario_schema.parse_scenario(data: bytes)` と `load_scenario(path: Path)` は構造検証済みのJSON値をPythonの辞書として返す。ファイルの読み込みは呼び出し元が選んだファイルを対象とし、最大131,073バイトを読み込む。入力中のアセットIDからファイルを探索しない。

| `ScenarioSchemaError.code` | 失敗 |
|---|---|
| `read_error` | ファイルの読み込み失敗 |
| `size_limit` | 入力バイト上限の超過 |
| `invalid_encoding` | 不正UTF-8またはUTF-8 BOM |
| `invalid_json` | 不正なJSON構文または非有限数トークン |
| `duplicate_key` | JSONオブジェクトの重複キー |
| `unsupported_version` | 未対応の文字列版 |
| `invalid_structure` | 構造、型、値域、件数、ID書式、入れ子上限、局所制約の違反 |

例外メッセージはコードごとの固定文言で、元の入力値、ファイルパス、内部例外の詳細を含めない。

- **VM-3a** — 形、型、値域、件数、ID書式と局所制約を検証する。書式上有効な未解決参照は読み込める。
- **VM-3b** — CASE 001本体と物語上の整合、公平性、中立語彙、初期情報のネタバレをレビューする。
- **VM-3c** — この読み込み入口を再利用する。参照解決、素材IDの登録照合、人物語彙の一対一対応、正解IDの語彙登録、証言と矛盾先の整合、根拠の参照と必須指定、到達可能性を検証する。
- **VM-3d以降** — シナリオ採用時の不変化、公開投影、状態確定を担当する。

VM-3aの対応はSCN-02〜05、SCN-12、SCN-01の構造読込部分、SEC-05・SEC-07の構文部分。SCN-01全体とVM-F003の完了は後続で判定する。
