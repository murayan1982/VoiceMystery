# Voice Mystery — 開発タスクリスト

基準日: 2026-12-10 / Phase 1 / 設計ベースライン v0.2

VM-0a〜0eおよびVM-1a〜1hはACCEPTED。Phase 0・1・2はCLOSED。VM-2a〜2hはACCEPTED / CLOSED。ゲーム本体の実装はNOT_STARTED。実API・実機プレイ検証は未実施。

## 運用
NOT_STARTED / READY / DESIGNED / AUTHORIZED / IMPLEMENTED / implemented-awaiting-review / VERIFIED / ACCEPTED / CLOSED / BLOCKED。依存タスク受入後に着手し、実装・コミット・push・公開は個別承認を得る。独立した小規模タスクはまとめてもよい。P番号は当該Phase完了を表す。Phase 3はREADY / NOT_AUTHORIZED。VM-3h以降は未承認・未着手。

## Phase 0: 企画・要件定義（準備）

| ID | タスク | 依存 | 完了条件 | 主担当機能要件 | 状態 |
|---|---|---|---|---|---|
| VM-0a | 基本方針 | - | 基本方針承認 | — | ACCEPTED |
| VM-0b | ゲームルール詳細設計 | 0a | ゲームルール承認 | — | ACCEPTED |
| VM-0c | 機能・非機能要件 | 0b | 69要件承認 | — | ACCEPTED |
| VM-0d | 開発ロードマップ | 0c | 全9フェーズ承認 | — | ACCEPTED |
| VM-0e | 開発タスクリスト | 0d | 83タスク承認 | — | ACCEPTED |

## Phase 1: 基本設計・既存資産調査（準備）

| ID | タスク | 依存 | 完了条件 | 主担当機能要件 | 状態 |
|---|---|---|---|---|---|
| VM-1a | FW v6.0.0公開API調査 | P0 | 公開APIと利用契約確認 | — | ACCEPTED |
| VM-1b | DesktopMina v5.0.0ソース調査 | P0 | 流用候補・ライセンス特定 | — | ACCEPTED |
| VM-1c | 技術スタック確定 | 1a,1b | 言語・UI・依存決定 | — | ACCEPTED |
| VM-1d | シナリオデータ構造 | 1c | 共通スキーマ設計・基準事件の根拠・生成予備検討（実API試験は別途承認） | — | ACCEPTED |
| VM-1e | ゲーム状態設計 | 1d | 状態遷移と不変条件確定 | — | ACCEPTED |
| VM-1f | AI接続契約 | 1a,1e | 入出力・情報開示境界確定 | — | ACCEPTED |
| VM-1g | UI基本設計 | 1c,1e | 画面遷移・操作仕様確定 | — | ACCEPTED |
| VM-1h | テスト・受入設計 | 1d,1e,1f,1g | 検証方法・合格条件確定 | — | ACCEPTED |

## Phase 2: 開発環境構築（準備）

| ID | タスク | 依存 | 完了条件 | 主担当機能要件 | 状態 |
|---|---|---|---|---|---|
| VM-2a | ディレクトリ作成 | P1 | 基本構成作成 | — | ACCEPTED / CLOSED |
| VM-2b | Git初期化 | 2a | ローカルGit確立 | — | ACCEPTED / CLOSED |
| VM-2c | README・LICENSE・除外設定 | 2b | 秘密情報除外確認 | — | ACCEPTED / CLOSED |
| VM-2d | FW v6.0.0導入 | 2c | バージョン固定 | — | ACCEPTED / CLOSED |
| VM-2e | 仮想環境・依存関係 | 2d | 開発環境起動 | — | ACCEPTED / CLOSED |
| VM-2f | API・環境変数設定 | 2e | 優先順位・秘密管理確認 | F051, F052 | ACCEPTED / CLOSED |
| VM-2g | Fakeプロバイダー | 2e | 外部通信なしで検証可能 | — | ACCEPTED / CLOSED |
| VM-2h | FW接続スモークテスト | 2f,2g | 公開API接続確認 | — | ACCEPTED / CLOSED |

## Phase 3: 固定シナリオ試作（v0.1.0）

