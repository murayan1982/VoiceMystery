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

## VM-2d 静的導入検証（受入済み）

- 配置済みFWのソースバージョンは `6.0.0`。テキスト、音声入力、音声出力の公開factory、セッションの公開メソッド、型付き結果、音声artifactの受け渡し契約を静的に確認した。テキストの `interrupt` は協調的な割り込み境界で、プロバイダー処理の強制中断は保証されない。
- Python 3.12.0の標準構文解析器で、対象のFWソース100ファイルが合格した。
- FW固有のライセンスを確認した。アプリの構成要素としての利用・同梱が許可され、FW単体や実質的に類似する形での再配布・再販売には制限がある。Voice Mysteryの自作コードに適用するMIT Licenseとは適用範囲を分ける。
- GitHub Releasesで正式v6.0.0 ZIPの公開SHA-256を確認した。ローカルの正式ZIPが確認範囲になかったため、配置済みFWと正式配布物の同一性は `NOT_VERIFIED`。配置済みソースの `LATEST_PUBLISHED_RELEASE` と配布方針には、v5.5.0およびv6.0.0の公開前表記が残っている。
- Voice Mysteryのリリース候補を作成する前に、正式v6.0.0 ZIPのSHA-256と、配置済みFWの対応する配布ファイルの内容を照合する。FWの実行互換性はVM-2hで確認する。

## VM-2e Python開発環境（受入済み）

- Voice Mystery専用のPython 3.12.0仮想環境 `.venv` を構築した。直接依存6件を `requirements.txt` に定義し、推移的依存42件を含む計48件の解決結果を `requirements.lock.txt` に記録した。ロックは今回のWindows x64環境のバージョン記録。
- `pip check` と、`dotenv`、`openai`、`google.genai`、`xai_sdk`、`elevenlabs`、`aiofiles` の単純importは合格。Python標準ライブラリの `unittest` も合格した。
- C# / WPFの最小コンパイルおよび実行は合格した。WPF型を参照するため `System.Xaml` の参照が必要だった。一時的な検証ファイルは削除した。
- 推移的依存の `pydantic==2.14.4` と `websockets==16.1.1` は、FWの `full` 定義の `pydantic==2.12.5` と `websockets==16.0` と異なる。FWとの実行互換性はVM-2hで確認する。
- 配置済みFWと正式FW ZIPの同一性は `NOT_VERIFIED`。実API、録音、再生は `NOT_RUN`。
