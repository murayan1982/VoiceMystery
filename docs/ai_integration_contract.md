# AI・通信接続契約 — VM-1f
基準日: 2026-12-10 / Phase 1 / 設計ベースライン v0.2

VM-0a〜0e: ACCEPTED、Phase 0: CLOSED（配置ユーザー確認済み）。VM-1a〜1h: ACCEPTED（会話上の設計承認）、Phase 1: CLOSED（文書配置確認済み）。Phase 2: CURRENT、VM-2a: ACCEPTED / CLOSED。アプリケーション実装・実API・実機検証は未実施。
5役割: Intent Analyzer（公開情報・中立意図候補→intent_ids/referenced_clue_ids/interaction_style/confidence）、Character Responder（v0.1.0では公開情報・今回許可された資料・質問→mode/used_fact_ids/used_testimony_ids）、Deduction Analyzer（回答と中立語彙→4項目ID、曖昧は不明/確認）、Scenario Generator（条件→候補）、Scenario Reviewer（候補全体→問題点）。後二者v1.0.0。役割・処理単位の短寿命セッション。真相や未開示情報を会話モデルへ渡さない。未採用履歴を再供給しない。推理解析には正解を渡さない。confidenceは補助のみ。


v0.1.0のCharacter Responderは、確定済み資料と今回の開示候補に含まれる事実・証言だけを参照する。modeがciteなら重複なしで合計1〜5件、insufficientなら両配列は空。自由文や余分なフィールドを含む応答は候補ごと拒否する。新規証拠があるときはシナリオ順の確定文を使う。新規証拠がないときは選択された資料から本文を組み立て、証言には発言者を付ける。資料不足の本文はアプリの定型文とする。公開IPCのreply_textは確定済み本文を表す。

FW create_text_chat_session(..., project_root=ROOT) / ask_result() / close()。JSON出力はアプリ側で厳密に検証、未知ID・型・未許可参照を拒否。意味矛盾検出は完全保証なし。重要証言・資料はシナリオ確定文をゲーム側で表示。安全な定型応答または確定文フォールバック。AIの自由文で証拠登録不可。AIの生成結果を正式履歴へ追加するのはcommit後のみ。最終推理の解析内容をユーザー確認・修正、採点は確定後、正解候補やヒントを確認画面に出さない。

## IPC
UTF-8 JSON Lines、stdoutはプロトコル専用、ログは安全化して分離。request_id, session_id, protocol_version=1, expected_state_version, command, payload。応答はrequest_id/session_id/protocol_version/status/state_version/payload。新規/health等セッション前のID扱いは実装契約で確定。
```json
{"protocol_version":1,"request_id":"req_001","session_id":"game_001","expected_state_version":3,"command":"investigate","payload":{"text":"予備鍵はありますか？"}}
```
```json
{"protocol_version":1,"request_id":"req_001","session_id":"game_001","status":"proposed","state_version":3,"payload":{"proposal_id":"proposal_001","turn_id":"turn_003","reply_text":"清掃用の予備鍵ならあります。"}}
```
C#は検証済み候補の表示を準備し、commit_turnを送る。Pythonがproposal_idと状態版を照合して原子的にゲーム状態を確定する。この処理を正式な確定境界とする。C#は確定済み公開状態を受け取って画面に表示し、その後、必要に応じて音声を再生する。候補は画面/音声に出さない。

同一確定再送は元の結果（後続状態版不一致判定より先に冪等性確認）、異なる内容の同ID再使用拒否。取消/確定競合は受理順。確定前の取消は候補を破棄し、ゲーム状態を変更しない。確定後の取消では確定済み証拠と履歴を維持する。制御処理とAIワーカー分離。遅延結果は状態更新不可。画面表示失敗時はget_stateで公開状態を再取得して同期する。確定結果が不明な間、および再同期の完了までは次の調査入力を受け付けない。

| 版 | コマンド |
|---|---|
| v0.1.0 | health, get_capabilities, new_game, start_investigation, investigate, commit_turn, cancel_turn, get_state, begin_deduction, resume_investigation, evaluate_deduction, commit_deduction, cancel_deduction, close_game, shutdown |
| v0.2.0 | transcribe, synthesize |
| v1.0.0 | generate_scenario, request_hint |

19論理コマンド。厳密なpayload型・上限・取消の対象ID・再送保持期間は各実装契約で決定。評価候補は解析内容のみ公開し、採点/真相は確定後。

音声: create_voice_input_session/transcribe_audio_result、create_voice_output_session/speak。TTSは確定返信だけ、履歴再生も状態変更なし。録音は16kHz mono PCM16 WAV、30秒上限候補（既存実装）。ヘッドホン再生中割り込み優先。外部送信は明示操作・設定後。

エラー: invalid_request, invalid_phase, session_mismatch, state_conflict, ai_unavailable, invalid_ai_output, disclosure_violation, cancelled, timeout, framework_missing, framework_version, configuration_missing。キー/真相/内部指示を通常ログに含めない。

