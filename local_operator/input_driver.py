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
_MOUSEEVENTF_ABSOLUTE = 0x8000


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
        # InternalGetWindowText は相手のウィンドウにメッセージを送らないので、
        # 相手が固まっていてもこちらが待たされない（GetWindowText は待たされることがある）
        title_buf = ctypes.create_unicode_buffer(512)
        user32.InternalGetWindowText(hwnd, title_buf, 512)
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
    def __init__(self, dry_run: bool = True, event_cb: Optional[EventCallback] = None,
                 drag_button: bool = True) -> None:
        self.dry_run = dry_run
        self._event_cb = event_cb
        self._pdi = None
        self._user32 = None
        self._drag_held = False
        # カメラ回転のとき左ボタンを押したままにするか。
        # 2026-11-30 実機: 左ボタンを押したままのドラッグでもカメラは回るが、キャラが武器を構える（攻撃扱い）。
        # PC 版はボタンなしのマウス移動でもカメラが回る想定なので、config の input.drag_button=false で切替える。
        self.drag_button = bool(drag_button)
        self._button_down = False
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

    def activate_window_of(self, exe_name: str) -> bool:
        """exe_name（例 StarRail.exe）の窓を一番前に出す。成功したら True。

        2026-11-30 実機: 操作係の黒い窓がゲームの上にかぶり、中央クリックではゲームが前に出なかった。
        キー入力は使わず、前面スレッドに入力処理を一時的につなげて（AttachThreadInput）
        SetForegroundWindow する方法で前に出す。
        """
        if self.dry_run or self._user32 is None or not hasattr(self._user32, "GetForegroundWindow"):
            return False
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            kernel32.OpenProcess.restype = wintypes.HANDLE
            found = []

            @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            def _enum(hwnd, _lparam):
                if not user32.IsWindowVisible(hwnd):
                    return True
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                h = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
                if h:
                    try:
                        size = wintypes.DWORD(1024)
                        buf = ctypes.create_unicode_buffer(1024)
                        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                            if os.path.basename(buf.value).lower() == exe_name.lower():
                                found.append(hwnd)
                                return False
                    finally:
                        kernel32.CloseHandle(h)
                return True

            user32.EnumWindows(_enum, 0)
            if not found:
                self._log("input", f"activate: window of {exe_name} not found")
                return False
            target = found[0]
            user32.GetForegroundWindow.restype = wintypes.HWND
            fg = user32.GetForegroundWindow()
            if fg == target:
                return True
            if user32.IsIconic(target):
                user32.ShowWindow(target, 9)  # SW_RESTORE
            me = kernel32.GetCurrentThreadId()
            other = user32.GetWindowThreadProcessId(fg, None) if fg else 0
            attached = bool(other and other != me and user32.AttachThreadInput(me, other, True))
            try:
                user32.BringWindowToTop(target)
                user32.SetForegroundWindow(target)
            finally:
                if attached:
                    user32.AttachThreadInput(me, other, False)
            time.sleep(0.3)
            ok = user32.GetForegroundWindow() == target
            self._log("input", f"activate {exe_name}: {'ok' if ok else 'failed'}")
            return ok
        except Exception as exc:  # noqa: BLE001
            self._log("input", f"activate {exe_name} error: {exc}")
            return False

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

    # 押す前に前面がゲームか確かめる（ゲーム以外＝Discord などに文字が入るのを防ぐ）。
    # 2026-11-30 実機: Discord が前面のまま M を押し、利用者の Discord に「m」が入った。
    guard_exe: Optional[str] = "StarRail.exe"

    def _game_in_front(self) -> bool:
        if not self.guard_exe:
            return True
        fg = self.foreground()
        if not fg or not fg.get("exe"):
            return True  # 判定できないときは止めない（テスト環境など）
        if str(fg["exe"]).lower() == self.guard_exe.lower():
            return True
        self._log("input", f"skipped: foreground is {fg.get('exe')} (not {self.guard_exe})")
        return False

    # --- キー入力 ---------------------------------------------------------
    def key_down(self, key: str) -> None:
        if self.dry_run:
            self._log("input", f"key_down {key} (dry-run)")
            return
        if not self._game_in_front():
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
        if self.drag_button:
            if self._user32 is not None:
                self._mouse_event(_MOUSEEVENTF_LEFTDOWN)
            else:
                self._pdi.mouseDown(button="left")
            self._button_down = True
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
        if not self._button_down:
            return
        self._button_down = False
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

    def ui_click(self, x: int, y: int, hold_key: str = "altleft") -> None:
        """画面のボタンを押すクリック。スターレイルのフィールドではマウスが隠れているので、
        Alt を押したまま（マウスを呼び出してから）クリックする。"""
        if self.dry_run:
            self._log("input", f"ui_click ({x}, {y}) with {hold_key} (dry-run)")
            return
        self.key_down(hold_key)
        try:
            time.sleep(0.35)
            self.move_to(x, y)
            time.sleep(0.15)
            self.click(x, y)
            time.sleep(0.2)
        finally:
            self.key_up(hold_key)

    def click(self, x: int, y: int) -> None:
        if self.dry_run:
            self._log("input", f"click ({x}, {y}) (dry-run)")
            return
        if not self._game_in_front():
            return
        if self._user32 is not None:
            self._user32.SetCursorPos(int(x), int(y))
            # 2026-11-30 実機: SetCursorPos だけでは「マウスが動いた」入力にならず、ゲームのボタンが
            # 反応しなかった → 絶対座標のマウス移動（MOVE|ABSOLUTE）も送り、押している時間も少し取る
            try:
                sw = int(self._user32.GetSystemMetrics(0)) or 1920
                sh = int(self._user32.GetSystemMetrics(1)) or 1080
                ax = int(int(x) * 65535 / max(1, sw - 1))
                ay = int(int(y) * 65535 / max(1, sh - 1))
                self._mouse_event(_MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE, dx=ax, dy=ay)
            except Exception:  # noqa: BLE001 - sim の偽 user32 など
                pass
            time.sleep(0.05)
            self._mouse_event(_MOUSEEVENTF_LEFTDOWN)
            time.sleep(0.08)
            self._mouse_event(_MOUSEEVENTF_LEFTUP)
        else:
            self._pdi.click(x=int(x), y=int(y))
