# 設計書

## 目的

複数のゲームの定型作業を、1つのランチャーから選んで自動実行できるようにする。
ゲームが増えても、エンジン本体には手を入れず、フォルダ追加だけで対応できる構成にする。

## 全体構成

```
automation-launcher/
├─ launcher.py        対話メニュー（番号で自動化と操作を選ぶ）
├─ gui.py             GUIセレクター（Windows標準 tkinter のみ使用）
├─ engine.py          実行エンジン（--dir で自動化フォルダを切り替える）
├─ calibrate.py       座標校正ツール（--dir 対応）
├─ starrail_auto.py   後方互換ラッパー（v0.1時代の入口。engine.py をスターレイル用で呼ぶ）
├─ run.bat / run_dry.bat / calibrate.bat / gui.bat
├─ requirements.txt   pyautogui / pillow / opencv-python / numpy
└─ automations/
   └─ <自動化ID>/
      ├─ automation.json  一覧表示用メタ情報（名前・対象・説明・状態・注意書き）
      ├─ config.json      起動パス、クリック間隔、カウントダウン等
      ├─ points.json      ボタン座標（画面に対する割合 0.0〜1.0、校正フラグ付き）
      ├─ steps.json       タスク定義（enabled で有効／無効を切り替え）
      ├─ templates/       画像認識用の切り抜き画像（任意）
      └─ logs/            実行ログとスクリーンショット（自動化ごとに分離）
```

## エンジンの動作

- 手順は steps.json のタスクを上から順に実行する
- 使えるアクション： `wait` / `click` / `double_click` / `key` / `hotkey` / `launch` /
  `find_image` / `find_image_optional` / `screenshot` / `log`
- 座標は絶対ピクセルではなく画面サイズに対する割合で保持し、実行時に画面サイズへ換算する
  → 解像度が変わっても割合が保たれる。ただしUI配置が変わる場合は再校正が必要
- `find_image` は OpenCV のテンプレートマッチング。templates/ に切り抜き画像を置くと使える
- `launch` は config.json の game_launch.path を開く。http(s) で始まる場合はブラウザでURLを開く
  （ブラウザゲーム対応、v0.4で追加）。それ以外は実行ファイルとして起動する

## 安全設計

1. **既定はドライラン**： `--run` を明示しない限り、実際のクリックは行わない
2. **緊急停止**： pyautogui のフェイルセーフ（マウスを画面左上隅へ）＋ Ctrl+C
3. **消費ガード**： タスクIDに `gacha` / `warp` / `fuel` / `purchase` / `payment` / `charge`
   のいずれかが含まれると、検証エラーとして実行を拒否する（v0.1で動作確認済み）
4. **証跡**： 実行ごとに logs/ へログを残し、エラー停止時は画面のスクリーンショットも保存する
5. **雛形は全タスク無効**： スターレイル以外は enabled=false で同梱し、誤って実物が動かないようにしている

## 運用ルール（消費に関する取り決め）

2026-11-27 にスターレイルのリモートプレイ計画と合わせて決めたルールを、そのまま全自動化に適用する。

- ガチャ（跳躍・祈願・補給・スカウト等）は自動化しない。引く場合は事前にようの確認を取る
- 燃料・スタミナ回復アイテムは使わない（使う場合は確認）
- 課金は一切しない
- キャラや装備の分解・売却はしない
- ストーリーの重要選択肢では止まって報告する

## 自動化の追加方法

1. `automations/generic_template` を別名でコピーする
2. automation.json の id（フォルダ名と一致）・title・target・description を書き換える
3. points.json にクリック位置の名前と説明を登録する（座標は仮でよい）
4. steps.json にタスクと手順を書く
5. 対象ソフトを開いた状態で校正する： `python calibrate.py --dir automations/<ID>`
6. 検証とドライラン： `python launcher.py --automation <ID> --validate` / `--dry-run`
7. ランチャーの一覧には自動で表示される

追加前のチェック： 対象タイトルの利用規約で自動操作・第三者ツールが禁止されていないか確認すること。

## 既知の限界

- 座標クリック方式のため、UIアップデートで配置が変わると再校正・手順修正が必要
- 戦闘の終了判定はしていない（待ち時間ベース）。終了を画像認識で判定する方式は今後の課題
- ログイン時の認証（パズル・ワンタイムコード）には対応しない
- Muse の検証環境では構文・検証・ドライランのみ確認可能。実機のゲーム画面での動作確認は未実施
