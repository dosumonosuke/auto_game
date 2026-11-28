"""入力ドライバ（「手足」の出力側）。dry-run と実入力の切替点はここだけにする。

- dry_run=True のとき: 実入力は一切送らない。意図した入力をイベントログ
  （コールバック）に残すだけ。これが既定。
- dry_run=False のときだけ pydirectinput を使う。ゲームは通常の合成入力を
  受け付けないことがあるため、DirectInput 系の入力ライブラリを用いる。

実入力の有効化は config の "dry_run": false で明示的に行うこと。
"""
from __future__ import annotations

import time
from typing import Callable, Optional

# イベント通知用コールバック: (種類, 内容) を受け取る
EventCallback = Callable[[str, str], None]


class InputDriver:
    def __init__(self, dry_run: bool = True, event_cb: Optional[EventCallback] = None) -> None:
        self.dry_run = dry_run
        self._event_cb = event_cb
        self._pdi = None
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

    # --- マウス -----------------------------------------------------------
    def move_to(self, x: int, y: int) -> None:
        """カーソルを絶対座標へ移動する（クリックはしない）。"""
        if self.dry_run:
            self._log("input", f"move_to ({x}, {y}) (dry-run)")
            return
        self._pdi.moveTo(x=int(x), y=int(y))

    def drag_horizontal(self, pixels: int) -> None:
        """カメラ回転用: 左ボタンを押しながらマウスを水平方向へドラッグする。

        スターレイルのカメラは「ボタンを押したままのドラッグ」で回る。
        ボタンなしの相対移動だけではカーソルが動くだけで回転しない
        （2026-11-28 実入力テスト直前に判明した必須修正）。
        符号の意味は要校正（walker 側の steering_sign で吸収）。
        """
        if pixels == 0:
            return
        if self.dry_run:
            self._log("input", f"drag_horizontal {pixels}px (dry-run)")
            return
        self._pdi.mouseDown(button="left")
        try:
            self._pdi.moveRel(xOffset=int(pixels), yOffset=0, duration=0.05)
        finally:
            self._pdi.mouseUp(button="left")

    def click(self, x: int, y: int) -> None:
        if self.dry_run:
            self._log("input", f"click ({x}, {y}) (dry-run)")
            return
        self._pdi.click(x=int(x), y=int(y))
