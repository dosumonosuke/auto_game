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
from typing import Dict, List, Optional, Tuple

from .capture import ScreenCapture
from .input_driver import InputDriver
from .interact import InteractDetector
from .minimap import MinimapAnalyzer
from .navigator import Navigator
from .ocr import read_text
from .walker import Walker

OPERATOR_VERSION = "0.5.2"

# 実入力を送る命令種別（送る前に「入力が届く状況か」を確かめる）
INPUT_COMMAND_TYPES = {"walk", "wall_follow", "turn", "drag_test", "key_test", "unstuck", "interact", "navigate", "dialogue", "tutorial_click", "combat", "autoplay", "map_floor", "attack"}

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
    "combat",
    "autoplay",
    "map_floor",
    "attack",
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
        # 戦闘のオート・倍速を一度オンにできたか（押すたびに切り替わるので、オンにできたら二度と押さない）
        self._brain_state_path = os.path.join(config["out_dir"], "brain_state.json")
        self._combat_auto_on = bool(self._load_brain_state().get("combat_auto_on", False))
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
                # 前面がゲームでなければ、まずゲームを前に出す。出せなければ入力しない
                # （2026-11-30 実機: Discord が前面のまま M を押し、利用者の Discord に「m」が入力された）
                fg = self.driver.foreground() or {}
                if fg.get("exe") and str(fg["exe"]).lower() != "starrail.exe":
                    if not self.driver.activate_window_of("StarRail.exe"):
                        self._event("error", f"game_not_foreground: {ctype} not sent (foreground={fg.get('exe')})")
                        self.state = "blocked"
                        return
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
                    target_kind=str(command.get("target", "quest")),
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
                    # 光る枠は点滅するので、見つからなければ少し待って撮り直す（最大1.5秒）
                    for _ in range(6):
                        if pt is not None or self._stop_requested():
                            break
                        time.sleep(0.25)
                        frame = self.capture.grab() if self.capture else None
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
            elif ctype == "map_floor":
                # 地図画面のときだけ、左下の階ボタン（2F / 1F / B1F）を押す（地図以外では何も押さない）
                from .navigator import MAP_FLOOR_BUTTONS

                frame = self.capture.grab() if self.capture else None
                s = self.screen_reader.classify(frame) if (frame is not None and self.screen_reader) else None
                floor = str(command.get("floor", "1F")).upper()
                if s is None or s.state != "map" or floor not in MAP_FLOOR_BUTTONS:
                    self._event("skill", f"map_floor: not on map or unknown floor ({s.state if s else None}, {floor}); no input")
                else:
                    info = self.capture.monitor_info()
                    bx, by = MAP_FLOOR_BUTTONS[floor]
                    self.driver.click(int(info["left"]) + bx, int(info["top"]) + by)
                    self._event("skill", f"map_floor: clicked {floor} at ({bx},{by})")
            elif ctype == "attack":
                # フィールドで攻撃（左クリック）。こわせる箱・障害物を壊す、敵を先に叩いて戦闘を始める。
                # （2026-11-30 利用者の手本動画: 通路の箱を攻撃で壊して報酬、窓ごしの敵を攻撃して戦闘開始）
                # フィールド以外（メニュー・危険な画面など）では押さない
                frame = self.capture.grab() if self.capture else None
                s = self.screen_reader.classify(frame) if (frame is not None and self.screen_reader) else None
                if s is None or s.state != "field":
                    self._event("skill", f"attack: not on field ({s.state if s else None}); no input")
                else:
                    info = self.capture.monitor_info()
                    cx = int(info["left"]) + int(info["width"]) // 2
                    cy = int(info["top"]) + int(info["height"]) // 2
                    n = max(1, min(5, int(command.get("count", 1))))
                    for _ in range(n):
                        self.driver.click(cx, cy)
                        time.sleep(0.6)
                    self._event("skill", f"attack: clicked x{n}")
            elif ctype == "autoplay":
                result = self._autoplay(max_sec=float(command.get("max_sec", 300)))
                self._event("skill", f"autoplay result: {result}")
                if result["result"] in ("need_help", "danger"):
                    self.state = "stuck" if result["result"] == "need_help" else "danger"
            elif ctype == "combat":
                result = self._run_combat(
                    click_auto=bool(command.get("click_auto", False)),
                    click_speed=bool(command.get("click_speed", False)),
                    timeout_sec=float(command.get("timeout_sec", 300)),
                    manual=bool(command.get("manual", False)),
                    use_skill=bool(command.get("use_skill", False)),
                    use_ult=bool(command.get("use_ult", False)),
                )
                self._event("skill", f"combat result: {result}")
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

    def _run_combat(self, click_auto: bool = False, click_speed: bool = False, timeout_sec: float = 300.0,
                    manual: bool = False, use_skill: bool = False, use_ult: bool = False) -> dict:
        """v0.5 ステップ③: 戦闘。戦闘画面（右上の 倍速・オート・|| の列）なら、
        指示があればオート・倍速のボタンを押し、戦闘が終わるまで見守る。

        オート・倍速は「押すたびにオン/オフが切り替わる」ボタンで、一度オンにすると次の戦闘でも残る。
        そのため、押すかどうかは命令で指定する（既定は押さない）。押す前後の画面は out/samples に残す。
        """
        from .screen_state import COMBAT_AUTO_BUTTON, COMBAT_SPEED_BUTTON, COMBAT_THRESHOLD

        if self.capture is None or self.screen_reader is None:
            return {"result": "unavailable"}
        frame = self.capture.grab()
        s = self.screen_reader.classify(frame)
        if s.state == "danger":
            self._event("error", f"DANGER screen at combat start: {s.reasons}. no input sent")
            self.state = "danger"
            return {"result": "danger"}
        if self.screen_reader.combat_score(frame) < COMBAT_THRESHOLD:
            return {"result": "not_combat", "state": s.state}
        info = self.capture.monitor_info()
        ox, oy = int(info["left"]), int(info["top"])
        clicked = []
        if click_auto or click_speed:
            self._save_sample(frame, "combat_before")
            for name, want, (bx, by) in (("speed", click_speed, COMBAT_SPEED_BUTTON),
                                         ("auto", click_auto, COMBAT_AUTO_BUTTON)):
                if want:
                    self.driver.click(ox + bx, oy + by)
                    clicked.append(name)
                    time.sleep(0.8)
            time.sleep(1.0)
            after = self.capture.grab()
            self._save_sample(after, "combat_after")
            self._event("skill", f"combat: clicked {clicked}")
            # 2026-11-30 実機: 最初の戦闘（チュートリアル）では「この戦闘ではオート機能を使用できません」と出た
            # → そのときは自分で戦う（manual）
            joined = "".join(t for t, _ in read_text(after, region=(400, 200, 1520, 420)))
            if "オート" in joined and ("使用できません" in joined or "使用てきません" in joined):
                self._event("skill", "combat: auto is not allowed in this battle -> manual (Q)")
                manual = True
        # 戦闘が終わるまで見守る（右上のボタン列が3回続けて見えなくなったら終わり）。
        # manual のときは、戦闘画面が見えている間 Q（通常攻撃）を押し続ける
        # （2026-11-30 実機: Q を1回押すと、そのキャラの通常攻撃がすぐ出た）
        start = time.monotonic()
        gone = 0
        presses = 0
        while time.monotonic() - start < timeout_sec:
            if self._stop_requested():
                return {"result": "stopped", "clicked": clicked, "presses": presses}
            time.sleep(1.5 if manual else 1.0)
            frame = self.capture.grab()
            if self.screen_reader.combat_score(frame) >= COMBAT_THRESHOLD:
                gone = 0
                if not manual and time.monotonic() - start > 90:
                    # オートのつもりでも90秒終わらない（オートが使えない戦闘・オフになっていた等）→ 自分で戦う
                    self._event("skill", "combat: still fighting after 90s -> manual (Q)")
                    manual = True
                if manual:
                    # 必殺技（1〜4）: エネルギーが満タンのキャラだけ出る。満タンでなければ何も起きない。
                    # 出たときは狙いを選ぶ画面になり、右下に「Space」と出るので Space で決める
                    # （2026-11-30 実機: 数字を押すと必殺技の構えになり、右下に Space の決定ボタンが出た）
                    if use_ult and presses % 4 == 3:
                        for k in ("1", "2", "3", "4"):
                            self.driver.press(k)
                            time.sleep(0.4)
                            self.driver.press("space")
                            time.sleep(1.5)
                    # スキル(E): 1回目で選ぶ・2回目で出す。スキルポイントが無ければ出ず「スキル」が選ばれたまま
                    # になるので、次の回は Q を2回（1回目で通常攻撃を選び直す・2回目で出す）
                    if use_skill and presses % 2 == 0:
                        self.driver.press("e")
                        time.sleep(0.3)
                        self.driver.press("e")
                    else:
                        self.driver.press("q")
                        if use_skill:
                            time.sleep(0.3)
                            self.driver.press("q")
                    presses += 1
                continue
            gone += 1
            if gone >= 3:
                return {"result": "ended", "clicked": clicked, "manual": manual, "presses": presses,
                        "sec": round(time.monotonic() - start, 1)}
        return {"result": "timeout", "clicked": clicked, "manual": manual, "presses": presses}

    def _autoplay(self, max_sec: float = 300.0) -> dict:
        """v0.5 ステップ⑤: 無料のルールで「画面を見て → 次の手を決めて → 動く」をくり返す（頭脳の土台）。

        画面ごとの手（上から順に判定）:
          danger   → 何も押さずに止まる（課金・ガチャ）
          loading  → 待つ
          combat   → オートを試す（使えない戦闘なら Q で戦う）→ 終わるまで見守る
          dialogue → 会話を進める
          お知らせ（空白をクリックして閉じる）→ 空いた所をクリック
          チュートリアルの光る枠 → 押す（同じ場所は3回まで）
          field    → 地図ナビで目的地へ。「着いた」のに進まなければ、ミニマップの金色アイコンへ歩く
          menu     → しばらく待っても変わらなければ Esc
        分からない状態が続いたら need_help で止まり、Muse・利用者に知らせる。
        """
        from .screen_state import find_tutorial_highlight, minimap_target_heading

        if self.capture is None or self.screen_reader is None:
            return {"result": "unavailable"}
        start = time.monotonic()
        actions: List[str] = []
        hl_counts: Dict[Tuple[int, int], int] = {}
        menu_stall = 0
        field_tries = 0
        f_presses = 0
        last_obj = None

        def act(msg: str) -> None:
            actions.append(msg)
            self._event("brain", msg)

        info = self.capture.monitor_info()
        ox, oy, mw, mh = int(info["left"]), int(info["top"]), int(info["width"]), int(info["height"])
        while time.monotonic() - start < max_sec:
            if self._stop_requested():
                return {"result": "stopped", "actions": actions[-15:]}
            frame = self.capture.grab()
            s = self.screen_reader.classify(frame)
            joined = "".join(t for t, _ in s.texts)
            if s.state == "danger":
                self._event("error", f"DANGER screen in autoplay: {s.reasons}. stopped without input")
                return {"result": "danger", "actions": actions[-15:]}
            if s.state == "loading":
                time.sleep(1.0)
                continue
            if s.state == "combat":
                menu_stall = 0
                try_auto = not self._combat_auto_on
                # 自分で戦うとき（オート不可の戦闘など）はスキル・必殺技も使う（2026-11-30 実機で確認）
                r = self._run_combat(click_auto=try_auto, click_speed=try_auto, timeout_sec=600,
                                     use_skill=True, use_ult=True)
                if try_auto and r.get("clicked") and not r.get("manual"):
                    self._combat_auto_on = True  # 一度オンにすると次の戦闘でも残る → 二度と押さない（押すとオフになる）
                    self._save_brain_state({"combat_auto_on": True})
                act(f"combat -> {r}")
                continue
            if s.state == "dialogue":
                menu_stall = 0
                r = self._advance_dialogue(40)
                act(f"dialogue -> {r.get('result')} steps={r.get('steps')}")
                if r.get("result") == "danger":
                    return {"result": "danger", "actions": actions[-15:]}
                continue
            if s.state == "field" and "クリック" not in joined:
                # 「アイテム獲得 / 空白をクリックして閉じる」はフィールドの上に重なって出るので、
                # 画面判定の文字には入らないことがある → 下の真ん中の帯だけ読み直す
                # （2026-11-30 実機: これが出たまま M が効かず、地図が読めずに need_help になった）
                try:
                    band = "".join(t for t, _ in read_text(frame, region=(560, 680, 1360, 760)))
                except Exception:  # noqa: BLE001
                    band = ""
                # OCR が崩れることがある（実機: 「罕自をク.」「て閉」）→ ゆるく見る
                if any(k in band for k in ("クリ", "閉じ", "て閉", "空白", "自をク")):
                    joined += "空白をクリック"
            if any(k in joined for k in ("空白をクリック", "クリックして閉じる", "クリックして閉じ")):
                self.driver.click(ox + mw // 2, oy + int(mh * 0.93))
                act("closed a notice")
                time.sleep(1.2)
                continue
            pt = find_tutorial_highlight(frame)
            if pt is not None:
                key = (pt[0] // 40, pt[1] // 40)
                if hl_counts.get(key, 0) < 3:
                    hl_counts[key] = hl_counts.get(key, 0) + 1
                    self.driver.ui_click(ox + pt[0], oy + pt[1])
                    act(f"tutorial highlight click at {pt}")
                    time.sleep(1.5)
                    continue
            if s.state == "field":
                menu_stall = 0
                obj = s.quest_objective
                if obj != last_obj:
                    field_tries = 0
                    f_presses = 0
                    last_obj = obj
                    act(f"quest objective: {obj}")
                # 目的地のすぐ近くで「F 調べる」が出ていれば押す（2026-11-30 実機: 「カギを使う」で
                # 「F 制御装置」が出た）。目的地から遠い所の F（自販機など）は押さない
                th0 = minimap_target_heading(frame, self.screen_reader._minimap_region)
                fp = self.detector.find_prompt(frame)
                if fp is not None and (th0 is None or th0[1] < 40) and f_presses < 3:
                    f_presses += 1
                    self.driver.press(self._interact_key)
                    act(f"F prompt near target at ({fp[0]},{fp[1]}) score={fp[2]:.2f} -> pressed F")
                    time.sleep(1.5)
                    continue
                field_tries += 1
                if field_tries > 6:
                    return {"result": "need_help", "why": "field: no progress toward the quest target",
                            "actions": actions[-15:]}
                r = self.navigator.navigate(max_legs=6, should_stop=self._stop_requested)
                act(f"navigate -> {r.get('result')} legs={r.get('legs')}")
                if r.get("result") in ("arrived", "no_path", "stuck"):
                    # 目的地が段差の上などで地図の経路が届かない → ミニマップの金色アイコンの方へ歩く
                    fr = self.capture.grab()
                    th = minimap_target_heading(fr, self.screen_reader._minimap_region)
                    if th is not None and th[1] > 12:
                        w = self.walker.walk_to_heading(heading_deg=th[0], duration_sec=min(4.0, 1.0 + th[1] / 25.0),
                                                        should_stop=self._stop_requested)
                        act(f"walk to minimap target heading={th[0]:.0f} dist={th[1]:.0f} -> {w.get('result')}")
                    else:
                        self._do_interact()
                        act("near target: tried interact (F)")
                elif r.get("result") == "map_unreadable":
                    time.sleep(1.0)
                continue
            # menu など: しばらく変わらなければ Esc
            menu_stall += 1
            # 2026-11-30 実機: チュートリアル直後のキャラ画面は、すぐの Esc では閉じず、少し後の Esc で閉じた → 間をあけて何回か
            if menu_stall in (3, 6, 9):
                self.driver.press("esc")
                act("menu stalled -> esc")
            elif menu_stall >= 12:
                return {"result": "need_help", "why": f"unknown screen ({s.state})", "actions": actions[-15:]}
            time.sleep(1.5)
        return {"result": "time_up", "actions": actions[-15:]}

    def _load_brain_state(self) -> dict:
        try:
            with open(self._brain_state_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_brain_state(self, updates: dict) -> None:
        data = self._load_brain_state()
        data.update(updates)
        try:
            with open(self._brain_state_path, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
        except OSError:
            pass

    def _save_sample(self, frame, tag: str) -> None:
        """判定の調整用に、画面を out/samples に保存する（PCの中だけ。UID が写るので外に出さない）"""
        try:
            d = os.path.join(self.config["out_dir"], "samples")
            os.makedirs(d, exist_ok=True)
            ScreenCapture.save_png(frame, os.path.join(d, f"{tag}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"))
        except Exception:  # noqa: BLE001
            pass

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
