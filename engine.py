# -*- coding: utf-8 -*-
"""
自動化エンジン v0.2（自動化フォルダ切替対応）
- Windows PC上で『崩壊：スターレイル』の定型作業（メール回収・委託・デイリー報酬・指定周回）を
  手順ファイル(steps.json)に沿って自動実行するツール。
- 座標は points.json の「画面に対する割合(0.0〜1.0)」で管理し、calibrate.py で実機に合わせて校正する。
- 安全装置:
  * 既定はドライラン（実際にはクリックしない）。config.json の dry_run_default を false にするか
    --run を付けた時だけ実クリックする。
  * 実行中はマウスを画面左上に持っていくと pyautogui のフェイルセーフで緊急停止する。
  * Ctrl+C でも停止する。
  * ガチャ(跳躍)・燃料使用・課金に相当するタスクIDは検証時にエラーにして実行できない。
使い方:
  python starrail_auto.py --validate   検証だけ（GUIライブラリ不要）
  python starrail_auto.py --dry-run    手順をログ表示だけする
  python starrail_auto.py --run        実実行する
"""
import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BASE = ROOT / "automations" / "starrail_daily"
FORBIDDEN_TASK_KEYWORDS = ["gacha", "warp", "fuel", "purchase", "payment", "charge"]


def load_json(name):
    p = BASE / name
    if not p.exists():
        raise FileNotFoundError(f"{name} が見つかりません: {p}")
    with p.open("r", encoding="utf-8") as f:
        return json.load(f)


def log(msg, logfile=None):
    line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    if logfile:
        with logfile.open("a", encoding="utf-8") as f:
            f.write(line + "\n")


def validate(config, points, steps):
    """設定ファイルの整合性チェック。戻り値: (errors, warnings)"""
    errors, warnings = [], []
    if not isinstance(points, dict) or not points:
        errors.append("points.json が空です")
    for name, pt in points.items():
        if name.startswith("_") or not isinstance(pt, dict):
            continue
        if not (0.0 <= pt.get("x", -1) <= 1.0 and 0.0 <= pt.get("y", -1) <= 1.0):
            errors.append(f"points.json: '{name}' の座標が 0.0〜1.0 の範囲外です")
        if not pt.get("calibrated", False):
            warnings.append(f"points.json: '{name}' は未校正（仮座標）です。calibrate.py で合わせてください")
    seen_tasks = set()
    for task in steps.get("tasks", []):
        tid = task.get("id", "")
        if not tid:
            errors.append("steps.json: id のないタスクがあります")
            continue
        if tid in seen_tasks:
            errors.append(f"steps.json: タスクID '{tid}' が重複しています")
        seen_tasks.add(tid)
        low = tid.lower()
        for kw in FORBIDDEN_TASK_KEYWORDS:
            if kw in low:
                errors.append(f"禁止ルール: タスク '{tid}' は消費ガード（{kw}）に触れるため実行できません")
        for step in task.get("steps", []):
            act = step.get("action", "")
            if act in ("click", "double_click"):
                pt = step.get("point", "")
                if pt not in points:
                    errors.append(f"タスク '{tid}': 未定義のポイント '{pt}' を参照しています")
            elif act in ("wait", "key", "hotkey", "launch", "log", "screenshot",
                         "find_image", "find_image_optional"):
                pass
            else:
                errors.append(f"タスク '{tid}': 未知の action '{act}' があります")
    gl = config.get("game_launch", {})
    if gl.get("enabled") and not gl.get("path"):
        warnings.append("config.json: game_launch が有効ですが path が空です（起動はスキップされます）")
    return errors, warnings


