"""ローカル操作係のメインループ（operator）。

役割:
- 頭脳（Muse）が書く commands.json（ゴールキュー）を読み、スキルを順に実行する。
- 実行状態を status.json に書き続ける（頭脳側はこれとスナップショットを見て判断する）。
- 定期的に画面スナップショット PNG を out/ に保存する。
- STOP ファイルが置かれたら即座に現在のスキルを止める（緊急停止）。

安全策:
- 既定は dry-run（config の "dry_run": true）。dry-run では実入力を一切送らない。
- ガチャ・課金・支払いに関するコマンド種別は存在しない（設計上、受け付けない）。

使い方（リポジトリのルートから）:
    python -m local_operator.operator --config local_operator/config.json

config.json が無い場合は config.example.json 相当の内蔵既定値で起動し、
dry-run が強制される。
"""
from __future__ import annotations

import argparse
import json
import os
import time
from datetime import datetime
from typing import Optional

from .capture import ScreenCapture
from .input_driver import InputDriver
from .interact import InteractDetector
from .minimap import MinimapAnalyzer
from .navigator import Navigator
from .walker import Walker

OPERATOR_VERSION = "0.5.1"

# 実入力を送る命令種別（送る前に「入力が届く状況か」を確かめる）
INPUT_COMMAND_TYPES = {"walk", "wall_follow", "turn", "drag_test", "key_test", "unstuck", "interact", "navigate", "dialogue", "tutorial_click"}

# この版の操作係が実行できる命令種別。ここに無い種別と、min_version が
# 自分より新しい命令は「処理済みにせず保留」する（旧版の操作係が更新直後の
# 新命令を読み捨ててしまう事故を防ぐため）。
KNOWN_COMMAND_TYPES = {
    "walk",
    "wall_follow",
    "turn",
    "drag_test",
    "key_test",
    "unstuck",
    "interact",
    "navigate",
    "dialogue",
    "tutorial_click",
    "snapshot",
    "wait",
    "stop",
}


def _version_tuple(text: object) -> tuple:
    try:
        return tuple(int(p) for p in str(text).split("."))
    except ValueError:
        return (0,)

# 内蔵既定値（config が無い場合のフォールバック。dry-run 固定）
DEFAULT_CONFIG = {
    "dry_run": True,
    "monitor_index": 1,
    "minimap": {
        "region": {"left": 47, "top": 57, "width": 186, "height": 186},
        # 2026-11-30 実機: ミニマップの矢印は色相≒96・彩度≒184。すぐ横に来る青いワープ地点アイコン
        # （色相≒103）を矢印と取り違えて向きを読み違えたため、色相の上限を 99 に下げた
        "arrow_hsv_low": [88, 120, 170],
        "arrow_hsv_high": [99, 255, 255],
    },
    # 2026-11-30 実機実測: 480px で +33〜35° → 約14px/度、右ドラッグで方位が増える（+1）
    "walker": {"control_hz": 10, "deadband_deg": 12, "px_per_degree": 14, "steering_sign": 1, "stuck_seconds": 2.5,
               "turn_align_walk_sec": 0.35},
    "input": {"drag_button": False},
    "game_exe": "StarRail.exe",
    "keys": {"forward": "w", "left": "a", "right": "d", "back": "s", "interact": "f"},
    "interact": {"template_path": "local_operator/templates/f_prompt.png", "threshold": 0.85, "search_region": None},
    "commands_file": "local_operator/commands.json",
    "status_file": "local_operator/out/status.json",
    "out_dir": "local_operator/out",
    "stop_file": "local_operator/STOP",
    "snapshot_interval_sec": 3,
    "poll_interval_sec": 0.2,
    "max_snapshots": 20,
}


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def load_config(path: Optional[str]) -> dict:
    """config を読み、内蔵既定値とマージして返す。ファイルが無ければ既定値のみ。

    ファイルが壊れている（JSON として読めない）場合も、生の例外で落とさず
    既定値＋dry-run 強制で起動する（利用者が画面の赤字で詰まらないように）。
    BOM 付きで保存されたファイルも読めるよう utf-8-sig で開く。
    """
    config = json.loads(json.dumps(DEFAULT_CONFIG))  # deep copy
    if path and os.path.exists(path):
        try:
            with open(path, encoding="utf-8-sig") as f:
                user_cfg = json.load(f)
            if not isinstance(user_cfg, dict):
                raise ValueError("config root is not an object")
        except (json.JSONDecodeError, ValueError, OSError) as exc:
            print(f"[operator] config unreadable: {path} ({exc}) -> built-in defaults (dry-run forced)")
            config["dry_run"] = True
            return config
        for key, value in user_cfg.items():
            if isinstance(value, dict) and isinstance(config.get(key), dict):
                config[key].update(value)
            else:
                config[key] = value
    elif path:
        print(f"[operator] config not found: {path} -> built-in defaults (dry-run forced)")
        config["dry_run"] = True
    return config