| ID | タスク | 依存 | 完了条件 | 主担当機能要件 | 状態 |
|---|---|---|---|---|---|
| VM-3a | シナリオスキーマ | P2 | 読み込み・型検証 | F043, F003 | ACCEPTED |
| VM-3b | CASE 001作成 | 3a | 基準シナリオ完成 | — | ACCEPTED |
| VM-3c | シナリオ検証器 | 3b | 構造・参照・到達可能性検証 | F044, F045 | ACCEPTED |
| VM-3d | ゲームセッション | 3c | 開始・終了・リセット | F002, F005, F009, F010, F024 | ACCEPTED |
| VM-3e | タイトル・事件概要UI | 3d | 事件開始操作 | F001, F004 | ACCEPTED |
| VM-3f | キャラクター・調査UI | 3e | 立ち絵・入力欄表示 | F011 | ACCEPTED |
| VM-3g | FWテキスト会話 | 3d,3f | 公開情報のみで応答、未実装開示は拒否。延期した実テキストセッション生成・終了を、SDKクライアント生成と実API通信の許可を分けた契約で検証 | F012, F013, F016 | ACCEPTED |
| VM-3h | 会話バックログ | 3g | 確定会話履歴確認 | F014 | READY / NOT_AUTHORIZED |

VM-3a受入証跡。Windowsで既存77件と新規34件の計111件が合格した。実FW統合7件を含み、スキップは0件。独立レビューでも新規34件が合格した。SCN-01全体とVM-F003の完了判定は後続に残す。

VM-3b受入証跡。既存の `load_scenario()` でCASE 001の読込に成功した。Windowsで全111件が合格し、実FW統合7件を含み、スキップは0件だった。独立レビューで時系列、正解4項目の根拠、開示条件を照合した。素材登録と正式な到達可能性検証はVM-3cで行う。SCN-01全体とVM-F003の完了判定は後続に残す。

VM-3c受入証跡。`load_validated_scenario()` でCASE 001の読み込みに成功し、全5証拠に到達した。Windowsで既存111件と新規20件の計131件が合格した。実FW統合7件を含み、スキップ・未実行は各0件だった。独立レビューではスキーマ34件と検証器20件の計54件が合格した。SCN-01全体とVM-F003の完了判定は後続のゲーム開始経路に残す。

VM-3d受入証跡。CASE 001の検証付き開始、BRIEFINGからINVESTIGATINGへの遷移、初期証拠CL-001の公開、終了と再挑戦での旧ID無効化を確認した。開始失敗時の現セッション保持、採用済みシナリオの不変化、公開スナップショットと正式状態の分離を確認した。Windowsで既存131件と新規17件の計148件が合格した。実FW統合7件を含み、スキップ・未実行は各0件だった。独立レビューでは既存54件と新規17件の計71件が合格した。SCN-01とVM-F003はPython開始経路まで確認済み。UI・IPCを含む完了判定は後続に残す。

VM-3e受入証跡。Windowsの実行報告に基づき、WPFビルドと実ウィンドウでのタイトル・設定への導線（VM-F001）、公開概要の表示（VM-F004）、UI・IPCを通じた固定CASE 001の開始（SCN-01 / VM-F003）、調査開始時のCL-001表示、再開始時の新規セッションIDを確認した。通信失敗時に再試行できること、連打の抑止、操作結果が不明な場合の自動再送が0件であること、終了ボタンとウィンドウを閉じる操作の両方でPythonプロセスを回収できることを確認した。Windowsでは既存148件と新規IPC統合9件の計157件が合格し、実FW統合7件を含み、スキップ・未実行は各0件だった。独立レビューでは既存71件とIPC統合9件の計80件のPythonテストが合格した。

VM-3f受入証跡。WindowsでWPFをビルドし、実ウィンドウでテストPNGによる背景・立ち絵の表示と、欠落・破損・未知IDでの仮表示を確認した。VM-F011は表示経路と仮表示まで確認済み。正式なエレナ素材は未確認。通常幅・狭幅での操作、長文の折り返しとスクロール、日本語IMEの変換確定、Enterでの改行、送信ボタンの無効化、入力時のIPC要求0件、リサイズ時の下書き保持と再開始時の初期化を確認した。CASE 001の概要では証拠を表示せず、調査開始後はCL-001のみを表示することを確認した。タイトル・設定への往復、再開始、通信障害からの復旧、終了時のPythonプロセス回収も確認した。Windowsの既存157件が合格し、スキップ・未実行は各0件だった。独立レビューでは実装2ファイルの差分を契約と照合した。

VM-3g受入証跡。Fakeを使ったWindowsの実ウィンドウで、質問送信、確定返信の表示、成功時の待機表示解除、拒否時の下書き保持、証拠の追加0件を確認した。Windowsの全171件合格と独立レビューのPython 94件合格は、WPFの待機表示を解除する1行の修正前の結果。修正版はWPFビルド、実ウィンドウ、`git diff --check`で再確認した。

