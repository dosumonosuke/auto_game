# automation-launcher（自動化ランチャー）

Windows PC上で、いろんなゲームの定型作業（デイリー消化など）を自動実行するためのツール。
自動化はゲームごとにフォルダで管理し、起動時に一覧から選ぶ方式。

- 現在のバージョン： v0.4（2026-11-27）
- 状態： コードと検証は完了。実機（Windows PC）での座標校正と動作確認は未実施
- 保存先リポジトリ： [dosumonosuke/auto_game](https://github.com/dosumonosuke/auto_game)（2026-11-27にようが作成・指定し、同日に保存）

## ドキュメント

| ファイル | 内容 |
|---|---|
| [docs/USAGE.md](docs/USAGE.md) | 使い方（選び方・校正・実行・安全装置） |
| [docs/DESIGN.md](docs/DESIGN.md) | 設計（構成、ファイルの役割、自動化の追加方法、安全ルール） |
| [docs/WORK_LOG.md](docs/WORK_LOG.md) | 作業記録（v0.1〜v0.4の経緯、判断、検証結果） |
| [docs/RESEARCH.md](docs/RESEARCH.md) | 調査記録（対応ゲームの洗い出しと自動化適性の判定、出典） |
| [docs/SETUP_PC.md](docs/SETUP_PC.md) | PC側セットアップ手順（HoYoPlay、リモートデスクトップ、校正まで） |
| [docs/INSTRUCTIONS.md](docs/INSTRUCTIONS.md) | 指示履歴（ようからの指示と、それに対する実施内容の対応表） |

## 同梱の自動化（10件）

利用可はスターレイルのみ。他は全タスク無効の雛形（実機で画面遷移を確認しながら有効化する前提）。

- `starrail_daily` … 崩壊：スターレイル デイリー［利用可］
- `zenless_daily` … ゼンレスゾーンゼロ メニュー作業［雛形］
- `honkai3rd_daily` … 崩壊3rd デイリー［雛形］
- `genshin_menu` … 原神 メール受取のみ［雛形・適性低］
- `grablue_daily` … グランブルーファンタジー［雛形］
- `arknights_daily` … アークナイツ［雛形］
- `kancolle_expedition` … 艦隊これくしょん 遠征管理［雛形］
- `houchi_shojo_daily` … 放置少女［雛形］
- `umamusume_menu` … ウマ娘 メニュー作業［雛形］
- `generic_template` … 新規自動化のテンプレート

## クイックスタート

1. Python 3 を入れる（「Add Python to PATH」にチェック）
2. このフォルダをPCに置く
3. `gui.bat`（画面で選択）または `run.bat`（番号メニュー）から自動化を選ぶ
4. 対象ソフトを全画面で開き、「校正」で座標を合わせてから実行する

詳細は [docs/USAGE.md](docs/USAGE.md) と [docs/SETUP_PC.md](docs/SETUP_PC.md)。

## 大事な注意

- 座標は全自動化とも仮の値。**校正が完了するまでは実物では使えない**
- ガチャ・燃料（スタミナ回復）・課金に相当するタスクは作らない方針で、エンジン側でもIDに該当キーワードが入ると実行を拒否する
- ゲームの自動操作ツールは各タイトルの利用規約で禁止されている「第三者ツール」に当たる可能性があり、最悪アカウント停止のリスクがある。使う判断はリスクを理解した上で行うこと
