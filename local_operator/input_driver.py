"""入力ドライバ（「手足」の出力側）。dry-run と実入力の切替点はここだけにする。

- dry_run=True のとき: 実入力は一切送らない。意図した入力をイベントログ
  （コールバック）に残すだけ。これが既定。
- dry_run=False のとき:
  - キーボードは pydirectinput（スキャンコード系）を使う。
  - マウスは Windows API を直接使う（2026-11-28 実機での切り分け結果）:
    pydirectinput の moveRel は実機で動きが小さく刻まれ、カメラが回らなかった。
    一方、user32.mouse_event の相対移動はゲーム側で正しく効いたため、
    ドラッグは mouse_event の相対デルタ、位置決めは SetCursorPos で行う。

実入力の有効化は config の "dry_run": false で明示的に行うこと。
"""
from __future__ import annotations

import os
import time
from typing import Callable, Optional

# イベント通知用コールバック: (種類, 内容) を受け取る
EventCallback = Callable[[str, str], None]

# mouse_event フラグ
_MOUSEEVENTF_MOVE = 0x0001
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004


def _get_user32():
    """Windows の user32 を返す（テストでは差し替え可能にする）。"""
    if os.name != "nt":
        return None
    import ctypes

    return ctypes.windll.user32


class InputDriver:
    def __init__(self, dry_run: bool = True, event_cb: Optional[EventCallback] = None) -> None:
        self.dry_run = dry_run
        self._event_cb = event_cb
        self._pdi = None
        self._user32 = None
        self._drag_held = False
        self._dry_drag_count = 0  # dry-run のドラッグ連投を集約して記録するための集計
        self._dry_drag_total = 0
        if not dry_run:
            try:
                import pydirectinput

                pydirectinput.FAILSAFE = False  # 画面端フェイルセーフは使わない（停止は STOP ファイルで管理）
                self._pdi = pydirectinput
            except ImportError as exc:
                raise RuntimeError(
                    "pydirectinput がインストールされていません。"
                    "pip install -r requirements-local-operator.txt を実行してください。"
                ) from exc
            self._user32 = _get_user32()
            if self._user32 is not None:
                # 座標系を実ピクセルに一致させる（表示スケーリング時のズレ防止）
                try:
                    self._user32.SetProcessDPIAware()
                except Exception:  # noqa: BLE001 - 失敗しても致命的ではない
                    pass

    def _log(self, kind: str, detail: str) -> None:
        if self._event_cb:
            self._event_cb(kind, detail)

    # --- キー入力 ---------------------------------------------------------
    def key_down(self, key: str) -> None:
        if self.dry_run:
            self._log("input", f"key_down {key} (dry-run)")
            return
        self._pdi.keyDown(key)

    def key_up(self, key: str) -> None:
        if self.dry_run:
            self._log("input", f"key_up {key} (dry-run)")
            return
        self._pdi.keyUp(key)

    def press(self, key: str, hold_sec: float = 0.05) -> None:
        """キーを短く押して離す。"""
        self.key_down(key)
        time.sleep(hold_sec)
        self.key_up(key)

    # --- マウス（Windows API 直接。pydirectinput の移動は実機で効きが悪かった） ---
    def _mouse_event(self, flags: int, dx: int = 0, dy: int = 0) -> None:
        if self._user32 is not None:
            self._user32.mouse_event(flags, int(dx), int(dy), 0, 0)

    def move_to(self, x: int, y: int) -> None:
        """カーソルを絶対座標へ移動する（クリックはしない）。SetCursorPos で確実に置く。"""
        if self.dry_run:
            self._log("input", f"move_to ({x}, {y}) (dry-run)")
            return
        if self._user32 is not None:
            self._user32.SetCursorPos(int(x), int(y))
        else:
            self._pdi.moveTo(x=int(x), y=int(y))

    def begin_drag(self) -> None:
        """ドラッグ保持セッションの開始（左ボタンを押したままにする）。

        スキル中はボタンを押しっぱなしにして相対移動だけを送り続ける。
        押す→離すを繰り返すと、そのたびにゲーム側で通常攻撃（クリック）と
        判定されてしまうため（2026-11-29 実機の回転テスト t4 で確認）。
        """
        if self._drag_held:
            return
        if self.dry_run:
            self._log("input", "begin_drag (dry-run)")
            self._drag_held = True
            self._dry_drag_count = 0
            self._dry_drag_total = 0
            return
        if self._user32 is not None:
            self._mouse_event(_MOUSEEVENTF_LEFTDOWN)
        else:
            self._pdi.mouseDown(button="left")
        self._drag_held = True

    def end_drag(self) -> None:
        """ドラッグ保持セッションの終了（左ボタンを離す）。"""
        if not self._drag_held:
            return
        self._drag_held = False
        if self.dry_run:
            if self._dry_drag_count:
                self._log(
                    "input",
                    f"drag_horizontal x{self._dry_drag_count} total {self._dry_drag_total}px (dry-run)",
                )
                self._dry_drag_count = 0
                self._dry_drag_total = 0
            self._log("input", "end_drag (dry-run)")
            return
        if self._user32 is not None:
            self._mouse_event(_MOUSEEVENTF_LEFTUP)
        else:
            self._pdi.mouseUp(button="left")

    def _drag_move(self, pixels: int) -> None:
        """ボタン保持中の相対移動だけを行う（mouse_event の相対デルタを小分け）。"""
        if self._user32 is not None:
            remaining = int(pixels)
            step = 50 if remaining > 0 else -50
            while remaining != 0:
                delta = step if abs(remaining) > abs(step) else remaining
                self._mouse_event(_MOUSEEVENTF_MOVE, dx=delta, dy=0)
                remaining -= delta
                time.sleep(0.008)
        else:
            self._pdi.moveRel(xOffset=int(pixels), yOffset=0, duration=0.05)

    def drag_horizontal(self, pixels: int) -> None:
        """カメラ回転用: 左ボタンを押しながらマウスを水平方向へドラッグする。

        移動は mouse_event の相対デルタを小分けにして送る（実機で効いた方式）。
        相対デルタはゲームのカメラ入力がそのまま読むため、カーソルの現在位置に
        依存せず回転する。符号の意味は walker 側の steering_sign で吸収する。
        begin_drag 中はボタンの押し直しをせず、移動だけを送る。
        """
        if pixels == 0:
            return
        if self.dry_run:
            # 1回ごとに記録すると status のイベント履歴が埋まるため、集約して end_drag で出す
            self._dry_drag_count += 1
            self._dry_drag_total += int(pixels)
            return
        if self._drag_held:
            self._drag_move(pixels)
            return
        self.begin_drag()
        try:
            self._drag_move(pixels)
        finally:
            self.end_drag()

    def click(self, x: int, y: int) -> None:
        if self.dry_run:
            self._log("input", f"click ({x}, {y}) (dry-run)")
            return
        if self._user32 is not None:
            self._user32.SetCursorPos(int(x), int(y))
            self._mouse_event(_MOUSEEVENTF_LEFTDOWN)
            self._mouse_event(_MOUSEEVENTF_LEFTUP)
        else:
            self._pdi.click(x=int(x), y=int(y))
