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


# ---------------------------------------------------------------------------
# 権限（UIPI）の診断
#
# 2026-11-30 判明: StarRail.exe はマニフェストで requireAdministrator（管理者で動く）。
# Windows の UIPI により、通常権限のプロセスが SendInput / mouse_event で送った入力は、
# 管理者権限で動いているウィンドウが前面にあるとき「黙って」捨てられる
# （SendInput の戻り値・GetLastError にも出ない）。ブラウザ（通常権限）には届くのに
# ゲームには届かない、という症状の正体。対策は操作係自身を管理者として実行すること。
# ---------------------------------------------------------------------------
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_TOKEN_QUERY = 0x0008
_TOKEN_ELEVATION = 20


def is_process_elevated() -> Optional[bool]:
    """この Python（操作係）自身が管理者権限で動いているか。Windows 以外は None。"""
    if os.name != "nt":
        return None
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return None


def foreground_window_info() -> Optional[dict]:
    """いま前面にあるウィンドウの情報（exe 名・タイトル・管理者で動いているか）。

    elevated は True / False / None（調べられなかった）。通常権限から管理者プロセスの
    トークンは開けないことが多いので、その場合は access_denied=True を付ける
    （＝ほぼ確実に管理者で動いている）。Windows 以外・取得失敗時は None。
    """
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        advapi32 = ctypes.windll.advapi32
        user32.GetForegroundWindow.restype = wintypes.HWND
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        length = user32.GetWindowTextLengthW(hwnd)
        title_buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, title_buf, length + 1)
        info = {"hwnd": int(hwnd), "pid": int(pid.value), "title": title_buf.value, "exe": None,
                "elevated": None, "access_denied": False}
        kernel32.OpenProcess.restype = wintypes.HANDLE
        hproc = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not hproc:
            info["access_denied"] = True
            return info
        try:
            size = wintypes.DWORD(1024)
            name_buf = ctypes.create_unicode_buffer(1024)
            if kernel32.QueryFullProcessImageNameW(hproc, 0, name_buf, ctypes.byref(size)):
                info["exe"] = os.path.basename(name_buf.value)
            token = wintypes.HANDLE()
            if advapi32.OpenProcessToken(hproc, _TOKEN_QUERY, ctypes.byref(token)):
                try:
                    elevation = wintypes.DWORD()
                    ret_len = wintypes.DWORD()
                    if advapi32.GetTokenInformation(token, _TOKEN_ELEVATION, ctypes.byref(elevation),
                                                    ctypes.sizeof(elevation), ctypes.byref(ret_len)):
                        info["elevated"] = bool(elevation.value)
                finally:
                    kernel32.CloseHandle(token)
            else:
                info["access_denied"] = True
        finally:
            kernel32.CloseHandle(hproc)
        return info
    except Exception:  # noqa: BLE001 - 診断の失敗で本体を止めない
        return None


def uipi_block_reason(operator_elevated: Optional[bool], fg: Optional[dict]) -> Optional[str]:
    """前面ウィンドウへの入力が UIPI で捨てられる状況なら、その理由（日本語）を返す。届くなら None。"""
    if operator_elevated is None or operator_elevated or not fg:
        return None
    if fg.get("elevated") or fg.get("access_denied"):
        exe = fg.get("exe") or "（不明なアプリ）"
        return (f"前面のアプリ {exe} は管理者権限で動いていますが、操作係は通常権限です。"
                "Windows の権限分離（UIPI）により入力は届きません。"
                "操作係を「管理者として実行」で起動してください（operator_start.bat は自動でそうします）。")
    return None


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

    # --- 入力が届くかの事前診断 -------------------------------------------
    def operator_elevated(self) -> Optional[bool]:
        return is_process_elevated()

    def foreground(self) -> Optional[dict]:
        """前面ウィンドウの情報。実 Windows API を使っていないとき（sim の偽 user32 など）は None。"""
        if self.dry_run or self._user32 is None or not hasattr(self._user32, "GetForegroundWindow"):
            return None
        return foreground_window_info()

    def blocked_reason(self) -> Optional[str]:
        """いま入力を送ると UIPI で捨てられる状況なら、その理由。届く（または判定不能）なら None。"""
        if self.dry_run:
            return None
        fg = self.foreground()
        if fg is None:
            return None
        return uipi_block_reason(self.operator_elevated(), fg)

    def describe_target(self) -> str:
        """ログ用: 入力の送り先（前面のアプリ）と、双方の権限の説明。"""
        op = self.operator_elevated()
        op_text = "admin" if op else ("normal" if op is False else "unknown")
        fg = self.foreground()
        if fg is None:
            return f"operator={op_text}, foreground=unknown"
        if fg.get("elevated") is True or fg.get("access_denied"):
            fg_text = "admin"
        elif fg.get("elevated") is False:
            fg_text = "normal"
        else:
            fg_text = "unknown"
        return f"operator={op_text}, foreground={fg.get('exe') or '?'} ({fg_text}) title={fg.get('title', '')[:40]!r}"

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
