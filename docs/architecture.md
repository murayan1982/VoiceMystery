# 基本アーキテクチャ — VM-1c
基準日: 2026-12-10 / Phase 1 / 設計ベースライン v0.2

VM-0a〜0e: ACCEPTED、Phase 0: CLOSED（配置ユーザー確認済み）。VM-1a〜1h: ACCEPTED（会話上の設計承認）、Phase 1: CLOSED（文書配置確認済み）。Phase 2: CURRENT、VM-2a: ACCEPTED / CLOSED。アプリケーション実装・実API・実機検証は未実施。
Windows 11、C# / WPF (.NET Framework 4.x)、PowerShellビルド、Python 3.12第一候補、JSON、JSON Lines UTF-8、Python unittest。C#テスト方式と実行環境互換性はPhase 2で確定。FW v6.2.0公開APIのみ使用、FW変更なし。LLM OpenAI初期候補、Gemini/Grok切替、STT OpenAI、TTS ElevenLabs。通常/デモZIP。

```text
C# WPF: UI / microphone / playback / presentation
    ↕ JSON Lines
Python bridge: command dispatcher / single state owner
    ├─ Game Engine: immutable scenario / clues / state / deduction
    └─ AI workers: intent / character / deduction / generator / reviewer
          ↕ FW public API
External providers
```
ゲームエンジンはUI・デバイス・外部APIに依存しない。AIワーカーは状態を書き換えない。キャンセルを処理できる制御ループと長時間処理を分離。STT/TTSは別ワーカー可。Fake環境を共通エンジンへ接続。正式状態はPython、C#は公開投影のみ。UI/履歴/音声同期は game_state_design.md 参照。

ルート E:/work/deverop/develop_app/VoiceMystery。既存docs保全。vendor/ai-character-framework_v6.2.0、.venv、.env、生成物、録音、ログはGit除外。FW別途導入。新規素材とMIT流用コードの権利を区別。

## プロジェクトディレクトリ構成

- `app/` — C# / WPFソースコードの正式な配置先
- `game/` — Pythonゲームエンジン
- `bridge/` — Python IPCブリッジ
- `characters/elena/` — エレナのキャラクター設定
- `assets/characters/elena/`、`assets/backgrounds/` — 立ち絵と背景素材
- `scenarios/schema/`、`scenarios/fixed/`、`scenarios/generated/` — スキーマ、固定事件、生成事件
- `tests/unit/`、`tests/integration/`、`tests/fakes/` — 単体・統合テストとFake
- `tests/fixtures/valid/`、`tests/fixtures/invalid/` — 正常・不正データ
- `scripts/`、`vendor/`、`docs/` — スクリプト、外部依存の配置先、設計文書