class Operator:
    def __init__(self, config: dict) -> None:
        self.config = config
        self.dry_run = bool(config.get("dry_run", True))
        self.events: list = []
        self.state = "idle"
        self.current_command: Optional[dict] = None
        self.last_snapshot: Optional[str] = None
        self._last_snapshot_at = 0.0
        self.auto_reload = False
        self.restart_requested = False
        self.screen: Optional[dict] = None

        os.makedirs(config["out_dir"], exist_ok=True)

        # 実行済みコマンド ID の永続化（再起動時に同じ commands.json を再実行しないため）
        self._processed_ids_path = os.path.join(config["out_dir"], "processed_ids.json")
        self._processed_ids: set = set()
        self._deferred_ids: set = set()
        try:
            if os.path.exists(self._processed_ids_path):
                with open(self._processed_ids_path, encoding="utf-8-sig") as f:
                    saved = json.load(f)
                if isinstance(saved, list):
                    self._processed_ids = set(saved)
        except (json.JSONDecodeError, OSError):
            self._processed_ids = set()

        # monitor_index=0（仮想画面）はミニマップ座標がずれるため使わない
        if int(config.get("monitor_index", 1)) == 0:
            config["monitor_index"] = 1
            self._event("system", "monitor_index 0 is not allowed; using 1")

        # キャプチャは失敗しても起動は続ける（dry-run の動作確認を妨げない）
        self.capture: Optional[ScreenCapture] = None
        try:
            self.capture = ScreenCapture(monitor_index=int(config.get("monitor_index", 1)))
            info = self.capture.monitor_info()
            self._event(
                "system",
                f"monitor {info['index']} selected "
                f"({info['width']}x{info['height']}, {info['monitor_count']} monitor(s) connected)",
            )
        except Exception as exc:  # noqa: BLE001 - 起動継続のための意図的な広い捕捉
            self._event("system", f"capture unavailable: {exc}")

        self.driver = InputDriver(
            dry_run=self.dry_run,
            event_cb=self._event,
            drag_button=bool((config.get("input") or {}).get("drag_button", True)),
        )
        self.analyzer = MinimapAnalyzer(config)
        self.walker = Walker(self.capture, self.analyzer, self.driver, config, event_cb=self._event)
        self.detector = InteractDetector(config, event_cb=self._event)
        self.navigator = Navigator(self.capture, self.analyzer, self.driver, self.walker, config, event_cb=self._event)
        # v0.5 目: 画面の状況判定（OCR の部品が無くても、例外を出さずに動く）
        try:
            from .screen_state import ScreenStateReader

            self.screen_reader = ScreenStateReader(config) if self.capture is not None else None
        except Exception as exc:  # noqa: BLE001
            self.screen_reader = None
            self._event("system", f"screen reader unavailable: {exc}")
        self._interact_key = config.get("keys", {}).get("interact", "f")

    # --- 基盤 -------------------------------------------------------------
    def _event(self, kind: str, detail: str) -> None:
        entry = {"ts": _now_iso(), "type": kind, "message": detail}
        self.events.append(entry)
        self.events = self.events[-100:]
        print(f"[operator] {entry['ts']} {kind}: {detail}")

    def _stop_requested(self) -> bool:
        return os.path.exists(self.config["stop_file"])

    def _write_status(self) -> None:
        status = {
            "version": OPERATOR_VERSION,
            "state": self.state,
            "dry_run": self.dry_run,
            "current_command": self.current_command,
            "last_snapshot": self.last_snapshot,
            "screen": self.screen,
            "updated_at": _now_iso(),
            "events": self.events,
        }
        # status_file が設定に無い場合は out_dir から組み立てる（設定欠落で全体が落ちないように）
        path = self.config.get("status_file") or os.path.join(self.config["out_dir"], "status.json")
        # プロセスごとに別の一時ファイル名にする（複数起動時の衝突回避）
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(status, f, ensure_ascii=False, indent=2)
        # Windows では、既存の status.json が別プロセスに開かれている等の理由で
        # 置き換えが PermissionError になることがある（2026-11-28 実機で確認）。
        # 数回リトライし、それでもダメなら直接書き込みに切り替えて落ちないようにする。
        for attempt in range(5):
            try:
                os.replace(tmp, path)  # 原子的に差し替える（読み手が壊れた JSON を掴まないように）
                return
            except PermissionError:
                if attempt == 4:
                    try:
                        with open(path, "w", encoding="utf-8") as f:
                            json.dump(status, f, ensure_ascii=False, indent=2)
                    except OSError:
                        pass  # 状態保存に失敗しても本体ループは止めない
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
                    return
                time.sleep(0.2)

    def _take_snapshot(self) -> None:
        if self.capture is None:
            return
        now = time.monotonic()
        if now - self._last_snapshot_at < float(self.config["snapshot_interval_sec"]):
            return
        self._last_snapshot_at = now
        try:
            frame = self.capture.grab()
            name = "snap_" + datetime.now().strftime("%Y%m%d_%H%M%S") + ".png"
            path = os.path.join(self.config["out_dir"], name)
            ScreenCapture.save_png(frame, path)
            self.last_snapshot = path
            self._prune_snapshots()
        except Exception as exc:  # noqa: BLE001
            self._event("system", f"snapshot failed: {exc}")
            return
        self._read_screen(frame)

    def _read_screen(self, frame) -> None:
        """v0.5: 画面の状況判定（目）。結果は status.json の "screen" に出し、状況が変わったらイベントに残す。
        判定のための見本集めとして、フィールド以外の画面はしばらく out/samples/ に保存する（UID が写るので外に出さない）。"""
        if self.screen_reader is None:
            return
        try:
            s = self.screen_reader.classify(frame)
        except Exception as exc:  # noqa: BLE001
            self._event("system", f"screen read failed: {exc}")
            return
        info = {"state": s.state, "reasons": s.reasons, "quest_title": s.quest_title,
                "quest_objective": s.quest_objective, "heading": s.heading, "at": _now_iso()}
        prev = (self.screen or {}).get("state")
        self.screen = info
        if s.state != prev:
            self._event("screen", f"{prev} -> {s.state} ({'; '.join(s.reasons)})"
                        + (f" quest={s.quest_title}/{s.quest_objective}" if s.quest_title else ""))
            if s.state != "field":
                try:
                    sample_dir = os.path.join(self.config["out_dir"], "samples")
                    os.makedirs(sample_dir, exist_ok=True)
                    existing = sorted(f for f in os.listdir(sample_dir) if f.startswith(s.state + "_"))
                    if len(existing) < 15:
                        ScreenCapture.save_png(frame, os.path.join(
                            sample_dir, f"{s.state}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"))
                except OSError:
                    pass

    def _prune_snapshots(self) -> None:
        out_dir = self.config["out_dir"]
        snaps = sorted(f for f in os.listdir(out_dir) if f.startswith("snap_") and f.endswith(".png"))
        max_keep = int(self.config.get("max_snapshots", 20))
        for old in snaps[:-max_keep] if len(snaps) > max_keep else []:
            try:
                os.remove(os.path.join(out_dir, old))
            except OSError:
                pass

    # --- コマンド実行 -------------------------------------------------------
    def _save_processed_ids(self) -> None:
        try:
            tmp = f"{self._processed_ids_path}.{os.getpid()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(sorted(self._processed_ids, key=str), f)
            os.replace(tmp, self._processed_ids_path)
        except OSError:
            pass  # 保存できなくても本体ループは止めない

    def _read_commands(self) -> list:
        path = self.config["commands_file"]
        if not os.path.exists(path):
            return []
        try:
            with open(path, encoding="utf-8-sig") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError):
            return []  # 書き込み途中などは次ポーリングで再試行
        if not isinstance(data, dict):
            return []
        commands = data.get("commands", [])
        if not isinstance(commands, list):
            return []
        return [c for c in commands if isinstance(c, dict)]

    def _is_runnable(self, command: dict) -> bool:
        """この版の操作係がその命令を実行してよいか。

        知らない種別、または min_version が自分の版より新しい命令は実行しない
        （呼び出し側で「処理済みにせず保留」される）。
        """
        if command.get("type") not in KNOWN_COMMAND_TYPES:
            return False
        min_version = command.get("min_version")
        if min_version is not None and _version_tuple(min_version) > _version_tuple(OPERATOR_VERSION):
            return False
        return True

    def _execute(self, command: dict) -> None:
        ctype = command.get("type")
        self.current_command = command
        self.state = "running"
        self._write_status()
        try:
            if ctype in INPUT_COMMAND_TYPES and not self.dry_run:
                # 送り先（前面のアプリ）と権限を毎回記録する（届かなかったときの切り分け用）
                self._event("input", f"{ctype} target: {self.driver.describe_target()}")
                reason = self.driver.blocked_reason()
                if reason:
                    # UIPI で捨てられると分かっている入力は送らない（「送ったのに動かない」を作らない）
                    self._event("error", f"input_blocked_uipi: {ctype} not sent. {reason}")
                    self.state = "blocked"
                    return
            if ctype == "walk":
                result = self.walker.walk_to_heading(
                    heading_deg=float(command["heading"]),
                    duration_sec=float(command.get("duration_sec", 5)),
                    should_stop=self._stop_requested,
                )
                self._event("skill", f"walk result: {result}")
                if result["result"] == "stuck":
                    self.state = "stuck"
            elif ctype == "wall_follow":
                result = self.walker.wall_follow(
                    side=str(command.get("side", "left")),
                    duration_sec=float(command.get("duration_sec", 5)),
                    should_stop=self._stop_requested,
                )
                self._event("skill", f"wall_follow result: {result}")
                if result["result"] == "stuck":
                    self.state = "stuck"
            elif ctype == "turn":
                result = self.walker.turn_to_heading(
                    heading_deg=float(command["heading"]),
                    timeout_sec=float(command.get("timeout_sec", 4)),
                    should_stop=self._stop_requested,
                )
                self._event("skill", f"turn result: {result}")
            elif ctype == "drag_test":
                # button: この1回だけ左ボタンあり/なしを切替える（校正用）
                # walk_sec: ドラッグのあと前進して、キャラの向きをカメラに合わせてから方位を読む
                #   （2026-11-30 実機: ミニマップの矢印は「キャラの向き」で、止まったままカメラを
                #    回しても変わらない。前進して初めてキャラがカメラの向きを向く）
                saved_button = self.driver.drag_button
                if "button" in command:
                    self.driver.drag_button = bool(command["button"])
                try:
                    result = self.walker.drag_test(
                        pixels=int(command["pixels"]),
                        walk_sec=float(command.get("walk_sec", 0)),
                    )
                finally:
                    self.driver.drag_button = saved_button
                self._event("skill", f"drag_test result: {result}")
            elif ctype == "key_test":
                result = self.walker.key_test(
                    key=str(command.get("key", "w")),
                    count=int(command.get("count", 5)),
                )
                self._event("skill", f"key_test result: {result}")
            elif ctype == "navigate":
                # クエスト自動ナビ: 地図（V）で位置と道を読み、曲がり角ごとに歩いて目的地へ向かう
                result = self.navigator.navigate(
                    max_legs=int(command.get("max_legs", 12)),
                    should_stop=self._stop_requested,
                )
                self._event("skill", f"navigate result: {result}")
                if result["result"] in ("stuck", "map_unreadable", "cannot_close_map", "no_path"):
                    self.state = "stuck"
            elif ctype == "tutorial_click":
                # チュートリアルの光っている丸い枠を1回クリックする（無ければ何もしない）
                from .screen_state import find_tutorial_highlight

                frame = self.capture.grab() if self.capture else None
                s = self.screen_reader.classify(frame) if (frame is not None and self.screen_reader) else None
                if s is not None and s.state == "danger":
                    self._event("error", f"DANGER screen: {s.reasons}. tutorial click skipped")
                else:
                    pt = find_tutorial_highlight(frame) if frame is not None else None
                    if pt is None:
                        self._event("skill", "tutorial_click: no highlight found; no input sent")
                    else:
                        info = self.capture.monitor_info()
                        # 2026-11-30 実機: フィールドではマウスが隠れていて、普通のクリックは効かなかった
                        # （画面の案内「Altキー長押しでマウスを呼び出す」）→ Alt を押したままクリックする
                        self.driver.ui_click(int(info["left"]) + pt[0], int(info["top"]) + pt[1])
                        self._event("skill", f"tutorial_click: alt+clicked highlight at {pt}")
            elif ctype == "dialogue":
                result = self._advance_dialogue(int(command.get("max_steps", 80)))
                self._event("skill", f"dialogue result: {result}")
            elif ctype == "unstuck":
                result = self.walker.unstuck()
                self._event("skill", f"unstuck result: {result}")
            elif ctype == "interact":
                self._do_interact()
            elif ctype == "snapshot":
                self._last_snapshot_at = 0.0
                self._take_snapshot()
            elif ctype == "wait":
                self._wait(float(command.get("duration_sec", 1)))
            elif ctype == "stop":
                self.state = "stopped"
            else:
                # 未知の種別（ガチャ・課金など）は設計上ここに来ても実行しない
                self._event("system", f"unknown command type ignored: {ctype}")
        except Exception as exc:  # noqa: BLE001 - 1件の失敗でループ全体を止めない
            self._event("error", f"command failed: {command} ({exc})")
            self.state = "error"
        finally:
            if self.state == "running":
                self.state = "idle"
            self.current_command = None
            self._write_status()

    def _advance_dialogue(self, max_steps: int = 80) -> dict:
        """v0.5 ステップ②: 会話・ムービーを自動で進める。

        会話中（右上のボタン列が見える）は「1（選択肢があれば①を選ぶ）→ スペース（次のセリフ）」をくり返す。
        2026-11-30 実機: 1 で選択肢①、スペースで次のセリフに進むことを確認。
        暗転・読み込み中は待つ。フィールドに戻ったら終わり。課金・ガチャの画面（danger）なら即座に止まる。
        """
        if self.capture is None or self.screen_reader is None:
            return {"result": "unavailable", "steps": 0}
        steps = 0
        outside = 0
        menu_tries = 0
        while steps < max_steps:
            if self._stop_requested():
                return {"result": "stopped", "steps": steps}
            frame = self.capture.grab()
            if self.screen_reader.dialogue_score(frame) >= 0.75:
                outside = 0
                self.driver.press("1")
                time.sleep(0.25)
                self.driver.press("space")
                steps += 1
                time.sleep(0.6)
                continue
            s = self.screen_reader.classify(frame)
            if s.state == "danger":
                self._event("error", f"DANGER screen during dialogue: {s.reasons}. stopped without input")
                self.state = "danger"
                return {"result": "danger", "steps": steps}
            joined = "".join(t for t, _ in s.texts)
            if any(k in joined for k in ("クリックして閉じる", "クリックして閉じ", "空白をクリック", "クリックして続ける")):
                # お知らせ（新機能解放・報酬など）: 何もない所（画面下の真ん中）をクリックして閉じる
                # 2026-11-30 実機: 「新機能解放 パーティ編成 / 空白をクリックして閉じる」が出た
                info = self.capture.monitor_info()
                self.driver.click(int(info["left"]) + int(info["width"]) // 2, int(info["top"]) + int(info["height"] * 0.93))
                self._event("skill", "dialogue: closed a notice by clicking blank area")
                steps += 1
                time.sleep(1.2)
                continue
            if s.state == "field":
                outside += 1
                if outside >= 2:
                    return {"result": "done", "steps": steps}
            else:
                # 暗転・ムービー・その他は少し待つ（ムービーはスペースで早送りできることが多いので1回押す）
                outside = 0
                if s.state == "menu":
                    # 2026-11-30 実機: キャラ加入の演出（「丹恒 NEW」）はスペースでは閉じなかった。
                    # 演出・お知らせは「画面のどこかをクリック」で閉じるものが多い → スペースと、
                    # 画面下の真ん中（ボタンが置かれにくい所）のクリックを交互に試す。課金画面は上で danger 判定済み
                    if menu_tries % 2 == 0:
                        self.driver.press("space")
                    else:
                        info = self.capture.monitor_info()
                        self.driver.click(int(info["left"]) + int(info["width"]) // 2,
                                          int(info["top"]) + int(info["height"] * 0.93))
                    menu_tries += 1
                time.sleep(1.0)
            steps += 1
            time.sleep(0.3)
        return {"result": "max_steps", "steps": steps}

    def _do_interact(self) -> None:
        """F プロンプトが見えていれば F キーを押す。見えなければ何もしない。"""
        if self.capture is None:
            self._event("interact", "capture unavailable; skipped")
            return
        frame = self.capture.grab()
        found = self.detector.find_prompt(frame)
        if found is None:
            self._event("interact", "F prompt not found; no input sent")
            return
        x, y, score = found
        self._event("interact", f"F prompt found at ({x}, {y}) score={score:.2f}; pressing {self._interact_key}")
        self.driver.press(self._interact_key)

    def _wait(self, duration_sec: float) -> None:
        end = time.monotonic() + duration_sec
        while time.monotonic() < end:
            if self._stop_requested():
                return
            time.sleep(0.1)

    # --- メインループ -------------------------------------------------------
    def run(self) -> None:
        self._event("system", f"operator started v{OPERATOR_VERSION} (dry_run={self.dry_run})")
        elevated = self.driver.operator_elevated()
        if elevated is not None:
            self._event("system", f"operator elevated (admin) = {elevated}")
            if not elevated and not self.dry_run:
                self._event(
                    "system",
                    "WARNING: operator is NOT running as admin. StarRail.exe runs as admin "
                    "(requireAdministrator), so keys/mouse will be dropped by Windows (UIPI). "
                    "Start with operator_start.bat (it asks for admin).",
                )
        self._write_status()
        code_stamp = _code_stamp()
        next_code_check = time.monotonic() + 2.0
        try:
            while True:
                # QUIT ファイル: 操作係を終了する（タスクスケジューラで裏起動しているときの止め方）
                quit_file = self.config.get("quit_file") or "local_operator/QUIT"
                if os.path.exists(quit_file):
                    try:
                        os.remove(quit_file)
                    except OSError:
                        pass
                    self.state = "exited"
                    self._event("system", "QUIT file detected; operator exits")
                    self._write_status()
                    return
                # 自動読み込み直し: プログラム（local_operator/*.py）が更新されたら、命令の合間に自分を起動し直す
                if self.auto_reload and time.monotonic() >= next_code_check:
                    next_code_check = time.monotonic() + 2.0
                    if _code_stamp() != code_stamp:
                        self.state = "reloading"
                        self._event("system", "program files changed; restarting operator to load them")
                        self._write_status()
                        self.restart_requested = True
                        return
                if self._stop_requested():
                    if self.state != "stopped":
                        self.state = "stopped"
                        self._event("system", "STOP file detected; halting")
                        self._write_status()
                    time.sleep(float(self.config["poll_interval_sec"]))
                    continue
                elif self.state == "stopped":
                    self.state = "idle"

                self._take_snapshot()
                for command in self._read_commands():
                    cid = command.get("id")
                    if cid is None or cid in self._processed_ids:
                        continue
                    if not self._is_runnable(command):
                        # 自分の知らない種別／自分より新しい版向けの命令は
                        # 処理済みにせず残す（新版の操作係が後で拾えるように）
                        if cid not in self._deferred_ids:
                            self._deferred_ids.add(cid)
                            self._event(
                                "system",
                                f"command deferred (not for this operator): type={command.get('type')} id={cid}",
                            )
                        continue
                    self._processed_ids.add(cid)
                    self._save_processed_ids()
                    self._execute(command)
                self._write_status()
                time.sleep(float(self.config["poll_interval_sec"]))
        except KeyboardInterrupt:
            self._event("system", "interrupted by user (Ctrl+C)")
            self.state = "stopped"
            self._write_status()


def _code_stamp() -> tuple:
    """local_operator/*.py の更新時刻の一覧（変わったら読み込み直す）。"""
    here = os.path.dirname(os.path.abspath(__file__))
    stamp = []
    try:
        for name in sorted(os.listdir(here)):
            if name.endswith(".py"):
                try:
                    stamp.append((name, os.path.getmtime(os.path.join(here, name))))
                except OSError:
                    pass
    except OSError:
        pass
    return tuple(stamp)


def _disable_console_quick_edit() -> None:
    """コンソールの「簡易編集モード」を切る。

    2026-11-30 実機: 黒い窓の中をクリックすると「選択」モードになり、print が止まって
    操作係全体が固まった（命令の途中で止まり続ける）。簡易編集を切っておけば起きない。
    """
    if os.name != "nt":
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-10)  # STD_INPUT_HANDLE
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return
        new_mode = (mode.value & ~0x0040) | 0x0080  # QUICK_EDIT を外し、EXTENDED_FLAGS を立てる
        kernel32.SetConsoleMode(handle, new_mode)
    except Exception:  # noqa: BLE001
        pass