通信遮断下の実FW v6.0.0で、公開factory呼び出し1件、合成資格情報を使ったSDKクライアント生成1件、`close`の成功を確認した。実API通信と実FWの`ask_result`呼び出しは各0件。実API応答生成は`NOT_RUN`。自由文の意味的な漏洩防止の保証は受入範囲外とし、新規証拠の開示と履歴閲覧UIは後続に残す。

## Phase 4: ゲーム進行エンジン（v0.1.0）

| ID | タスク | 依存 | 完了条件 | 主担当機能要件 | 状態 |
|---|---|---|---|---|---|
| VM-4a | 質問意図解析 | P3 | 自由入力を構造化 | F015 | NOT_STARTED |
| VM-4b | 手がかり・証言管理 | 4a | 重複なしの証拠管理 | F019, F020, F021 | NOT_STARTED |
| VM-4c | 情報開示ルール | 4b | 条件による開示 | F022 | NOT_STARTED |
| VM-4d | AIへの情報供給制限 | 4c | 未許可情報を渡さない | F023 | NOT_STARTED |
| VM-4e | AI応答検証・確定 | 4d | 検証済み応答のみ反映 | — | NOT_STARTED |
| VM-4f | 最終推理UI | 4b | 4項目自由回答 | F006 | NOT_STARTED |
| VM-4g | 推理判定 | 4f | 固定真相と照合 | F007, F025, F026 | NOT_STARTED |
| VM-4h | エンディング | 4g | 3種類の結果 | F008 | NOT_STARTED |
| VM-4i | エラー・競合制御 | 4e,4h | 古い応答排除・復旧 | F055 | NOT_STARTED |
| VM-4j | v0.1.0総合検証 | 4a,4b,4c,4d,4e,4f,4g,4h,4i | リリースゲート合格 | F057 | NOT_STARTED |

## Phase 5: 音声・キャラクター統合（v0.2.0）

| ID | タスク | 依存 | 完了条件 | 主担当機能要件 | 状態 |
|---|---|---|---|---|---|
| VM-5a | DesktopMina音声処理移植 | P4 | 音声基盤接続 | — | NOT_STARTED |
| VM-5b | マイク入力・STT | 5a | 文字起こし | F029, F030 | NOT_STARTED |
| VM-5c | TTS・音声再生 | 5a | 再生・停止 | F031, F032 | NOT_STARTED |
| VM-5d | Push-to-talk | 5b,5c | 手動音声会話 | F033 | NOT_STARTED |
| VM-5e | ハンズフリー | 5d | 自動ターン | F034 | NOT_STARTED |
| VM-5f | 音声割り込み | 5e | ヘッドホン割り込み | F035 | NOT_STARTED |
| VM-5g | ゲーム状態との同期 | 5f | 表示確定と整合 | — | NOT_STARTED |
| VM-5h | 心理状態管理 | P4 | 心理状態更新 | F018 | NOT_STARTED |
| VM-5i | 表情制御 | 5h | 表情連動 | F017 | NOT_STARTED |
| VM-5j | 入力切替・履歴再生 | 5d,5i | 切替・履歴再生 | F036, F038 | NOT_STARTED |
| VM-5k | 音声設定・異常系復旧 | 5g,5j | 異常から復旧 | F037, F053, F054 | NOT_STARTED |
| VM-5l | v0.2.0実機検証 | 5a,5b,5c,5d,5e,5f,5g,5h,5i,5j,5k | 実機・回帰合格 | F027 | NOT_STARTED |

## Phase 6: AIシナリオ自動生成（v1.0.0）

| ID | タスク | 依存 | 完了条件 | 主担当機能要件 | 状態 |
|---|---|---|---|---|---|
| VM-6a | 生成プロンプト設計 | P5 | 生成ルール確定 | — | NOT_STARTED |
| VM-6b | 構造化シナリオ生成 | 6a | 共通形式で生成 | F039, F040, F041, F042 | NOT_STARTED |
| VM-6c | スキーマ検証 | 6b | 不正構造拒否 | — | NOT_STARTED |
| VM-6d | 到達可能性検証 | 6c | 必須証拠取得経路確認 | — | NOT_STARTED |
| VM-6e | 意味的整合性検証 | 6d | 意図しない矛盾検出 | F046 | NOT_STARTED |
| VM-6f | 推理可能性・公平性 | 6e | 真相の根拠確認 | F047 | NOT_STARTED |
| VM-6g | 情報漏洩検証 | 6f | 初期情報・開示確認 | — | NOT_STARTED |
| VM-6h | 再生成・フォールバック | 6g | 有限再試行と切替 | F048, F049 | NOT_STARTED |
| VM-6i | シナリオ固定・保存 | 6h | 真相変更禁止 | F050 | NOT_STARTED |
| VM-6j | ゲーム統合 | 6i | 生成事件プレイ可能 | — | NOT_STARTED |
| VM-6k | ヒント機能 | 6j | 未開示情報を漏らさない支援 | F028 | NOT_STARTED |
| VM-6l | 生成シナリオプレイテスト | 6a,6b,6c,6d,6e,6f,6g,6h,6i,6j,6k | 複数事件で解決確認 | — | NOT_STARTED |

