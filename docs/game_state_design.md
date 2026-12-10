# ゲーム状態設計 — VM-1e
基準日: 2026-12-10 / Phase 1 / 設計ベースライン v0.2

VM-0a〜0e: ACCEPTED、Phase 0: CLOSED（配置ユーザー確認済み）。VM-1a〜1h: ACCEPTED（会話上の設計承認）、Phase 1: CLOSED（文書配置確認済み）。Phase 2: CURRENT、VM-2a: ACCEPTED / CLOSED。アプリケーション実装・実API・実機検証は未実施。
Scenario不変、GameState正式状態、InteractionState候補/処理、PresentationState C#表示/音声。GameState: session_id, scenario_id, scenario_digest, phase, state_version, turn_count, discovered_clue_ids, revealed_testimony_ids, character_state, conversation_history, deduction_result。公開投影のみC#へ。心理値0〜100、初期30/60/10、同一質問で反復加算しない、証拠ロック禁止、通常非表示。変化量/表情閾値はPhase 5で確定。表情は真偽の証明ではない。

TITLE → PREPARING → BRIEFING → INVESTIGATING → DEDUCTION → EVALUATING → RESULT。DEDUCTIONから調査に戻れる、EVALUATING取消で未確定状態へ戻る。RESULTから調査不可。中断/終了でCLOSED、再挑戦は新ID。初期はメモリ内のみ、途中セーブ/プロセス異常終了後の完全復元なし。

ターン: IDLE → ANALYZING → GENERATING → VALIDATING → PROPOSED → COMMITTED → PRESENTED → IDLE。確定前失敗/取消は候補破棄。TurnProposal: session_id, turn_id, request_id, proposal_id, base_state_version, reply_text, proposed_clue_ids, proposed_testimony_ids, proposed_expression。心理変化・履歴・証拠・turn_countは確定まで変更しない。

C#質問→Python検証済み候補→C#表示準備（未表示）→commit_turn→Python原子的確定→確定済み公開状態→C#表示→任意の音声再生。正式な確定境界はPython側のゲーム状態確定処理。確定応答紛失は同ID再送または公開状態の再取得で復旧する。画面表示に失敗した場合は公開状態を再取得して同期する。再同期が完了するまで次の調査入力を受け付けない。確定後の中断は確定済み証拠と履歴を保持する。TTS失敗はテキスト継続。競合は単一状態所有者の受理順。旧session/request/turn/version/playback IDを検証。FW IDとは独立。プロセス死亡は再開始案内。

## 不変条件
- INV-001: 真相変更禁止
- INV-002: 未定義証拠登録禁止
- INV-003: 証拠重複禁止
- INV-004: 未確定候補による正式状態更新禁止
- INV-005: 旧セッション応答排除
- INV-006: 旧バージョン更新拒否
- INV-007: 心理値0〜100
- INV-008: 結果確定後変更禁止
- INV-009: 公開状態の未開示真相禁止
- INV-010: 失敗・取消で確定証拠を消さない
- INV-011: 履歴再生で証拠再登録しない
- INV-012: 確定の冪等性
- INV-013: 不正遷移拒否
- INV-014: 終了済みゲーム更新禁止

エラー: LLM/意図解析失敗は状態保持・再質問、出力不正は拒否/安全な応答、STT再入力、TTSテキスト継続、通信は再同期、シナリオ不正は開始拒否。生成中手動取消は必須、生成中の音声検出は未確約。
