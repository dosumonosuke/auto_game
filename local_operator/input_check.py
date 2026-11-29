"""入力到達チェック（input_check.bat から起動する日本語 GUI）。

ゲームの前に「合成入力がそもそも届くか」を2段階で確かめ、結果を
local_operator/out/input_check.json に残す（Muse が読める）。

  段階1（自動・ゲーム不要）: このツール自身の入力欄に W を5回送り、"wwwww" になるかを確認。
                             マウスの相対移動でカーソルが動くかも確認。
  段階2（ゲーム）          : 10秒以内にゲームを前面にしてもらい、W を1秒押して画面が動いたかを
                             画像の差分で判定（そのあと S を1秒押して元に戻る）。

安全策:
- 前面が「このツールの窓」/「StarRail.exe」でないときは、何も送らない（よそのアプリに
  文字を打ち込まないため）。
- 送るのは W / S キーと、カーソルの小さな移動だけ。
"""
from __future__ import annotations

import json
import os
import threading
import time
import tkinter as tk
from datetime import datetime

from .input_driver import (
    InputDriver,
    _MOUSEEVENTF_MOVE,
    foreground_window_info,
    is_process_elevated,
    uipi_block_reason,
)

GAME_EXE = "StarRail.exe"
OUT_DIR = os.path.join("local_operator", "out")
RESULT_PATH = os.path.join(OUT_DIR, "input_check.json")