設定優先: 起動元環境 > root .env > FW .env。VOICEMYSTERY_PROVIDER/MODEL/PYTHON、OPENAI_API_KEY等、FRAMEWORK_VOICE_OUTPUT_REAL_TTS=0、FRAMEWORK_VOICE_OUTPUT_ALLOW_PROVIDER_EXECUTION=0、FRAMEWORK_VOICE_OUTPUT_PROVIDER=elevenlabs、ELEVENLABS_API_KEY（空の例）。実設定/VOICE_MASTER等はPhase 2/5。実APIは明示承認、Fakeはネットなし。通常会話2LLM、追加意味検証0〜1、音声でSTT/TTS各1、合計4〜5回。生成初回+最大3再生成。実測未実施。

### VM-6l-P1-I 生成事件の開始・通知・ヒント

上表の生成・ヒントは論理機能名。実装は既存のUTF-8 JSON Lines、protocol_version 1の要求・応答形式を使う。new_game は従来どおり空payloadで固定CASE-001を開始する。開始・制御では session_id と expected_state_version は null。各要求に異なる request_id を割り当てる。開始・制御のIDは英数字、ハイフン、下線の1〜128文字。

| command | payload | 成功結果 |
|---|---|---|
| new_generated_game | {"conditions":{}} または部分指定 | 新しい公開BRIEFING |
| load_generated_game | {"case_id":"CASE-002"} | 指定事件の公開BRIEFING |
| cancel_game_start | {"target_request_id":"開始ID"} | 取消受付 |
| acknowledge_fallback | {"target_request_id":"開始ID","displayed":true} | 表示結果の受付 |
| get_hint | {} | kind と text |

生成の request_id が親要求IDとなる。条件はシナリオ生成契約の制限に従う。保存済みIDはCASE-002〜999。パス、原本、候補、採用結果、Provider指定は受け付けない。重複キー、余分なフィールド、不正な型は invalid_request。実API無効の新規生成は generation_disabled で事前拒否し、再試行や代替開始を行わない。保存済み事件の読込失敗は stored_scenario_invalid。

開始は調査・推理と同じ直列workerを使い、セッション成立前の取消を cancel_generation と分離する。開始・制御のID再使用や対象不一致は request_conflict、開始中の競合は generation_busy。制御受付は制御側の要求ID、status=ok、session_id と state_version は null、空payload。開始側はworker完了後に元の要求IDで終端応答を一度返す。成功時は新規セッションIDと状態版0が公開BRIEFINGと一致し、ターン数0。取消受付後も開始確定済みなら成功を表示する。確定前の取消は開始を拒否し、保存済み事件は保持する。

生成失敗による代替開始では開始IDで中間応答 status=fallback を返す。session_id と state_version は null、payload は {"code":"scenario_generation_fallback","text":"シナリオの生成に失敗したため、固定事件に切り替えます。"}。WPFは対応する要求・内容を検証して表示し、表示確認後のみ displayed=true を送る。表示失敗は false。確定ロック外で最大30秒待ち、拒否、不正応答、切断、期限切れ、確定前取消では固定事件を開始しない。中間通知は一回限りで、終端を兼ねない。

開始専用の待機は120秒、取消後の終了待ちは最大30秒を目安とし、結果不明の接続は破棄する。自動再送は行わない。通常の調査・推理は5秒、音声は50秒を維持する。これらはオフライン統合の待機条件であり、実APIの通信・費用上限は別途決定する。

get_hint は調査中の session_id と expected_state_version を必須とし、応答で同一セッション・状態版を照合する。kind は specific または general。既存のフェーズ・保留提案・更新元の照合を維持する。

## 設定読み込みの詳細（VM-2f）

- `bridge.config.load_config()` は設定を明示的に読み込み、変更不可の `Configuration` を返す。優先順位は起動元環境、Voice Mysteryルートの `.env`、FWルートの `.env`、安全な既定値の順。両ルートは絶対パスで指定でき、設定ファイルの探索はカレントディレクトリに依存しない。
- 上位設定に存在する空文字は下位設定から補完しない。空のOpenAIモデルとPythonパスはそれぞれ組み込みの既定値を使う。Pythonの既定パスはアプリルートの `.venv/Scripts/python.exe`。明示した相対Pythonパスはアプリルートを基準に解決する。設定ファイルの欠落は許容する。値のない行や構文不正は安全な設定エラーとし、dotenvの変数展開は無効にする。
- LLMプロバイダーは `openai`、`gemini`、`xai`。省略時は `openai`、モデル省略・空白時の既定値はOpenAIに限り `gpt-6-luna`。GeminiとxAIにはモデルを明示する。将来FWの公開factoryへ渡す名前は `openai`、`gemini`、`grok`。FW内部ではGeminiとGrokをそれぞれ `google` と `xai` に正規化する。
- `VOICEMYSTERY_ALLOW_REAL_API` はアプリの実行許可で、既定は `0`。フラグは `0` と `1` を受理する。実TTSの設定上の許可には、アプリの許可に加えて `FRAMEWORK_VOICE_OUTPUT_REAL_TTS` と `FRAMEWORK_VOICE_OUTPUT_ALLOW_PROVIDER_EXECUTION` が両方とも `1` であることが必要。認証情報の有無だけでは実APIは許可されない。
- 許可リスト内の設定項目のみ解決する。公開診断は設定の有無・取得元・実行許可だけを返し、APIキーや `VOICE_MASTER` の内容は公開しない。秘密設定の参照は信頼できる呼び出し元が個別に行う。設定の読込時にプロセス環境の変更やSDKクライアントの生成は行わない。
- VM-2fの実行許可は設定上の判定までとする。FWへの設定適用は後続タスクで扱う。STT固有の実行設定はPhase 5で確定する。モデルの利用可否と実API通信は未検証。