def _minimize_own_console() -> None:
    """自分の黒い窓を最小化する（ゲームの左上＝ミニマップにかぶって方位が読めなくなるため。2026-11-30 実機）。"""
    if os.name != "nt":
        return
    try:
        import ctypes

        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if hwnd:
            ctypes.windll.user32.ShowWindow(hwnd, 6)  # SW_MINIMIZE
    except Exception:  # noqa: BLE001
        pass


def main() -> None:
    _disable_console_quick_edit()
    _minimize_own_console()
    parser = argparse.ArgumentParser(description="ローカル操作係（local_operator）")
    parser.add_argument("--config", default="local_operator/config.json", help="設定ファイルのパス")
    parser.add_argument("--auto-reload", action="store_true",
                        help="プログラムが更新されたら自分を起動し直す（タスクスケジューラ起動用）")
    args = parser.parse_args()
    config = load_config(args.config)
    op = Operator(config)
    op.auto_reload = bool(args.auto_reload)
    op.run()
    if op.restart_requested:
        # 同じ権限（管理者）・同じ起動方法（pythonw なら窓なし）のまま、新しいプログラムで起動し直す
        import subprocess
        import sys

        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.executable.lower().endswith("pythonw.exe") else 0
        subprocess.Popen([sys.executable, "-m", "local_operator.operator"] + sys.argv[1:],
                         cwd=os.getcwd(), creationflags=flags)


if __name__ == "__main__":
    main()
