# 既存資産調査 — VM-1a/1b
基準日: 2026-12-10 / Phase 1 / 設計ベースライン v0.2

VM-0a〜0e: ACCEPTED、Phase 0: CLOSED（配置ユーザー確認済み）。VM-1a〜1h: ACCEPTED（会話上の設計承認）、Phase 1: CLOSED（文書配置確認済み）。Phase 2: CURRENT、VM-2a: ACCEPTED / CLOSED。アプリケーション実装・実API・実機検証は未実施。
## 確認対象
- [FW v6.0.0 root API](https://github.com/murayan1982/ai-character-framework/blob/v6.0.0/framework/__init__.py)、[facade.py](https://github.com/murayan1982/ai-character-framework/blob/v6.0.0/framework/facade.py)、[公開契約](https://github.com/murayan1982/ai-character-framework/blob/v6.0.0/docs/public_facade.md)。create_text_chat_session(preset, character_name, provider, model, *, project_root) はアプリ側のpreset/characterリソースを参照。provider設定はproject_rootから解決しない。ask_resultは型付き成功/失敗でありJSONスキーマ保証ではない。reset/interrupt/closeあり。interruptはhard cancel保証なし。voice input/output、realtime、motionの公開factoryあり。実行ガード・artifact handoffを尊重。
- [DesktopMina v5.0.0](https://github.com/murayan1982/DesktopMina/tree/v5.0.0) の framework_chat.py はFW版チェック、.env優先順位、短寿命STT/TTS、継続chat、Base64 stdin/stdout。FrameworkChat.csはPython起動・45秒タイムアウト・worker終了。build.ps1は.NET Framework 4.x WPF csc。

| ファイル | 方針 |
|---|---|
| WaveRecording.cs | 録音・WAV、優先流用 |
| SpeechDetector.cs | 発話/無音検出、優先流用 |
| HandsFreeCapture.cs | ハンズフリー、優先流用 |
| VoiceTranscription.cs | STT・一時ファイル、部分改修 |
| ReplyPlayback.cs | 再生・停止・要求ID、部分改修 |
| FrameworkChat.cs / framework_chat.py | 通信をJSON Linesに再設計 |
| ChatWindow.cs | 音声制御を抽出、UIは新規 |
| ChatHistory.cs / DesktopMina.cs | 履歴・表情の参考、マスコットUIは不要 |

ChatWindow.cs CanListenHandsFree/PollHandsFree: 再生中のみヘッドホン割り込みを選択可能。発話でplayback.Stop、発話終了後STT。LLM生成中の音声検出は既存実装では対象外。FW realtimeのみで実現しているわけではない。

## ライセンス
[DesktopMina MIT](https://github.com/murayan1982/DesktopMina/blob/v5.0.0/LICENSE) は自作コード対象。著作権・許諾文を維持。キャラ画像・設定は対象外、新規素材を作成。[FW LICENSE.txt](https://github.com/murayan1982/ai-character-framework/blob/v6.0.0/LICENSE.txt) は大きなアプリの構成要素としての利用・同梱を許可するがFW単体・実質類似品の再配布を制限。初期は別途導入方式。

## 未検証
主要ソースの静的調査のみ。全テスト精査、タグのコミットSHA固定、実機ビルド、全再利用候補の動作確認、実APIセッション分離・応答速度は未確認。Phase 2/5で確認。
