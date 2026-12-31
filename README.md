# Voice Mystery

Voice Mysteryは、Windows向けのAI音声対話型推理アドベンチャーです。プレイヤーは探偵となり、登場人物に自由に質問し、証言と証拠を集めて事件の真相を推理します。

現在は開発初期の環境構築段階です。アプリケーション本体は未実装です。

## 予定している機能

- テキストによる自由な聞き込みと、証拠・会話履歴の確認
- 人物・方法・動機・保管場所を答える最終推理と、正答数に応じた結果表示
- マイク入力、音声応答、キャラクターの表情変化、ヘッドホン再生中の音声割り込み
- AIによる新しい事件の生成と、外部通信なしで試せるデモモード

固定シナリオで進行や推理の成立を先に検証し、AI生成シナリオにも共通のデータ形式を使う方針です。生成した事件は、構造や参照関係、必須の手がかりへ到達できるかを開始前に検証します。採用した事件の真相とルールは開始後に固定し、生成に失敗した場合は固定シナリオに切り替える予定です。

## 技術構成

C# / WPFが画面と音声操作を担当し、Pythonがゲーム状態、シナリオ検証、AI連携を担当する構成です。両者はUTF-8のJSON Linesで通信します。

AI連携にはAI Character Framework v6.2.0の公開APIを利用します。正式配布物を `vendor/ai-character-framework_v6.2.0/` に展開してください。FW本体はGit管理対象外です。Text Chat APIは4.2です。OpenAIのモデル未指定・空白時は `gpt-6-luna`、明示指定時は指定値を使います。TTSはFW既定の `eleven_turbo_v2_5` を使います。

## 開発ロードマップ

| 段階 | 予定 |
|---|---|
| 開発環境構築 | ローカル開発基盤、依存関係、Fake環境での接続確認 |
| v0.1.0 | 固定事件をテキストで開始から解決までプレイできるようにする |
| v0.2.0 | 音声対話、表情、再生中の割り込みを追加する |
| v1.0.0 | AIによる事件生成、オフラインデモ、総合検証を経て公開する |

## 設計文書

- [要件定義](docs/requirements.md)・[ゲーム設計](docs/game_design.md)・[UI設計](docs/ui_design.md)
- [アーキテクチャ](docs/architecture.md)・[既存資産調査](docs/source_review.md)・[AI・通信接続契約](docs/ai_integration_contract.md)
- [シナリオ設計](docs/scenario_design.md)・[ゲーム状態設計](docs/game_state_design.md)・[テスト計画](docs/test_plan.md)
- [開発ロードマップ](docs/roadmap.md)・[タスクリスト](docs/tasklist.md)

## ライセンス

- Voice Mysteryの自作コードには [MIT License](LICENSE) が適用されます。
- AI Character Framework本体は、FW固有のライセンスに従います。
- キャラクター画像、背景画像、音声、シナリオ、キャラクター設定などは、各素材に個別に定める利用条件に従います。第三者素材の利用許諾は各権利者が定める条件に従います。
- 将来DesktopMinaのコードを流用する場合は、既存の著作権表示とMITライセンスの条件を維持します。

## 関連プロジェクト

- [AI Character Framework](https://github.com/murayan1982/ai-character-framework)
- [DesktopMina](https://github.com/murayan1982/DesktopMina)
- [Daily Rhythm Companion](https://github.com/murayan1982/daily-rhythm-companion-public)