class Runner:
    def __init__(self, config, points, dry_run, logfile):
        self.config = config
        self.points = points
        self.dry_run = dry_run
        self.logfile = logfile
        self.pag = None
        self.cv2 = None
        self.np = None
        self.screen_w = None
        self.screen_h = None

    def setup_gui(self):
        import pyautogui  # 遅延import（検証・ドライランでは不要）
        self.pag = pyautogui
        self.pag.FAILSAFE = True  # マウスを左上にやると例外で停止
        self.pag.PAUSE = float(self.config.get("click_pause_seconds", 0.6))
        size = self.pag.size()
        self.screen_w, self.screen_h = size.width, size.height
        try:
            import cv2
            import numpy as np
            self.cv2, self.np = cv2, np
        except Exception:
            log("opencv が無いため find_image 系のステップはスキップされます", self.logfile)

    def to_abs(self, point_name):
        pt = self.points[point_name]
        return int(pt["x"] * self.screen_w), int(pt["y"] * self.screen_h)

    def do_click(self, point_name, double=False):
        if self.dry_run:
            pt = self.points[point_name]
            log(f"  [dry] click '{point_name}' ({pt['x']:.3f}, {pt['y']:.3f})", self.logfile)
            return
        x, y = self.to_abs(point_name)
        if double:
            self.pag.doubleClick(x, y)
        else:
            self.pag.click(x, y)
        log(f"  click '{point_name}' -> ({x}, {y})", self.logfile)

    def find_image(self, template, timeout, confidence=0.85):
        """テンプレート画像を画面から探し、中心座標(絶対)を返す。見つからなければ None。"""
        if self.cv2 is None or self.dry_run:
            return None
        path = BASE / "templates" / template
        if not path.exists():
            log(f"  テンプレートがありません: {path}", self.logfile)
            return None
        tpl = self.cv2.imread(str(path), self.cv2.IMREAD_COLOR)
        if tpl is None:
            return None
        th, tw = tpl.shape[:2]
        deadline = time.time() + timeout
        while time.time() < deadline:
            shot = self.pag.screenshot()
            img = self.cv2.cvtColor(self.np.array(shot), self.cv2.COLOR_RGB2BGR)
            res = self.cv2.matchTemplate(img, tpl, self.cv2.TM_CCOEFF_NORMED)
            _, maxv, _, maxloc = self.cv2.minMaxLoc(res)
            if maxv >= confidence:
                return maxloc[0] + tw // 2, maxloc[1] + th // 2
            time.sleep(1.0)
        return None

    def run_step(self, step):
        act = step.get("action")
        if act == "wait":
            sec = float(step.get("seconds", 1))
            log(f"  wait {sec}s", self.logfile)
            if not self.dry_run:
                time.sleep(sec)
        elif act == "click":
            self.do_click(step["point"])
        elif act == "double_click":
            self.do_click(step["point"], double=True)
        elif act == "key":
            k = step.get("key", "")
            log(f"  key '{k}'", self.logfile)
            if not self.dry_run:
                self.pag.press(k)
        elif act == "hotkey":
            keys = step.get("keys", [])
            log(f"  hotkey {keys}", self.logfile)
            if not self.dry_run:
                self.pag.hotkey(*keys)
        elif act == "launch":
            import subprocess
            path = self.config.get("game_launch", {}).get("path", "")
            if not path:
                log("  launch: パス未設定のためスキップ", self.logfile)
                return
            log(f"  launch: {path}", self.logfile)
            if not self.dry_run:
                if path.startswith("http://") or path.startswith("https://"):
                    import webbrowser
                    webbrowser.open(path)
                else:
                    subprocess.Popen([path], shell=False)
        elif act == "screenshot":
            name = f"shot_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
            log(f"  screenshot -> logs/{name}", self.logfile)
            if not self.dry_run and self.pag:
                self.pag.screenshot(str(BASE / "logs" / name))
        elif act in ("find_image", "find_image_optional"):
            tpl = step.get("template", "")
            timeout = float(step.get("timeout", 30))
            log(f"  find_image '{tpl}' (timeout {timeout}s)", self.logfile)
            pos = self.find_image(tpl, timeout, float(step.get("confidence", 0.85)))
            if pos is None:
                if act == "find_image":
                    raise RuntimeError(f"画像が見つかりませんでした: {tpl}")
                log("  （任意ステップのためスキップ）", self.logfile)
            elif not self.dry_run:
                self.pag.click(pos[0], pos[1])
                log(f"  found -> click ({pos[0]}, {pos[1]})", self.logfile)
        elif act == "log":
            log(f"  MEMO: {step.get('text', '')}", self.logfile)
        else:
            raise RuntimeError(f"未知の action: {act}")

    def run(self, steps):
        tasks = [t for t in steps.get("tasks", []) if t.get("enabled", False)]
        if not tasks:
            log("有効なタスクがありません（steps.json の enabled を確認）", self.logfile)
            return
        cd = int(self.config.get("start_countdown_seconds", 5))
        log(f"開始まで {cd} 秒。止めるなら Ctrl+C、またはマウスを画面左上へ。", self.logfile)
        if not self.dry_run:
            for i in range(cd, 0, -1):
                print(f"  {i}...", flush=True)
                time.sleep(1)
        for task in tasks:
            log(f"=== タスク開始: {task['id']} {task.get('title','')} ===", self.logfile)
            for step in task.get("steps", []):
                self.run_step(step)
            log(f"=== タスク完了: {task['id']} ===", self.logfile)
        log("全タスク完了", self.logfile)


def main():
    global BASE
    ap = argparse.ArgumentParser(description="スターレイル自動デイリー v0.1")
    ap.add_argument("--dir", default=str(BASE), help="自動化フォルダ（config/points/steps がある場所）")
    ap.add_argument("--validate", action="store_true", help="設定の検証だけ行う")
    ap.add_argument("--dry-run", action="store_true", help="実際には操作せず手順だけ表示する")
    ap.add_argument("--run", action="store_true", help="実際に操作する")
    args = ap.parse_args()

    d = Path(args.dir)
    BASE = d if d.is_absolute() else (ROOT / d)
    print(f"対象の自動化フォルダ: {BASE}")
    config = load_json("config.json")
    points = load_json("points.json")
    steps = load_json("steps.json")

    errors, warnings = validate(config, points, steps)
    for w in warnings:
        print(f"[警告] {w}")
    if errors:
        for e in errors:
            print(f"[エラー] {e}")
        print("検証に失敗しました。修正してから実行してください。")
        return 1
    print("検証OK")
    if args.validate:
        return 0

    dry = not args.run  # --run を付けない限りドライラン
    if args.dry_run:
        dry = True

    logs_dir = BASE / "logs"
    logs_dir.mkdir(exist_ok=True)
    logfile = logs_dir / f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"

    runner = Runner(config, points, dry, logfile)
    if not dry:
        runner.setup_gui()
    else:
        log("ドライランで実行します（実際のクリックはしません）", logfile)
    try:
        runner.run(steps)
    except KeyboardInterrupt:
        log("Ctrl+C で停止しました", logfile)
        return 130
    except Exception as e:  # フェイルセーフ含む
        log(f"停止しました: {type(e).__name__}: {e}", logfile)
        if not dry and runner.pag:
            try:
                name = f"error_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
                runner.pag.screenshot(str(logs_dir / name))
                log(f"停止時の画面を logs/{name} に保存しました", logfile)
            except Exception:
                pass
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
