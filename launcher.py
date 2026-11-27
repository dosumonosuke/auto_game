# -*- coding: utf-8 -*-
"""
自動化ランチャー v0.2
automations/ フォルダ内の自動化を一覧表示し、番号で選んで実行する。

使い方:
  python launcher.py                              一覧から対話で選ぶ
  python launcher.py --list                       一覧だけ表示
  python launcher.py --automation starrail_daily --dry-run
  python launcher.py --automation starrail_daily --run
  python launcher.py --automation starrail_daily --calibrate
  python launcher.py --validate-all               全自動化を検証
新しい自動化は automations/ にフォルダを追加するだけで一覧に出る
（generic_template フォルダのコピーが雛形）。
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
AUTO_DIR = ROOT / "automations"


def list_automations():
    items = []
    if not AUTO_DIR.exists():
        return items
    for d in sorted(AUTO_DIR.iterdir()):
        meta_file = d / "automation.json"
        if not d.is_dir() or not meta_file.exists():
            continue
        try:
            with meta_file.open("r", encoding="utf-8") as f:
                meta = json.load(f)
        except Exception as e:
            meta = {"id": d.name, "title": f"(automation.json が読めません: {e})", "status": "error"}
        meta["_dir"] = d
        items.append(meta)
    return items


def run_engine(meta, mode):
    """mode: validate / dry-run / run"""
    cmd = [sys.executable, str(ROOT / "engine.py"), "--dir", str(meta["_dir"])]
    if mode == "validate":
        cmd.append("--validate")
    elif mode == "dry-run":
        cmd.append("--dry-run")
    elif mode == "run":
        cmd.append("--run")
    print(f"\n>>> 実行: {meta.get('title', meta.get('id'))} [{mode}]")
    if meta.get("risk_note"):
        print(f">>> 注意: {meta['risk_note']}")
    return subprocess.call(cmd)


def run_calibrate(meta, point=None):
    cmd = [sys.executable, str(ROOT / "calibrate.py"), "--dir", str(meta["_dir"])]
    if point:
        cmd.append(point)
    return subprocess.call(cmd)


def pick(items):
    print("=== 自動化ランチャー ===")
    for i, m in enumerate(items, 1):
        status = {"ready": "利用可", "template": "雛形"}.get(m.get("status"), m.get("status", ""))
        print(f"{i}. {m.get('title', m.get('id'))}  [{status}]")
        print(f"   対象: {m.get('target', '')}")
        print(f"   {m.get('description', '')}")
    print("0. 終了")
    while True:
        s = input("番号を入力: ").strip()
        if s == "0":
            return None
        if s.isdigit() and 1 <= int(s) <= len(items):
            return items[int(s) - 1]
        print("一覧の番号を入力してください")


def pick_mode():
    print("\n何をしますか？")
    print("1. ドライラン（実際には操作しない）")
    print("2. 実実行")
    print("3. 座標の校正")
    print("4. 検証だけ")
    print("0. 戻る")
    table = {"1": "dry-run", "2": "run", "3": "calibrate", "4": "validate", "0": None}
    while True:
        s = input("番号を入力: ").strip()
        if s in table:
            return table[s]
        print("1〜4または0を入力してください")


def main():
    ap = argparse.ArgumentParser(description="自動化ランチャー v0.2")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--automation", help="自動化ID（フォルダ名）")
    ap.add_argument("--validate-all", action="store_true")
    ap.add_argument("--validate", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--calibrate", action="store_true")
    args = ap.parse_args()

    items = list_automations()
    if not items:
        print("automations/ に自動化がありません")
        return 1

    if args.list:
        for m in items:
            print(f"{m.get('id')}\t{m.get('title')}\t[{m.get('status')}] {m.get('target', '')}")
        return 0

    if args.validate_all:
        rc = 0
        for m in items:
            if run_engine(m, "validate") != 0:
                rc = 1
        return rc

    if args.automation:
        meta = next((m for m in items if m.get("id") == args.automation or m["_dir"].name == args.automation), None)
        if meta is None:
            print(f"自動化 '{args.automation}' が見つかりません。--list で確認してください")
            return 1
        if args.calibrate:
            return run_calibrate(meta)
        mode = "run" if args.run else "validate" if args.validate else "dry-run"
        return run_engine(meta, mode)

    # 対話モード
    while True:
        meta = pick(items)
        if meta is None:
            return 0
        while True:
            mode = pick_mode()
            if mode is None:
                break
            if mode == "retry":
                continue
            if mode == "calibrate":
                run_calibrate(meta)
            else:
                run_engine(meta, mode)
            break


if __name__ == "__main__":
    sys.exit(main())
