# シナリオデータ設計 — VM-1d
基準日: 2026-12-10 / Phase 1 / 設計ベースライン v0.2

VM-0a〜0e: ACCEPTED、Phase 0: CLOSED（配置ユーザー確認済み）。VM-1a〜1h: ACCEPTED（会話上の設計承認）、Phase 1: CLOSED（文書配置確認済み）。Phase 2: CURRENT、VM-2a: ACCEPTED / CLOSED。アプリケーション実装・実API・実機検証は未実施。
固定・生成事件共通JSON。schema_version 1.0。metadata（ID/title/source/genre/difficulty/estimated_minutes）、world（setting/location/background_asset_id/incident_type/missing_item）、characters（id/name/role/interactive/personality/asset ID）、public_overview、truth（actor_id/method_id/motive_id/location_id/summary）、facts（客観事実）、testimonies（speaker_id/canonical_text/truthfulness/contradicts_fact_ids）、clues（id/title/canonical evidence/事実・証言参照）、disclosure_rules、deduction_rules、endings。意図IDと中立的回答語彙の定義も必要。具体的な配置・型・上限はVM-3aで確定。素材は登録済みIDのみ、任意パス不可。NPC1人、人物最大3人、舞台1か所、3〜5証拠、紛失盗難、標準難易度。

## CASE 001（開発者用ネタバレ）
公開概要: 書斎から青い宝石が消失。扉施錠・窓侵入痕なし。エレナに聞き込み。主人と執事は非対話人物。

| ID | 確定資料案 | 開示条件 |
|---|---|---|
| CL-001 | 正常な施錠、本鍵が封印保管箱にある | initial |
| CL-002 | 事件時間帯にエレナが使用した清掃予備鍵の記録 | ask_key / ask_study_access |
| CL-003 | エレナが宝石を持って書斎を出て図書室へ向かった執事の署名付き目撃記録 | CL-002 + ask_alibi |
| CL-004 | 主人の無権限売却契約書と阻止したいというエレナの証言 | ask_owner / ask_sale |
| CL-005 | 古い中空の本から一致する宝石が発見された調査記録 | CL-003 + ask_library / ask_hidden_location |

真相: elena / spare_key / prevent_illegal_sale / library_old_book。保管場所は紛失時点。資料は事前調査の記録として扱い、画面外の調査を新規実行する必要なし。根拠: 人物002+003、方法001+002、動機004、場所003+005。根拠の十分性・別解・時系列はVM-3bで人間レビュー。虚偽証言例「昨日は書斎に入っていません」は客観的事実を上書きしない。CL-004独立経路、CL-002→003→005。必須証拠は心理状態による永久ロック禁止。

開示条件は initial / clue_discovered / intent_matches / all / any のみ。任意式・コード実行禁止。候補例:
```json
{"id":"rule_unlock_cl005","target_clue_id":"CL-005","conditions":{"all":[{"type":"clue_discovered","clue_id":"CL-003"},{"type":"intent_matches","intent_ids":["ask_library","ask_hidden_location"]}]}}
```
同一ターンの条件は確定済み状態を基準とする案（連鎖の詳細は実装契約で確定）。各推理項目25点、100完全、50/75部分、0/25未解決。証拠数は別評価。正解を当てれば全証拠未取得でも完全解決。回答IDと根拠を定義。

検証: 構造・型・参照・素材・配点、到達可能性（循環でも代替経路があれば許容）、意味的整合性・公平性・漏洩（AI補助、人間検証）。開始時深い不変化、digest候補。生成初回1+再生成最大3、失敗は通知付き固定事件。保存は真相を含むため通常ログから分離。ローカルファイル直接閲覧の防止は対象外。

予備検討: 手紙（主人・正規鍵・秘密隠蔽・鍵付き箱）、懐中時計（執事・清掃時入室・修理・道具箱）。エレナが必ず持出人ではない。設計例のみ、実API生成・検証器試験未実施。
