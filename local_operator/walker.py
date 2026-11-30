"""歩行スキル（「手足」の中心）。

walk_to_heading: 指定したコンパス方位へ、カメラを回して向きを合わせ続けながら
前進キーを押し続ける。移動検証（ミニマップのフレーム差分）で「進んでいない」
状態が stuck_seconds 続いたらスタックと判定し、キーを離して停止・報告する。

wall_follow: 壁沿い移動の補助。壁側へ軽く寄せ続けながら前進し、
進みが止まったら壁と反対側へ小さく離れて再試行する（v0.1 では補助レベル）。

実入力は InputDriver 経由のみ。dry-run 時は一切キーを送らない。
緊急停止は should_stop() コールバック（STOP ファイル監視など）で受ける。
"""
from __future__ import annotations

import time
from typing import Callable, Optional

from .capture import ScreenCapture
from .input_driver import InputDriver
from .minimap import MinimapAnalyzer, heading_error

ShouldStop = Callable[[], bool]
EventCallback = Callable[[str, str], None]


class Walker:
    def __init__(
        self,
        capture: Optional[ScreenCapture],
        analyzer: MinimapAnalyzer,
        driver: InputDriver,
        config: dict,
        event_cb: Optional[EventCallback] = None,
    ) -> None:
        self._capture = capture
        self._analyzer = analyzer
        self._driver = driver
        wcfg = config.get("walker", {})
        # --- 要校正パラメータ（実機で挙動を見て調整する） ---
        self._px_per_degree = float(wcfg.get("px_per_degree", 6))
        self._steering_sign = int(wcfg.get("steering_sign", 1))  # ドラッグ方向と回転方向の対応
        # ----------------------------------------------------
        # turn: 1回ドラッグするたびに前進する秒数（0 = 歩かない）。キャラの向きはカメラ回転だけでは変わらないため
        self._turn_align_walk_sec = float(wcfg.get("turn_align_walk_sec", 0.0))
        self._max_drag_px = int(wcfg.get("max_drag_px", 480))
        # 移動判定: 約0.6秒前のミニマップから何px ずれたら「進んでいる」とみなすか（2026-11-30 改訂）
        self._move_threshold_px = float(wcfg.get("move_threshold_px", 2.0))
        self._sprint_key = str(wcfg.get("sprint_key", "") or "")
        self._deadband_deg = float(wcfg.get("deadband_deg", 12))
        self._stuck_seconds = float(wcfg.get("stuck_seconds", 2.5))
        self._control_hz = float(wcfg.get("control_hz", 10))
        # スタック時の自動復帰（v0.2）: 止まって報告する前に、現場で立て直しを試す回数
        self._recover_attempts = int(wcfg.get("recover_attempts", 2))
        self._recover_back_sec = float(wcfg.get("recover_back_sec", 0.4))
        self._recover_strafe_sec = float(wcfg.get("recover_strafe_sec", 0.3))
        self._minimap_region = config.get("minimap", {}).get("region")
        self._game_exe = str(config.get("game_exe", "StarRail.exe"))
        keys = config.get("keys", {})
        self._key_forward = keys.get("forward", "w")
        self._key_back = keys.get("back", "s")
        self._key_left = keys.get("left", "a")
        self._key_right = keys.get("right", "d")
        self._event_cb = event_cb

    def _log(self, kind: str, detail: str) -> None:
        if self._event_cb:
            self._event_cb(kind, detail)

    def _minimap_frame(self):
        if self._capture is None:
            return None
        return self._capture.grab(self._minimap_region)

    def _focus_game_area(self) -> None:
        """入力の宛先をゲーム画面に合わせる（実入力テストで必須）。

        カーソルをキャプチャ対象モニターの中央へ移し、1回クリックして
        ゲーム側にフォーカスを渡す。これをしないと、キー入力やドラッグが
        手前の別ウィンドウ（コマンドプロンプト等）に行ってしまう。
        中央クリックはフィールド画面では通常攻撃1回分に相当するが、
        敵が正面にいなければ空振りで害はない。
        """
        if self._capture is None:
            return
        # まずゲームの窓を一番前に出す（操作係の黒い窓がかぶっていても大丈夫なように）
        activate = getattr(self._driver, "activate_window_of", None)
        if activate is not None:
            activate(self._game_exe)
        try:
            info = self._capture.monitor_info()
        except Exception:  # noqa: BLE001 - フォーカス補助の失敗でスキル全体は止めない
            return
        cx = int(info["left"]) + int(info["width"]) // 2
        cy = int(info["top"]) + int(info["height"]) // 2
        self._driver.move_to(cx, cy)
        self._driver.click(cx, cy)

    # ------------------------------------------------------------------
    def walk_to_heading(
        self,
        heading_deg: float,
        duration_sec: float,
        should_stop: Optional[ShouldStop] = None,
        unstuck_hook: Optional[Callable[[], None]] = None,
    ) -> dict:
        """指定方位へ duration_sec 歩き続ける。

        戻り値: {"result": "done"|"stuck"|"stopped", "elapsed_sec": float,
                  "last_heading": float|None}
        スタック時は unstuck_hook が渡されていれば 1 回だけ呼ぶ
        （ゲーム側の「スタック解除」の自動実行は v0.1 では行わない。既定は停止して報告）。
        """
        if self._capture is None:
            # 画面が読めない状態での実入力は危険なので、歩かずに報告する
            self._log("skill", "walk_to_heading aborted: capture unavailable")
            return {"result": "no_frame", "elapsed_sec": 0.0, "last_heading": None}

        interval = 1.0 / self._control_hz
        start = time.monotonic()
        last_moving_at = start
        last_heading: Optional[float] = None
        result = "done"
        recoveries_used = 0

        self._log("skill", f"walk_to_heading start heading={heading_deg} duration={duration_sec}s")
        self._focus_game_area()
        self._driver.begin_drag()  # 歩行中もボタン保持でステアリング（攻撃連打の防止）
        self._driver.key_down(self._key_forward)
        if self._sprint_key:
            self._driver.key_down(self._sprint_key)  # ダッシュ（config walker.sprint_key。空なら使わない）
        try:
            while True:
                now = time.monotonic()
                elapsed = now - start
                if elapsed >= duration_sec:
                    break
                if should_stop and should_stop():
                    result = "stopped"
                    break

                frame = self._minimap_frame()
                if frame is not None:
                    est = self._analyzer.estimate_heading(frame)
                    if est is not None:
                        last_heading = est.heading_deg
                        err = heading_error(heading_deg, est.heading_deg)
                        if abs(err) > self._deadband_deg:
                            px = int(err * self._px_per_degree * self._steering_sign)
                            px = max(-480, min(480, px))  # 1回のドラッグ量に上限（暴走防止）
                            self._driver.drag_horizontal(px)
                    shift = self._analyzer.update_movement(frame)
                    if shift > self._move_threshold_px:  # 約0.6秒前より地図がずれている = 進んでいる
                        last_moving_at = now
                    elif now - last_moving_at >= self._stuck_seconds:
                        if recoveries_used < self._recover_attempts:
                            # v0.2: 頭脳の指示を待たず、現場で立て直してから続ける
                            recoveries_used += 1
                            self._log(
                                "skill",
                                f"stuck detected: auto-recovery {recoveries_used}/{self._recover_attempts}",
                            )
                            self._recover(recoveries_used)
                            self._driver.key_down(self._key_forward)
                            last_moving_at = time.monotonic()
                            continue
                        result = "stuck"
                        self._log("skill", "stuck detected: no movement while walking (recovery exhausted)")
                        break
                time.sleep(interval)
        finally:
            if self._sprint_key:
                self._driver.key_up(self._sprint_key)
            self._driver.key_up(self._key_forward)
            self._driver.end_drag()

        if result == "stuck" and unstuck_hook is not None:
            # 将来用フック: 頭脳側の判断でスタック解除を試す場合に使う（v0.1 既定は未接続）
            unstuck_hook()

        self._log("skill", f"walk_to_heading end result={result}")
        return {
            "result": result,
            "elapsed_sec": round(time.monotonic() - start, 2),
            "last_heading": last_heading,
            "recoveries": recoveries_used,
        }

    # ------------------------------------------------------------------
    def _recover(self, attempt: int) -> None:
        """スタックからの自動復帰（v0.2）。前進を離し、少し下がって横にずれる。

        attempt が奇数なら左、偶数なら右へずれる（同じ回避を繰り返さない）。
        前進キーは呼び出し側が押し直す前提で、ここでは離した状態で終える。
        """
        self._driver.key_up(self._key_forward)
        self._driver.press(self._key_back, hold_sec=self._recover_back_sec)
        strafe = self._key_left if attempt % 2 == 1 else self._key_right
        self._driver.press(strafe, hold_sec=self._recover_strafe_sec)

    def unstuck(self) -> dict:
        """頭脳から明示的に呼ばれた場合の脱出ムーブ（後退＋横移動＋少し回転）。"""
        self._log("skill", "unstuck start")
        self._recover(1)
        self._driver.drag_horizontal(int(45 * self._px_per_degree * self._steering_sign))
        self._log("skill", "unstuck end")
        return {"result": "done"}

    def turn_to_heading(
        self,
        heading_deg: float,
        timeout_sec: float = 4.0,
        should_stop: Optional[ShouldStop] = None,
    ) -> dict:
        """歩かずに、指定方位へ向きだけを合わせる。

        ミニマップから現在方位が読める間は誤差を見ながら細かく回し、
        読めない場合は何もしないで報告する（当てずっぽうの回転はしない）。
        """
        interval = 1.0 / self._control_hz
        start = time.monotonic()
        last_heading: Optional[float] = None
        result = "timeout"  # 目標に到達したときだけ "done" にする（結果の読み違い防止）
        trace: list[str] = []  # v0.3.4: 切り分け用に毎回の読みとドラッグを記録する
        self._log("skill", f"turn_to_heading start heading={heading_deg}")
        self._focus_game_area()
        # ボタンは押しっぱなしで保持し、移動だけを送り続ける（攻撃連打の防止）
        self._driver.begin_drag()
        try:
            while time.monotonic() - start < timeout_sec:
                if should_stop and should_stop():
                    result = "stopped"
                    break
                frame = self._minimap_frame()
                if frame is None:
                    result = "no_frame"
                    break
                est = self._analyzer.estimate_heading(frame)
                if est is None:
                    result = "heading_unknown"
                    break
                last_heading = est.heading_deg
                err = heading_error(heading_deg, est.heading_deg)
                elapsed = time.monotonic() - start
                if abs(err) <= self._deadband_deg:
                    trace.append(f"{elapsed:.1f}s h={last_heading:.1f} err={err:+.1f} done")
                    result = "done"
                    break
                px = int(err * self._px_per_degree * self._steering_sign)
                px = max(-self._max_drag_px, min(self._max_drag_px, px))  # 1回のドラッグ量に上限（暴走防止）
                trace.append(f"{elapsed:.1f}s h={last_heading:.1f} err={err:+.1f} px={px:+d}")
                self._driver.drag_horizontal(px)
                if self._turn_align_walk_sec > 0:
                    # 2026-11-30 実機: ミニマップの矢印は「キャラの向き」で、止まったままカメラを
                    # 回しても変わらない。ほんの少し前進してキャラをカメラの向きに合わせてから読む
                    time.sleep(0.15)
                    self._driver.key_down(self._key_forward)
                    time.sleep(self._turn_align_walk_sec)
                    self._driver.key_up(self._key_forward)
                    time.sleep(0.25)
                else:
                    time.sleep(interval)
        finally:
            if self._turn_align_walk_sec > 0:
                self._driver.key_up(self._key_forward)
            self._driver.end_drag()
        self._log("skill", "turn trace: " + (" | ".join(trace) if trace else "(no readings)"))
        self._log("skill", f"turn_to_heading end result={result}")
        return {"result": result, "last_heading": last_heading}

    # ------------------------------------------------------------------
    def _sample_heading(self, samples: int = 3, interval_sec: float = 0.15) -> Optional[float]:
        """現在方位を複数回読んで中央値を返す（1フレームの読み違いに強くする）。"""
        vals: list[float] = []
        for i in range(samples):
            frame = self._minimap_frame()
            if frame is not None:
                est = self._analyzer.estimate_heading(frame)
                if est is not None:
                    vals.append(est.heading_deg)
            if i + 1 < samples:
                time.sleep(interval_sec)
        if not vals:
            return None
        vals.sort()
        return vals[len(vals) // 2]

    def drag_test(self, pixels: int, settle_sec: float = 0.6, walk_sec: float = 0.0) -> dict:
        """校正用: ドラッグを1回だけ行い、回転量（符号と px/deg）を実測する。

        ループで追いかけず「1回のドラッグ → 前後の方位の差」だけを見るので、
        ゲイン（何 px で 1° 回るか）と符号を純粋に測れる。
        """
        if self._capture is None:
            self._log("skill", "drag_test aborted: capture unavailable")
            return {"result": "no_frame", "pixels": int(pixels), "before": None, "after": None, "delta": None}
        self._log("skill", f"drag_test start pixels={int(pixels)}")
        self._focus_game_area()
        before = self._sample_heading()
        if before is None:
            self._log("skill", "drag_test end result=heading_unknown (before)")
            return {"result": "heading_unknown", "pixels": int(pixels), "before": None, "after": None, "delta": None}
        self._driver.drag_horizontal(int(pixels))
        time.sleep(settle_sec)
        if walk_sec > 0:
            # ミニマップの矢印はキャラの向き。少し前進してキャラをカメラの向きに向かせてから読む
            self._driver.key_down(self._key_forward)
            time.sleep(walk_sec)
            self._driver.key_up(self._key_forward)
            time.sleep(0.3)
        after = self._sample_heading()
        if after is None:
            self._log("skill", "drag_test end result=heading_unknown (after)")
            return {"result": "heading_unknown", "pixels": int(pixels), "before": before, "after": None, "delta": None}
        delta = heading_error(after, before)
        self._log(
            "skill",
            f"drag_test pixels={int(pixels)} before={before:.1f} after={after:.1f} delta={delta:+.1f}",
        )
        return {"result": "done", "pixels": int(pixels), "before": before, "after": after, "delta": delta}

    def key_test(self, key: str = "w", count: int = 5, interval_sec: float = 0.3) -> dict:
        """切り分け用: 指定キーを回数分だけ押す。画面キャプチャもフォーカス操作もしない。

        ゲームではなくブラウザやメモ帳の入力欄で「合成キーがそもそも届くか」を
        確認するための最小テスト。フォーカスは利用者が事前に合わせておく前提。
        """
        self._log("skill", f"key_test start key={key} count={int(count)}")
        for _ in range(int(count)):
            self._driver.key_down(key)
            time.sleep(0.05)
            self._driver.key_up(key)
            time.sleep(interval_sec)
        self._log("skill", f"key_test end: pressed {key} x{int(count)}")
        return {"result": "done", "key": key, "count": int(count)}

    # ------------------------------------------------------------------
    def wall_follow(
        self,
        side: str,
        duration_sec: float,
        should_stop: Optional[ShouldStop] = None,
    ) -> dict:
        """壁沿い移動の補助。side は "left"（左の壁に沿う）または "right"。

        壁側の横移動キーを短く刻んで当て続けながら前進する。
        進みが止まったら反対側へ 0.3 秒離れてから再開する（壁の角・障害物の回避の初歩）。
        """
        if side not in ("left", "right"):
            raise ValueError("side は 'left' か 'right' を指定してください")
        if self._capture is None:
            self._log("skill", "wall_follow aborted: capture unavailable")
            return {"result": "no_frame", "elapsed_sec": 0.0}
        strafe_toward = self._key_left if side == "left" else self._key_right
        strafe_away = self._key_right if side == "left" else self._key_left

        interval = 1.0 / self._control_hz
        start = time.monotonic()
        last_moving_at = start
        last_strafe_at = 0.0
        result = "done"

        self._log("skill", f"wall_follow start side={side} duration={duration_sec}s")
        self._driver.key_down(self._key_forward)
        try:
            while True:
                now = time.monotonic()
                if now - start >= duration_sec:
                    break
                if should_stop and should_stop():
                    result = "stopped"
                    break

                # 壁側へ軽く寄せ続ける
                if now - last_strafe_at >= 0.6:
                    self._driver.press(strafe_toward, hold_sec=0.12)
                    last_strafe_at = now

                frame = self._minimap_frame()
                if frame is not None:
                    shift = self._analyzer.update_movement(frame)
                    if shift > self._move_threshold_px:
                        last_moving_at = now
                    elif now - last_moving_at >= 1.0:
                        # 進めていない: 壁から少し離れて仕切り直す
                        self._driver.press(strafe_away, hold_sec=0.3)
                        last_moving_at = now
                    elif now - last_moving_at >= self._stuck_seconds:
                        result = "stuck"
                        self._log("skill", "wall_follow stuck detected")
                        break
                time.sleep(interval)
        finally:
            self._driver.key_up(self._key_forward)

        self._log("skill", f"wall_follow end result={result}")
        return {"result": result, "elapsed_sec": round(time.monotonic() - start, 2)}
