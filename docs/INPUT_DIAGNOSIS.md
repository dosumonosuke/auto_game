# 入力が届かない問題の診断と対策（v0.3.7、2026-11-30）

HANDOVER_TO_CLAUDE_CODE.md 第6章「操作係の合成入力がゲームに届くか」への回答と、実装した内容の記録です。

## 1. 結論：原因は Windows の権限分離（UIPI）

- `StarRail.exe` は実行ファイルのマニフェストで **`requireAdministrator`**（必ず管理者で動く）になっている。
  （利用者 PC の `C:\Program Files\HoYoPlay\games\Star Rail Games\StarRail.exe` のマニフェストを直接読んで確認）
- Windows には UIPI（User Interface Privilege Isolation）があり、**通常権限のプロセスが `SendInput` / `mouse_event` で送った入力は、
  管理者権限のウィンドウが前面にあるとき黙って捨てられる**。`SendInput` の戻り値にも `GetLastError` にも出ない。
- 操作係は `operator_start.bat` → `py -m local_operator.operator` で **通常権限** で起動していた。
- → 「ブラウザ（通常権限）には届く／ゲームには届かない」「たまに回った（t4・turn-002）」という観測と整合する。
  たまに回った件は、そのとき前面がゲーム以外（＝通常権限）だった／リモートデスクトップ経由の入力が混ざった等が考えられる（未分離）。

### 第6章の候補ごとの判定

| 候補 | 判定 |
|---|---|
| 1. アンチチートが注入フラグ付き入力を無視 | 未確認。ただし 2 で症状は説明できるので、まず 2 を解消してから判断する |
| 2. ゲームが管理者で動き UIPI に落とされる | **確定（マニフェストで確認）。本命** |
| 3. Raw Input / DirectInput で読んでいて SendInput が届かない | 可能性は低い。SendInput（スキャンコード）は Raw Input にも普通に届く。TEST A（リモートデスクトップ＝同じ SendInput 系）で入力が効いている |
| 4. pydirectinput / mouse_event の使い方の誤り | 大きな誤りなし。キーはスキャンコード SendInput、マウス相対移動は mouse_event（内部で SendInput と同等）で正しい |

### 採用しなかった案

- **Interception ドライバ、Arduino 等の USB HID エミュレーション**：入力を「本物の機器から来たように見せる」ための手段で、
  アンチチートの検知を回避する目的の道具。ゲームの利用規約（自動化ツール・不正ツールの禁止）に正面から反し、
  アカウント停止のリスクが大きい。そもそも原因は UIPI なので不要。本リポジトリでは実装しない。
- 補足：合成入力によるゲームの自動操作そのものも、HoYoverse の利用規約上は認められていない行為にあたる可能性がある
  （アカウント停止のリスクは利用者の判断で負うことになる）。

## 2. 実装した対策

| ファイル | 内容 |
|---|---|
| `operator_start.bat` | **自動で「管理者として実行」**に昇格してから操作係を起動（UAC の「はい」を押すだけ）。残っていた `STOP` ファイルは起動時に削除（起動＝動かしたい、という意思表示なので） |
| `local_operator/input_driver.py` | `is_process_elevated()`（操作係が管理者か）、`foreground_window_info()`（前面アプリの exe・管理者か）、`uipi_block_reason()`（届かない組み合わせの判定）、`InputDriver.blocked_reason()` / `describe_target()` を追加。入力 API 自体（pydirectinput のキー、mouse_event のマウス）は実績があるので変更なし |
| `local_operator/operator.py`（v0.3.7） | 起動時に `operator elevated (admin) = True/False` を記録。実入力を送る命令（walk / wall_follow / turn / drag_test / key_test / unstuck / interact）の前に「送り先アプリと双方の権限」を `input` イベントに記録し、**UIPI で捨てられると分かっているときは送らずに `input_blocked_uipi` エラーを記録**（state = `blocked`、命令は処理済み） |
| `local_operator/input_check.py` + `input_check.bat` | 日本語 GUI の入力到達チェック（下記）。結果は `local_operator/out/input_check.json` |
| `local_operator/sim_check.py` | UIPI 判定の表検証、ブロック時に入力を送らないこと・届くときは送ることの2項目を追加（**27/27 合格**） |

