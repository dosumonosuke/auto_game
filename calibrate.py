# -*- coding: utf-8 -*-
"""
座標校正ツール
指定した自動化フォルダの points.json について、画面上でマウスを合わせた位置を Enter で記録する。
使い方:
  python calibrate.py                                  スターレイル用（既定）
  python calibrate.py --dir automations/zenless_daily  対象の自動化を指定
  python calibrate.py --dir automations/starrail_daily menu_mail  1ポイントだけ
前提: 対象ソフトを実際に使う解像度・全画面で開いた状態で行うこと。
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main():
    ap = argparse.ArgumentParser(description="座標校正ツール")
    ap.add_argument("--dir", default="automations/starrail_daily", help="自動化フォルダ")
    ap.add_argument("point", nargs="?", help="校正するポイント名（省略時は全部）")
    args = ap.parse_args()

    import pyautogui

    d = Path(args.dir)
    folder = d if d.is_absolute() else (ROOT / d)
    points_path = folder / "points.json"
    if not points_path.exists():
        print(f"points.json が見つかりません: {points_path}")
        return 1
    with points_path.open("r", encoding="utf-8") as f:
        points = json.load(f)

    targets = [k for k in points.keys() if not k.startswith("_")]
    if args.point:
        if args.point not in points:
            print(f"ポイント '{args.point}' は points.json にありません")
            return 1
        targets = [args.point]

    w, h = pyautogui.size()
    print(f"対象フォルダ: {folder}")
    print(f"画面サイズ: {w}x{h}")
    print("各ポイントの説明を読んで、画面の該当位置にマウスを合わせて Enter を押してください。")
    print("やめるときは Ctrl+C。")
    for name in targets:
        pt = points[name]
        desc = pt.get("desc", "")
        try:
            input(f"\n[{name}] {desc} -> マウスを合わせて Enter: ")
        except KeyboardInterrupt:
            print("\n中断しました（ここまでの校正は保存します）")
            break
        x, y = pyautogui.position()
        pt["x"] = round(x / w, 4)
        pt["y"] = round(y / h, 4)
        pt["calibrated"] = True
        print(f"  記録: ({x}, {y}) -> ({pt['x']}, {pt['y']})")

    with points_path.open("w", encoding="utf-8") as f:
        json.dump(points, f, ensure_ascii=False, indent=2, sort_keys=True)
    print("\npoints.json を更新しました")
    return 0


if __name__ == "__main__":
    sys.exit(main())
