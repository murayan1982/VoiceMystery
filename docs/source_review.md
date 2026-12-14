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

## VM-2h 修正契約でのFW接続スモーク（レビュー待ち）

- 配置済み実FWを隔離した子プロセスで読み込み、ルート公開APIとバージョン `6.0.0` を確認した。実際にロードされたFWトップレベルは `framework`、`config`、`llm`。遅延対象の `registry`、`presets`、`characters` はFWルートへの解決先を確認した。テストダブルで別パスの先行解決とロード済みモジュールの衝突を拒否することも確認した。
- 旧FWC-19の実テキストセッション生成・終了は、factoryが実SDKクライアントを作るためSDK生成禁止と両立しなかった。修正後FWC-19は実FWの公開シグネチャと `TextChatSession` の公開メソッドを確認し、実LLM経路をfactory呼び出し前に拒否する。修正後条件は合格し、実テキストfactory呼び出しと実SDKクライアント生成は0件だった。
- 実テキストセッション生成・終了・応答生成は `NOT_RUN / DEFERRED_TO_VM-3g`。VM-3gではSDKクライアント生成と実API通信を別々に許可する検証契約を定める。Realtimeモックはテキストfactoryの代替証拠に含めていない。
- 実FWの公開STTモックは、不透明な合成音声参照に `mock_completed` 相当の結果を返した。実FWの公開TTSは `unavailable`、`audio_ready=False` でURLとartifact参照を返さなかった。両セッションの `close` をそれぞれ2回実行し、終了状態の維持を確認した。
- 子プロセスのネットワーク、SDK import、ファイル書き込み・音声アクセスのガードで違反0件。合成 `.env` を使って上位の空文字を保持し、FWのdotenv自動探索・再補完と実 `.env` 読み取りが発生しないことを確認した。実API・マイク・録音・実音声生成・再生は `NOT_RUN`。正式v6.0.0 ZIPとの同一性は `NOT_VERIFIED`。

## Phase 2 総合受入（VM-2a〜VM-2h）

- VM-2a〜VM-2hの受入が完了し、Phase 2を `CLOSED` とした。専用Python 3.12.0仮想環境に直接依存6件とロック48件を記録し、C# / WPFの最小コンパイル・実行で開発環境を確認した。
- CFG 25/25件、Fake 27/27件、修正後FWC 25/25件（単体18件・実FW統合7件）、全体77/77件が合格し、スキップは0件だった。
- 隔離した子プロセスで配置済みFW 6.0.0のimportと参照元を確認した。実FWの公開STTモックは合成の音声参照に対して完了し、公開TTSは `unavailable` を返した。両セッションの終了処理も確認した。
- 修正後FWC-19は公開テキストfactoryのシグネチャ、公開セッションメソッド、SDK生成経路、factoryの呼び出し前拒否を確認した。実テキストfactory呼び出し、実SDKクライアント生成、実API通信は各0件。実テキストセッション生成・終了・応答生成は `NOT_RUN / DEFERRED_TO_VM-3g`。VM-3gではSDKクライアント生成と実API通信の許可を分ける。
- 通信禁止ガードの適用範囲は検証用Python子プロセス。OS全体の通信遮断は検証対象外だった。正式FW ZIPとの同一性は `NOT_VERIFIED`。
- 将来の改善候補として、SDKクライアントを生成せずにテキストセッションを組み立てられる、FWの公開Fake注入経路を記録する。

## VM-5l ElevenLabs接続用FW差分

FWはv6.0.0タグの `61e15f62d1ecc5faee016abae82200f8de56c5dd` を親とする `d5f715fcd7731cf9a52b6f1b1358dd26c4f64bfd` を使用する。タグと指定コミットの差分4ファイルを既存の `vendor/ai-character-framework-6.0.0` に取り込んだ。対象は `framework/audio/_provider_adapter.py`、`framework/audio/voice_output.py`、`docs/public_facade.md`、`tests/test_voice_output_session_artifacts.py`。既設 `.env` とローカルの `config/defaults.py` を保持した。取込前に、タグの追跡643ファイルのうちローカルの `config/defaults.py` を除く642ファイルが、改行の差を除いて一致することを確認した。

再現時はFWリポジトリで `git diff --binary --output=<FWパッチ> 61e15f62d1ecc5faee016abae82200f8de56c5dd d5f715fcd7731cf9a52b6f1b1358dd26c4f64bfd` を実行する。VoiceMysteryのルートで `git apply --check --directory=vendor/ai-character-framework-6.0.0 <FWパッチ>` が通った後、同じ `--directory` で適用する。TTS起動前には公開成果物APIの実行ファイル2件をハッシュ照合する。独立したFW ZIPとの同一性判定は従来の `NOT_VERIFIED` を維持する。