## 共通プロバイダー契約とテスト用Fake（VM-2g）

- `bridge/provider_contract.py` はLLMの `generate`、STTの `transcribe`、TTSの `synthesize` を型付きで定義する。要求と結果を `request_id` で対応付け、結果は `success`、`provider_error`、`timeout`、`cancelled` を区別する。エラーに入力全文、内部プロンプト、認証情報を自動付加しない。
- LLMは `intent_analyzer`、`character_responder`、`deduction_analyzer`、`scenario_generator`、`scenario_reviewer` の5役割を区別する。成功結果の生テキストには空文字と不正JSONも含められる。JSONの解釈・検証、情報開示と状態確定はゲーム側が担当する。
- テストのFakeは登録済み応答を順番に返し、LLMは役割ごとにキューを分ける。未登録・使い切りはテスト用エラーとする。保留・解放・キャンセルは明示的な同期操作で制御し、待機上限と終了処理を持つ。登録した `timeout` はプロバイダー結果の模擬であり、待機上限超過はテスト用エラーとする。キャンセル後の遅延応答は元の要求IDで再現でき、ゲーム側の破棄処理は別途実装・検証する。
- STTは不透明な音声入力参照から登録済みの文字列を返す。Fake TTSの成功値はテスト専用の `FakeAudioRef` とし、実配信用の `AudioArtifactRef` と型を分ける。FakeはファイルI/O、録音、音声生成、再生、外部通信を行わない。
- Fakeはテスト専用で、実API許可が無効な状態でも利用できる。FWのimportや実SDKクライアント生成は行わない。アプリの `xai` をFW公開名 `grok` として渡す処理は実FW接続境界の責務とし、実FWアダプターは後続タスクで扱う。配布用オフラインデモは別機能とする。

## FW接続境界と修正後の受入契約（VM-2h）

- `bridge/framework_runtime.py` はアプリルートから `vendor/ai-character-framework_v6.2.0/` を解決し、FWを専用の隔離Pythonプロセス内で遅延importする。import前にパッケージ構成・先行解決先・既存モジュールを確認し、import後に正規化した参照元と `framework.__version__ == "6.2.0"` を確認する。対象は `framework`、`config`、`llm`、`registry` とパッケージリソースの `presets`、`characters`。読み込み済みの対象外パスは拒否し、モジュールを入れ替えない。未使用の遅延モジュールは解決先のみ検査する。
- 設定はVM-2fの優先順位と空文字を維持する。公開引数を優先し、必要な環境変数は許可リストで子プロセスに渡す。子プロセスは実認証情報を継承せず、`PYTHON_DOTENV_DISABLED=1` とPythonの `-I -B` を使用する。スモークは実 `.env` を含む対象外のファイルアクセスも監視し、dotenvの探索・再補完を許可しない。親プロセスの設定は変更しない。
- アプリの実APIガードOFF時は実LLM・STT・TTSをFW factoryの前で拒否する。アプリの許可がONでも、このオフライン境界から実処理へ接続しない。STT/TTSモック安全経路では公開引数とFW環境の実行ガードを無効にする。テスト用FakeはFW接続から独立し、実ゲーム用アダプターは後続タスクで扱う。
- 現行のText Chat API 4.2は `create_text_chat_session(preset=None, character_name=None, provider=None, model=None, *, project_root=None, max_output_tokens=None, response_mode="character", structured_output=None)` を公開する。VM-6N-03では全役割で `structured_output` を省略し、既存の会話・生成経路を維持する。公開rawは無効で送信前に拒否される。明示モデルは旧IDも含め保持し、TTSはFW既定の `eleven_turbo_v2_5` を使う。
- 当初のFWC-19は実テキストセッションの生成・終了を要求していたが、FW v6.0.0の `create_text_chat_session` は生成時にSDKクライアントを作るため、SDK生成禁止と両立しなかった。修正後FWC-19は、配置済み実FWのルート公開factory、引数、セッションメソッド、SDK生成経路の確認と、factory呼び出し前の実行拒否を対象とする。Realtimeのモックはテキストfactoryの代替証拠に含めない。
- テキストfactory呼び出し、実セッション生成・終了・応答生成は `NOT_RUN / DEFERRED_TO_VM-3g`。VM-3gでは、SDKクライアント生成の許可と実API通信の許可を区別して検証契約を定める。FWC-22の実終了確認はSTT/TTSセッションを対象にする。正式v6.0.0 ZIPとの同一性は `NOT_VERIFIED`。