def _save(result: dict) -> None:
    os.makedirs(OUT_DIR, exist_ok=True)
    data = {}
    if os.path.exists(RESULT_PATH):
        try:
            with open(RESULT_PATH, encoding="utf-8-sig") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError):
            data = {}
    data.update(result)
    data["updated_at"] = datetime.now().isoformat(timespec="seconds")
    with open(RESULT_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _root_hwnd(widget: tk.Misc) -> int:
    import ctypes

    return int(ctypes.windll.user32.GetAncestor(widget.winfo_id(), 2))  # GA_ROOT


def _cursor_pos() -> tuple:
    import ctypes
    from ctypes import wintypes

    pt = wintypes.POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    return (pt.x, pt.y)


class App:
    def __init__(self) -> None:
        self.driver = InputDriver(dry_run=False)
        self.elevated = is_process_elevated()
        self.root = tk.Tk()
        self.root.title("入力到達チェック（ローカル操作係）")
        self.root.geometry("760x560+200+150")
        font = ("Yu Gothic UI", 13)
        big = ("Yu Gothic UI", 15, "bold")
        tk.Label(self.root, text="入力到達チェック", font=("Yu Gothic UI", 20, "bold")).pack(pady=(14, 4))
        adm = "管理者として実行中 ✔" if self.elevated else "通常の権限で実行中（ゲームには届きません）"
        tk.Label(self.root, text=f"この操作係：{adm}", font=big,
                 fg="#1a7f37" if self.elevated else "#c62828").pack()
        tk.Label(self.root, text="↓ 段階1で、ここに W が5回入力されます", font=font).pack(pady=(12, 0))
        self.entry = tk.Entry(self.root, font=("Consolas", 22), width=20, justify="center")
        self.entry.pack(pady=6)
        row = tk.Frame(self.root)
        row.pack(pady=8)
        self.b1 = tk.Button(row, text="段階1：このPCで入力が届くか", font=big, width=24, command=self.stage1)
        self.b1.grid(row=0, column=0, padx=8)
        self.b2 = tk.Button(row, text="段階2：ゲームに届くか", font=big, width=20, command=self.stage2)
        self.b2.grid(row=0, column=1, padx=8)
        self.msg = tk.Label(self.root, text="ボタンを押してください。", font=font, wraplength=700, justify="left")
        self.msg.pack(pady=12, fill="x")
        tk.Button(self.root, text="閉じる", font=font, width=10, command=self.root.destroy).pack(pady=6)
        _save({"operator_elevated": self.elevated})

    def say(self, text: str, color: str = "black") -> None:
        self.msg.config(text=text, fg=color)
        self.root.update_idletasks()

    def busy(self, on: bool) -> None:
        state = "disabled" if on else "normal"
        self.b1.config(state=state)
        self.b2.config(state=state)

    # --- 段階1 ----------------------------------------------------------
    def stage1(self) -> None:
        self.busy(True)
        self.entry.delete(0, "end")
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.focus_force()
        self.entry.focus_set()
        self.say("段階1：この窓に W を5回送ります…（マウスはさわらないでください）")
        self.root.after(600, self._stage1_send)

    def _stage1_send(self) -> None:
        fg = foreground_window_info()
        mine = _root_hwnd(self.root)
        if not fg or fg.get("hwnd") != mine:
            self.root.attributes("-topmost", False)
            self.busy(False)
            self.say("この窓を前面に出せなかったので、安全のため何も送りませんでした。\n"
                     "この窓をクリックしてから、もう一度「段階1」を押してください。", "#c62828")
            return

        def work():
            for _ in range(5):
                self.driver.press("w", hold_sec=0.05)
                time.sleep(0.12)
            before = _cursor_pos()
            self.driver._mouse_event(_MOUSEEVENTF_MOVE, dx=40, dy=0)
            time.sleep(0.15)
            after = _cursor_pos()
            self.driver._mouse_event(_MOUSEEVENTF_MOVE, dx=-40, dy=0)
            self.root.after(400, lambda: self._stage1_done(before, after))

        threading.Thread(target=work, daemon=True).start()

    def _stage1_done(self, before: tuple, after: tuple) -> None:
        self.root.attributes("-topmost", False)
        text = self.entry.get()
        keys_ok = text.lower() == "wwwww"
        mouse_ok = after[0] != before[0]
        _save({"stage1": {"keys_ok": keys_ok, "typed": text, "mouse_ok": mouse_ok,
                          "cursor_before": before, "cursor_after": after}})
        lines = [
            f"キーボード：{'OK（wwwww と入りました）' if keys_ok else 'NG（入った文字: ' + repr(text) + '）'}",
            f"マウス：{'OK（カーソルが動きました）' if mouse_ok else 'NG（カーソルが動きませんでした）'}",
        ]
        if keys_ok and mouse_ok:
            lines.append("→ このPCの中では合成入力は正しく届きます。次は「段階2」でゲームを確かめてください。")
        else:
            lines.append("→ ゲーム以前の問題です。セキュリティソフトなどが入力をブロックしている可能性があります。")
        self.say("\n".join(lines), "#1a7f37" if keys_ok and mouse_ok else "#c62828")
        self.busy(False)

    # --- 段階2 ----------------------------------------------------------
    def stage2(self) -> None:
        self.busy(True)
        self._countdown(10)

    def _countdown(self, n: int) -> None:
        if n > 0:
            self.say(f"段階2：あと {n} 秒以内に、ゲーム（スターレイル）の画面をクリックして前面にしてください。\n"
                     "キャラが安全に前へ1秒歩ける場所で行ってください（そのあと1秒後ろに戻ります）。")
            self.root.after(1000, lambda: self._countdown(n - 1))
            return
        threading.Thread(target=self._stage2_work, daemon=True).start()

    def _stage2_work(self) -> None:
        fg = foreground_window_info() or {}
        exe = fg.get("exe")
        result = {"foreground_exe": exe, "foreground_elevated": fg.get("elevated"),
                  "foreground_access_denied": fg.get("access_denied"), "operator_elevated": self.elevated}
        title = fg.get("title") or ""
        is_game = (exe or "").lower() == GAME_EXE.lower() or (not exe and ("崩壊" in title or "Star Rail" in title))
        if not is_game:
            result["result"] = "game_not_foreground"
            _save({"stage2": result})
            self.root.after(0, lambda: self._stage2_end(
                f"前面がゲームではありませんでした（前面: {exe or fg.get('title') or '不明'}）。\n"
                "安全のため何も送りませんでした。もう一度「段階2」を押してください。", "#c62828"))
            return
        reason = uipi_block_reason(self.elevated, fg)
        if reason:
            result["result"] = "blocked_uipi"
            _save({"stage2": result})
            self.root.after(0, lambda: self._stage2_end(
                "ゲームは管理者権限で動いていますが、このツールは通常権限です。\n"
                "このままでは入力は Windows に捨てられます。input_check.bat から起動し直してください"
                "（自動で「管理者として実行」になります）。", "#c62828"))
            return
        try:
            import numpy as np

            from .capture import ScreenCapture

            cap = ScreenCapture(monitor_index=1)
            f0 = cap.grab().astype(np.int16)
            time.sleep(1.0)
            f1 = cap.grab().astype(np.int16)
            self.driver.key_down("w")
            time.sleep(1.0)
            self.driver.key_up("w")
            time.sleep(0.3)
            f2 = cap.grab().astype(np.int16)
            self.driver.key_down("s")
            time.sleep(1.0)
            self.driver.key_up("s")
            h, w = f0.shape[:2]
            sl = (slice(h // 4, h * 3 // 4), slice(w // 4, w * 3 // 4))  # 画面の真ん中（UI を避ける）
            idle = float(np.abs(f1[sl] - f0[sl]).mean())
            moved = float(np.abs(f2[sl] - f1[sl]).mean())
            ok = moved > idle * 2.0 + 3.0
            result.update({"result": "reached" if ok else "no_change", "idle_diff": round(idle, 2),
                           "after_w_diff": round(moved, 2)})
            _save({"stage2": result})
            if ok:
                text = (f"ゲームに入力が届きました！（W のあと画面が変化: {moved:.1f}／何もしないとき: {idle:.1f}）\n"
                        "→ 操作係は operator_start.bat（管理者として実行）で起動すれば動けます。")
                color = "#1a7f37"
            else:
                text = (f"W を押しても画面がほとんど変わりませんでした（{moved:.1f}／何もしないとき: {idle:.1f}）。\n"
                        "メニューや会話が開いていなかったか確認して、もう一度ためしてください。"
                        "それでもダメなら、この結果（out/input_check.json）を Muse に見せてください。")
                color = "#c62828"
            self.root.after(0, lambda: self._stage2_end(text, color))
        except Exception as exc:  # noqa: BLE001
            result["result"] = f"error: {exc}"
            _save({"stage2": result})
            self.root.after(0, lambda: self._stage2_end(f"エラー: {exc}", "#c62828"))

    def _stage2_end(self, text: str, color: str) -> None:
        self.say(text, color)
        self.busy(False)

    def run(self) -> None:
        self.root.mainloop()


def main() -> None:
    App().run()


if __name__ == "__main__":
    main()