## 3. 段階的な検証手順（利用者がやること）

1. `update_operator.bat` をダブルクリック（v0.3.7 を取得）
2. `input_check.bat` をダブルクリック → 「はい」（管理者として実行）
   - **段階1**ボタン：窓の入力欄に `wwwww` が入り、カーソルが動けば OK（ゲーム不要）
   - **段階2**ボタン：10秒以内にゲーム画面をクリックして前面に → W を1秒押して画面が動いたかを自動判定（そのあと S で1秒戻る）
   - 前面が「この窓／StarRail.exe」以外のときは、安全のため何も送らない
3. 段階2が OK なら、`operator_start.bat`（自動で管理者）で操作係を起動し、Muse が drag_test → turn の順に命令する

`out/input_check.json` の `stage2.result` が `reached` なら入力到達、`blocked_uipi` なら権限不足（bat から起動していない）、
`no_change` なら届いたが画面が動かなかった（メニューが開いていた等）を意味する。

## 4. 実機での結果（2026-11-30 午前）

| 項目 | 結果 |
|---|---|
| 管理者での起動 | `operator elevated (admin) = True`、送り先 `StarRail.exe (admin)` |
| W で歩く | 届いた（1.5秒の walk でキャラの向きが 285°→4° に変化） |
| カメラ回転（ボタンなし） | 480px → **+33.3°** |
| カメラ回転（左ボタンあり） | 480px → **+35.1°**（キャラが武器を構える＝攻撃扱いになるので不採用） |
| 校正値 | **px_per_degree = 14、steering_sign = +1**（右へ動かすと方位が増える）、`input.drag_button = false` |
| turn（270°へ） | 113.3° → **271.4° で done**（約5秒） |
| turn（90°へ） | 271.4° → **84.2° で done**（約6秒） |

### 実機で分かったこと（設計の修正点）

- **ミニマップの矢印は「キャラの向き」**。止まったままカメラを回しても変わらず、前進して初めてキャラがカメラの向きを向く。
  これまで drag_test / turn が「回転量0」に見えていた本当の原因はこれ（前回の steering_sign=-1 も誤測定）。
  → drag_test に `walk_sec`、turn に `walker.turn_align_walk_sec`（既定 0.35 秒）を追加。1回回すごとに少し前進してから方位を読む。
- 左ボタンを押したままのドラッグは攻撃扱い（武器を構える）。PC 版はボタンなしのマウス移動でカメラが回るので、`input.drag_button=false` を既定に。
- 操作係の黒い窓がミニマップの上にかぶって方位が読めなかった → 起動時に自分の窓を最小化し、命令の前に `StarRail.exe` の窓を前面に出す（`activate_window_of`）。
- 黒い窓の中をクリックすると「簡易編集（選択）モード」で print が止まり、操作係全体が固まった → 起動時に簡易編集モードを切る。
- `update_operator.bat` は更新のたびに steering_sign を -1 に戻していた → 実測値（+1・14・ボタンなし）を書き込むように変更。

## 5. 残課題

- turn は1回のドラッグ上限（480px ≒ 34°）のため、180°回すのに約5〜6秒かかる。必要なら `walker.max_drag_px` を上げる。
- turn 中は少しずつ前進するので、崖・段差のそばでは位置が少しずれる。
- walk（歩きながらの方位維持）を新しい校正値で長めに試すのは未実施。
- `input_check.bat` の段階1・2 は、このあと利用者の手で一度通しておくとよい（今回は操作係の命令で直接確かめた）。
- 管理者での起動に毎回 UAC の「はい」が要る。タスクスケジューラに「最上位の特権で実行」で登録すれば、以後は確認なしで起動できる（提案中・未実施）。
- 2026-11-29 21:08 の起動は、`local_operator/STOP` が残っていたため即停止していた（kt2 の結果が無い理由）。v0.3.7 の `operator_start.bat` で解消。
