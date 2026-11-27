# -*- coding: utf-8 -*-
"""
自動化セレクター（GUI版）
automations/ の自動化を一覧表示し、選んでドライラン／実実行／校正を起動する。
Windows標準の tkinter のみ使用（追加インストール不要）。
実行は別ウィンドウのコマンドプロンプトで engine.py を開くため、ログがそのまま見える。
"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from launcher import list_automations  # noqa: E402


def spawn(args):
    if sys.platform.startswith("win"):
        subprocess.Popen(["cmd", "/k"] + args, creationflags=subprocess.CREATE_NEW_CONSOLE)
    else:
        subprocess.Popen(args)


def main():
    import tkinter as tk
    from tkinter import messagebox

    items = list_automations()
    root = tk.Tk()
    root.title("自動化セレクター")
    root.geometry("560x380")

    tk.Label(root, text="自動化を選んでください", font=("", 13, "bold")).pack(pady=8)

    lb = tk.Listbox(root, width=80, height=10)
    for m in items:
        status = {"ready": "利用可", "template": "雛形"}.get(m.get("status"), m.get("status", ""))
        lb.insert(tk.END, f"{m.get('title', m.get('id'))}  [{status}]  - {m.get('target', '')}")
    lb.pack(padx=10, fill="x")
    if items:
        lb.selection_set(0)

    desc = tk.Label(root, text="", wraplength=520, justify="left")
    desc.pack(padx=10, pady=6, fill="x")

    def on_select(_evt=None):
        sel = lb.curselection()
        if sel:
            m = items[sel[0]]
            text = m.get("description", "")
            if m.get("risk_note"):
                text += "\n注意: " + m["risk_note"]
            desc.config(text=text)

    lb.bind("<<ListboxSelect>>", on_select)
    on_select()

    def selected():
        sel = lb.curselection()
        if not sel:
            messagebox.showinfo("自動化セレクター", "先に一覧から選んでください")
            return None
        return items[sel[0]]

    def do(mode):
        m = selected()
        if m is None:
            return
        if mode == "calibrate":
            spawn([sys.executable, str(ROOT / "calibrate.py"), "--dir", str(m["_dir"])])
        else:
            flag = {"dry-run": "--dry-run", "run": "--run", "validate": "--validate"}[mode]
            if mode == "run" and not messagebox.askokcancel(
                "確認", f"「{m.get('title')}」を実実行します。\n対象ソフトが開いている状態で、最初は画面を見ながら実行してください。"
            ):
                return
            spawn([sys.executable, str(ROOT / "engine.py"), "--dir", str(m["_dir"]), flag])

    btns = tk.Frame(root)
    btns.pack(pady=10)
    tk.Button(btns, text="ドライラン", width=14, command=lambda: do("dry-run")).pack(side="left", padx=4)
    tk.Button(btns, text="実実行", width=14, command=lambda: do("run")).pack(side="left", padx=4)
    tk.Button(btns, text="座標の校正", width=14, command=lambda: do("calibrate")).pack(side="left", padx=4)
    tk.Button(btns, text="検証", width=14, command=lambda: do("validate")).pack(side="left", padx=4)

    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
