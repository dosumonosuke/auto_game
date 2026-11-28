"""ローカル操作係 かんたんランチャー（GUI）。

目的: コマンドプロンプトにコマンドを打たなくても、ボタンを押すだけで
「準備 → ドライラン起動 → 停止 → 状態確認」ができるようにする。

- 標準ライブラリ（tkinter）だけで動く。追加インストール不要。
- 起動方法: リポジトリ直下の operator_gui.bat をダブルクリックする。
- 安全策: この GUI からはドライラン起動しかしない。
  config.json が無い場合は config.example.json からコピーを作り、
  dry_run が true でない場合は起動を止めて知らせる。
  実入力への切り替えは Muse と確認してから手動で行う。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, scrolledtext

ROOT = Path(__file__).resolve().parent.parent  # リポジトリのルート
PKG = ROOT / "local_operator"
CONFIG = PKG / "config.json"
CONFIG_EXAMPLE = PKG / "config.example.json"
REQUIREMENTS = ROOT / "requirements-local-operator.txt"
STOP_FILE = PKG / "STOP"
STATUS_FILE = PKG / "out" / "status.json"
OUT_DIR = PKG / "out"


def read_config() -> dict | None:
    if not CONFIG.exists():
        return None
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, OSError):
        return None


class LauncherApp:
    def __init__(self, master: tk.Tk) -> None:
        self.master = master
        self.proc: subprocess.Popen | None = None
        master.title("ローカル操作係 かんたんランチャー")
        master.geometry("640x520")
        master.minsize(560, 440)

        head = tk.Label(
            master,
            text="ローカル操作係 かんたんランチャー",
            font=("", 14, "bold"),
        )
        head.pack(pady=(12, 2))
        tk.Label(
            master,
            text="上から順に 1 → 2 のボタンを押すだけで大丈夫です。\n"
            "この画面からは練習モード（ドライラン）でしか起動しません。ゲームは勝手に操作されません。",
            justify="center",
        ).pack(pady=(0, 10))

        btn_frame = tk.Frame(master)
        btn_frame.pack(fill="x", padx=16)
        self.btn_setup = tk.Button(
            btn_frame, text="1. かんたん準備（部品のインストール＋設定ファイル作成）",
            height=2, command=self.on_setup,
        )
        self.btn_setup.pack(fill="x", pady=3)
        self.btn_start = tk.Button(
            btn_frame, text="2. ドライランで起動する",
            height=2, command=self.on_start,
        )
        self.btn_start.pack(fill="x", pady=3)
        row = tk.Frame(btn_frame)
        row.pack(fill="x", pady=3)
        tk.Button(row, text="止める", height=2, command=self.on_stop).pack(
            side="left", expand=True, fill="x", padx=(0, 3)
        )
        tk.Button(row, text="状態を見る", height=2, command=self.on_status).pack(
            side="left", expand=True, fill="x", padx=3
        )
        tk.Button(row, text="結果フォルダを開く", height=2, command=self.on_open_out).pack(
            side="left", expand=True, fill="x", padx=(3, 0)
        )

        mon_frame = tk.LabelFrame(master, text="モニター（複数ある場合）")
        mon_frame.pack(fill="x", padx=16, pady=(8, 0))
        tk.Button(
            mon_frame, text="モニターを確認する（台数と画面の写真を保存）",
            command=self.on_monitor_check,
        ).pack(fill="x", padx=8, pady=(6, 3))
        sel_row = tk.Frame(mon_frame)
        sel_row.pack(fill="x", padx=8, pady=(0, 6))
        tk.Label(sel_row, text="ゲームが映っているモニター番号:").pack(side="left")
        cfg_now = read_config() or {}
        self.monitor_var = tk.StringVar(value=str(cfg_now.get("monitor_index", 1)))
        tk.Spinbox(sel_row, from_=1, to=8, width=4,
                   textvariable=self.monitor_var).pack(side="left", padx=4)
        tk.Button(sel_row, text="このモニターを使う（設定に保存）",
                  command=self.on_save_monitor).pack(side="left", padx=4)

        self.status_label = tk.Label(master, text="", fg="#555555")
        self.status_label.pack(pady=(8, 2))
        self.log = scrolledtext.ScrolledText(master, height=14, wrap="word")
        self.log.pack(fill="both", expand=True, padx=16, pady=(0, 12))
        self.refresh_status_label()
        self.log_line("準備ができたら「1. かんたん準備」を押してください。")
        self.log_line("Python が入っていない場合は、先に python.org から入れる必要があります（Muse が遠隔で対応中）。")
        master.protocol("WM_DELETE_WINDOW", self.on_close)

    # --- 表示 -------------------------------------------------------------
    def log_line(self, text: str) -> None:
        self.log.insert("end", text + "\n")
        self.log.see("end")

    def refresh_status_label(self) -> None:
        cfg = read_config()
        if cfg is None:
            state = "設定ファイル: まだありません（「1. かんたん準備」で自動で作られます）"
        else:
            mode = "ドライラン（練習）" if cfg.get("dry_run", True) else "実入力モード"
            state = f"設定ファイル: あり / 現在のモード: {mode}"
        running = " / 操作係: 起動中" if (self.proc and self.proc.poll() is None) else ""
        self.status_label.config(text=state + running)

    # --- 1. かんたん準備 ----------------------------------------------------
    def on_setup(self) -> None:
        self.btn_setup.config(state="disabled")
        threading.Thread(target=self._setup_worker, daemon=True).start()

    def _setup_worker(self) -> None:
        try:
            if not CONFIG.exists():
                if CONFIG_EXAMPLE.exists():
                    CONFIG.write_text(
                        CONFIG_EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8"
                    )
                    self._ui(self.log_line, "設定ファイル（config.json）を作りました。")
                else:
                    self._ui(self.log_line, "注意: config.example.json が見つかりませんでした。内蔵の既定値で起動します。")
            else:
                self._ui(self.log_line, "設定ファイルは既にあります。そのまま使います。")

            if REQUIREMENTS.exists():
                self._ui(self.log_line, "必要な部品をインストールしています。数分かかることがあります…")
                proc = subprocess.run(
                    [sys.executable, "-m", "pip", "install", "-r", str(REQUIREMENTS)],
                    cwd=str(ROOT), capture_output=True, text=True,
                )
                tail = (proc.stdout or "")[-1500:] + (proc.stderr or "")[-500:]
                for line in tail.splitlines():
                    self._ui(self.log_line, line)
                if proc.returncode == 0:
                    self._ui(self.log_line, "準備できました。次に「2. ドライランで起動する」を押してください。")
                else:
                    self._ui(self.log_line, "部品のインストールでエラーが出ました。上の文字をそのまま Muse に見せてください。")
            else:
                self._ui(self.log_line, "注意: requirements-local-operator.txt が見つかりませんでした。")
        finally:
            self._ui(self.btn_setup.config, state="normal")
            self._ui(self.refresh_status_label)

    # --- 2. 起動 ------------------------------------------------------------
    def on_start(self) -> None:
        if self.proc and self.proc.poll() is None:
            messagebox.showinfo("起動中です", "操作係はすでに起動しています。")
            return
        cfg = read_config()
        if cfg is not None and not cfg.get("dry_run", True):
            messagebox.showwarning(
                "実入力モードになっています",
                "設定が実入力モード（dry_run: false）になっています。\n"
                "この画面からは練習モードでしか起動しない決まりなので、起動を止めました。\n"
                "Muse と確認してから進めてください。",
            )
            return
        try:
            if STOP_FILE.exists():
                STOP_FILE.unlink()
        except OSError:
            pass
        cmd = [sys.executable, "-m", "local_operator.operator",
               "--config", "local_operator/config.json"]
        try:
            self.proc = subprocess.Popen(
                cmd, cwd=str(ROOT),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            )
        except OSError as exc:
            messagebox.showerror("起動できませんでした", str(exc))
            return
        self.log_line("ドライランで起動しました。画面を読むだけで、ゲームは操作しません。")
        self.log_line("止めるときは「止める」ボタンを押してください。")
        threading.Thread(target=self._pump_output, daemon=True).start()
        self.refresh_status_label()

    def _pump_output(self) -> None:
        if not self.proc or not self.proc.stdout:
            return
        for line in self.proc.stdout:
            self._ui(self.log_line, line.rstrip())
        self._ui(self.log_line, "操作係が終了しました。")
        self._ui(self.refresh_status_label)

    # --- 停止 ---------------------------------------------------------------
    def on_stop(self) -> None:
        try:
            OUT_DIR.mkdir(parents=True, exist_ok=True)
            STOP_FILE.touch()
            self.log_line("停止の合図（STOPファイル）を置きました。数秒で止まります。")
        except OSError as exc:
            self.log_line(f"停止の合図を置けませんでした: {exc}")

    # --- 状態確認 -------------------------------------------------------------
    def on_status(self) -> None:
        if not STATUS_FILE.exists():
            self.log_line("状態ファイルはまだありません。先にドライランで起動してください。")
            return
        try:
            data = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            self.log_line(f"状態ファイルを読めませんでした: {exc}")
            return
        self.log_line("--- 現在の状態 ---")
        self.log_line(f"状態: {data.get('state')} / ドライラン: {data.get('dry_run')} / 更新: {data.get('updated_at')}")
        events = data.get("events") or []
        for ev in events[-5:]:
            self.log_line(f"{ev.get('ts', '')} {ev.get('type', '')}: {ev.get('message', '')}")
        self.log_line("--------------------")
        self.refresh_status_label()

    # --- モニター -------------------------------------------------------------
    def on_monitor_check(self) -> None:
        threading.Thread(target=self._monitor_check_worker, daemon=True).start()

    def _monitor_check_worker(self) -> None:
        self._ui(self.log_line, "モニターを確認しています…")
        proc = subprocess.run(
            [sys.executable, "-m", "local_operator.monitor_check"],
            cwd=str(ROOT), capture_output=True, text=True,
        )
        for line in ((proc.stdout or "") + (proc.stderr or "")).splitlines():
            self._ui(self.log_line, line)
        self._ui(self.log_line, "写真は「結果フォルダを開く」→ monitor_check フォルダの中にあります。")
        self._ui(self.log_line, "ゲームが映っている写真の番号を、下の欄に入れて「このモニターを使う」を押してください。")

    def on_save_monitor(self) -> None:
        try:
            idx = int(self.monitor_var.get())
        except ValueError:
            messagebox.showwarning("数字を入れてください", "モニター番号は数字で入れてください。")
            return
        if idx < 1:
            messagebox.showwarning("番号が違います", "モニター番号は 1 からです（0 は全部合わせた画面なので使えません）。")
            return
        cfg = read_config()
        if cfg is None:
            if CONFIG_EXAMPLE.exists():
                cfg = json.loads(CONFIG_EXAMPLE.read_text(encoding="utf-8"))
            else:
                cfg = {}
        cfg["monitor_index"] = idx
        try:
            CONFIG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            messagebox.showerror("保存できませんでした", str(exc))
            return
        self.log_line(f"モニター{idx} を使うように設定を保存しました。次回の起動から有効です。")
        self.refresh_status_label()

    def on_open_out(self) -> None:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(OUT_DIR)  # noqa: S606 - Windows 専用の通常操作
        except (OSError, AttributeError):
            self.log_line(f"フォルダの場所: {OUT_DIR}")

    # --- その他 ---------------------------------------------------------------
    def _ui(self, fn, *args, **kwargs) -> None:
        self.master.after(0, lambda: fn(*args, **kwargs))

    def on_close(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                STOP_FILE.touch()
            except OSError:
                pass
            try:
                # STOP で止めたうえで、子プロセス自体も終わらせる（残留防止）
                self.proc.terminate()
            except OSError:
                pass
        self.master.destroy()


def main() -> None:
    root = tk.Tk()
    LauncherApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
