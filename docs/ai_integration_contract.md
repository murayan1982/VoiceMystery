# AI・通信接続契約 — VM-1f
基準日: 2026-12-10 / Phase 1 / 設計ベースライン v0.2

VM-0a〜0e: ACCEPTED、Phase 0: CLOSED（配置ユーザー確認済み）。VM-1a〜1h: ACCEPTED（会話上の設計承認）、Phase 1: CLOSED（文書配置確認済み）。Phase 2: CURRENT、VM-2a: ACCEPTED / CLOSED。アプリケーション実装・実API・実機検証は未実施。
5役割: Intent Analyzer（公開情報・中立意図候補→intent_ids/referenced_clue_ids/interaction_style/confidence）、Character Responder（公開情報＋今回許可情報＋正式履歴＋人格→reply_text/used_fact_ids/used_testimony_ids/expression）、Deduction Analyzer（回答と中立語彙→4項目ID、曖昧は不明/確認）、Scenario Generator（条件→候補）、Scenario Reviewer（候補全体→問題点）。後二者v1.0.0。役割・処理単位の短寿命セッション。真相や未開示情報を会話モデルへ渡さない。未採用履歴を再供給しない。推理解析には正解を渡さない。confidenceは補助のみ。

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
