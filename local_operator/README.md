# local_operator（ローカル操作係）

崩壊：スターレイルのリモートプレイを「分業」にするための、PC 上で動く実行係です。

- **目と手足（このパッケージ、PC 上）**: 画面を高速に読み取り、連続キー入力・進路修正・スタック検知を行います。
- **頭脳（Muse、遠隔）**: 高レベルのゴール（例: 「リングを南へ回って南東の橋を渡る」）を決め、状態を見て次のゴールを渡します。

これにより、遠隔からのスクリーンショット単位の微調整（写真1枚ごとに少しずつ移動）を、
PC 上の連続操作に置き換えます。戦闘はゲーム内オート戦闘に任せ、本パッケージは扱いません。

設計の詳細は `docs/LOCAL_OPERATOR_DESIGN.md`、PC 側のセットアップ手順は
`docs/PC_SETUP_FOR_LOCAL_OPERATOR.md` を参照してください。

## 頭脳との通信方法（ファイルベース）

| ファイル | 方向 | 内容 |
|---|---|---|
| `local_operator/commands.json` | 頭脳 → 操作係 | ゴール（コマンド）のキュー。`id` 付きで追記し、処理済みは再実行されません |
| `local_operator/out/status.json` | 操作係 → 頭脳 | 現在の状態・実行中コマンド・イベントログ・最新スナップショットへのパス |
| `local_operator/out/snap_*.png` | 操作係 → 頭脳 | 定期スナップショット（直近分のみ保持） |
| `local_operator/STOP` | 誰でも → 操作係 | このファイルが存在すると即座に停止する（緊急停止） |

### commands.json の例

```json
{
  "commands": [
    { "id": "2026-11-28-001", "type": "walk", "heading": 180, "duration_sec": 12 },
    { "id": "2026-11-28-002", "type": "wall_follow", "side": "left", "duration_sec": 8 },
    { "id": "2026-11-28-003", "type": "interact" },
    { "id": "2026-11-28-004", "type": "snapshot" }
  ]
}
```

コマンド種別は `walk` / `wall_follow` / `interact` / `snapshot` / `wait` / `stop` のみです。
**ガチャ・課金・支払いに関する種別は存在せず、未知の種別は無視されます。**

## ファイル構成

| ファイル | 役割 |
|---|---|
| `operator.py` | メインループ。コマンド実行、status.json・スナップショットの出力 |
| `capture.py` | mss による高速画面取得と PNG 保存 |
| `minimap.py` | ミニマップから向き推定と移動検知（要校正） |
| `walker.py` | 方位への連続歩行、壁沿い補助、スタック検知 |
| `interact.py` | F プロンプトのテンプレートマッチング検知 |
| `input_driver.py` | dry-run／実入力の切替点（実入力は pydirectinput） |
| `config.example.json` | 設定サンプル。使うときは `config.json` にコピー |

## 安全について

- **既定は dry-run** です。`config.json` で `"dry_run": false` と明示しない限り、実際のキー・マウス入力は送られません（意図した入力は status.json のイベントログに残ります）。
- 緊急停止は `local_operator/STOP` ファイルを作るか、実行コンソールで Ctrl+C です。
- ガチャ・課金・実マネーの操作は自動化しません（コマンド自体が存在しません）。
- 自動入力には利用規約上のリスクがあります。使う判断はユーザーが行い、既定の dry-run から段階的に有効化してください。
