# 自動化ランチャー v0.4（旧：スターレイル自動デイリー）

Windows PC上で、いろんなゲーム／ソフトの定型作業を自動実行するツール。
**自動化は1つずつフォルダで管理し、起動時に一覧から選ぶ方式**（v0.2で変更）。

## 同梱の自動化

| フォルダ | 状態 | 内容 |
|---|---|---|
| `automations/starrail_daily` | 利用可 | 崩壊：スターレイルのデイリー（メール受取・委託再派遣・デイリー報酬・指定周回） |
| `automations/zenless_daily` | 雛形 | ゼンレスゾーンゼロのメニュー作業の雛形。全タスク無効。戦闘の自動化は入れていない |
| `automations/honkai3rd_daily` | 雛形 | 崩壊3rdのデイリー雛形（デイリー素材の一括完了、基地の遠征・バイト受取と再派遣、任務報酬）。全タスク無効 |
| `automations/genshin_menu` | 雛形・適性低 | 原神はメール受取のみ。戦闘はリアルタイムでオート戦闘がなく、日課も移動前提のため自動化は最小限 |
| `automations/grablue_daily` | 雛形 | グランブルーファンタジー（ブラウザ）。公式フルオート前提の周回とミッション受取 |
| `automations/arknights_daily` | 雛形 | アークナイツ（公式PC版）。自動指揮の連続周回と基地・任務受取 |
| `automations/kancolle_expedition` | 雛形 | 艦隊これくしょん（ブラウザ）。遠征の受取と再出発。クリック間隔は長め設定 |
| `automations/houchi_shojo_daily` | 雛形 | 放置少女（ブラウザ版）。放置報酬とデイリー任務報酬の回収 |
| `automations/umamusume_menu` | 雛形 | ウマ娘（PC版）。ミッション・プレゼント受取のみ。育成の判断は自動化しない |
| `automations/generic_template` | 雛形 | 新しい自動化を追加する時のコピー元。追加手順はフォルダ内の README 参照 |

ブラウザゲーム対応：config.json の game_launch.path にURL（https://…）を書くと、起動ステップでブラウザがそのページを開く（v0.4で追加）。

## 選び方（3通り）

1. **GUI版**：`gui.bat` をダブルクリック → 一覧から選んで「ドライラン／実実行／校正／検証」ボタン
2. **メニュー版**：`run.bat` をダブルクリック → 番号で自動化と操作を選ぶ
3. **コマンド版**：
   - `python launcher.py --list`
   - `python launcher.py --automation starrail_daily --dry-run`
   - `python launcher.py --automation starrail_daily --run`
   - `python launcher.py --validate-all`

## 新しい自動化の追加

`automations/generic_template` をコピーして中身（automation.json / config.json / points.json / steps.json）を書き換えるだけ。
追加したフォルダは自動でランチャーの一覧に出る。詳しい手順は `automations/generic_template/README.md`。

## 各自動化のファイル

- `automation.json` … 一覧表示用の情報（名前・対象・説明・注意書き）
- `steps.json` … タスクと手順の定義（有効／無効の切替はここ）
- `points.json` … ボタンの座標（画面に対する割合）。calibrate.py が更新する
- `config.json` … 対象ソフトの実行ファイルのパスなど
- `templates/` … 画像認識用の切り抜き画像置き場（任意）
- `logs/` … 実行ログとスクリーンショット（自動化ごとに別フォルダ）

## 安全装置（全自動化共通）

- 既定はドライラン（実際には操作しない）。`--run` の時だけ実操作
- 実行中はマウスを画面左上隅に持っていくと緊急停止。Ctrl+Cでも停止
- **ガチャ・燃料・課金に相当するタスクID（gacha / warp / fuel / purchase 等）は検証エラーで実行できない**
- 停止時はその自動化の logs フォルダにログと画面スクショが残る

## 使い方の流れ（自動化ごと）

1. Python 3 を入れる（インストール時に「Add Python to PATH」にチェック）
2. このフォルダをPCに置く（例：`C:\Claude\starrail_auto_daily`）
3. 対象ソフトを全画面（1920x1080推奨）で開き、ランチャーから「校正」を選んで座標を合わせる
   → 仮座標のまま実実行しないこと
4. ドライランで手順を確認 → 最初はPCの前で見ながら実実行

## 正直な注意

- 座標は全自動化とも仮の値から始まる。**校正が完了するまでは実物では使えない**
- ログイン時の認証（パズル・コード入力）には対応しない
- ソフトのアップデートでUIが変わると座標・手順の直しが必要
- 検証環境では構文・検証・ドライランのみ確認済み。実機での動作確認は未実施
- **規約リスク**：ゲームの自動操作ツールは各タイトルの利用規約で禁止されている「第三者ツール」に当たる可能性があり、最悪アカウント停止のリスクがある。自動化を追加する時も、対象ソフトの規約を先に確認すること