## Phase 7: 品質改善・総合検証（v1.0.0）

| ID | タスク | 依存 | 完了条件 | 主担当機能要件 | 状態 |
|---|---|---|---|---|---|
| VM-7a | シナリオ大量生成試験 | P6 | 30件以上生成試験 | — | NOT_STARTED |
| VM-7b | 矛盾・解決不能検証 | 7a | 不正ケース拒否 | — | NOT_STARTED |
| VM-7c | プロンプトインジェクション | P6 | 攻撃入力への耐性 | — | NOT_STARTED |
| VM-7d | 証拠管理回帰試験 | P6 | 重複・消失なし | — | NOT_STARTED |
| VM-7e | 推理判定検証 | P6 | 正解・誤答・曖昧回答検証 | — | NOT_STARTED |
| VM-7f | 音声・非同期競合試験 | P6 | 状態破壊なし | — | NOT_STARTED |
| VM-7g | API・通信障害試験 | P6 | 障害復旧 | — | NOT_STARTED |
| VM-7h | オフラインデモ | P6 | APIキー不要・外部通信なし | F056 | NOT_STARTED |
| VM-7i | プライバシー・秘密情報 | P6 | 録音・キー・ログ確認 | — | NOT_STARTED |
| VM-7j | UI・プレイ体験改善 | 7a,7b,7c,7d,7e,7f,7g,7h,7i | 重大操作問題解消 | — | NOT_STARTED |
| VM-7k | 総合受入検証 | 7a,7b,7c,7d,7e,7f,7g,7h,7i,7j | 全要件の検証完了 | — | NOT_STARTED |

## Phase 8: 正式リリース（v1.0.0）

| ID | タスク | 依存 | 完了条件 | 主担当機能要件 | 状態 |
|---|---|---|---|---|---|
| VM-8a | リリース候補作成 | P7 | 対象ソース固定 | — | NOT_STARTED |
| VM-8b | 通常版ZIP | 8a | 通常配布物完成 | — | NOT_STARTED |
| VM-8c | オフラインデモZIP | 8a | デモ配布物完成 | — | NOT_STARTED |
| VM-8d | 配布物・ライセンス検証 | 8b,8c | 秘密情報・権利確認 | — | NOT_STARTED |
| VM-8e | README・操作マニュアル | 8a | 利用手順完成 | — | NOT_STARTED |
| VM-8f | 紹介素材 | 8a | スクリーンショット等 | — | NOT_STARTED |
| VM-8g | クリーン環境検証 | 8d,8e | 起動・プレイ確認 | — | NOT_STARTED |
| VM-8h | GitHub Release | 8f,8g | 承認後公開 | — | NOT_STARTED |
| VM-8i | 開発完了記録 | 8h | 全タスク受入・記録完了 | — | NOT_STARTED |

## 集計
承認済みタスク28/83、実装済み機能要件0/57。累計タスク数は準備21、v0.1.0 39、v0.2.0 51、v1.0.0 83。要件IDはVM-Fの省略表記。主担当は追跡用の暫定割当で、受入時は横断的に検証する。

## 非機能要件の主な検証担当
N001: 3d/4j/6i/7d、N002: 2c/2f/7i/8d、N003: 1e/1f/4j、N004: 4i/5k/7g、N005: 4i/5g/7f、N006: 2g/4j/7k、N007: 1d/6j/7k、N008: 8b/8c/8g、N009: 5b/5k/7i、N010: 2f/6h/7g、N011: 4j/5l/7k、N012: 4d/4e/6g/7c/7i。

## 実装指示書テンプレート
```text
Task ID:
Objective:
Baseline:
Authorized Scope:
Out of Scope:
Implementation Requirements:
Acceptance Criteria:
Required Tests:
Required Report:
```
報告: 変更ファイル、差分概要、テスト結果、未解決事項、Git状態。実機確認が必要なら別途実施。
