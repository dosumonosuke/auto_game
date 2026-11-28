"""モニター確認ツール（マルチモニター対応）。

PC につながっているモニターを一覧し、モニターごとのスクリーンショットを
`local_operator/out/monitor_check/` に保存する。
「ゲームがどのモニターに映っているか」を目で見て選ぶための道具。

使い方（リポジトリのルートから）:
    python -m local_operator.monitor_check

出力:
- out/monitor_check/monitors.json … モニター一覧（番号・位置・大きさ）
- out/monitor_check/monitor_<番号>.png … モニターごとの画面

番号（monitor_index）はそのまま config.json の "monitor_index" に書く値。
1 が最初のモニター、2 以降が追加モニター。0 は「全部のモニターを合わせた
仮想画面」なので、操作係には使わない（ミニマップの位置がずれるため）。
"""
from __future__ import annotations

import json
import os
from datetime import datetime

from .capture import ScreenCapture, list_monitors

OUT_DIR = os.path.join("local_operator", "out", "monitor_check")


def main() -> None:
    monitors = list_monitors()
    if not monitors:
        print("[monitor_check] mss が使えません。先に「かんたん準備」で部品をインストールしてください。")
        return
    os.makedirs(OUT_DIR, exist_ok=True)

    physical = [m for m in monitors if m["index"] >= 1]
    print(f"[monitor_check] モニターは {len(physical)} 台つながっています。")
    results = []
    for mon in physical:
        idx = mon["index"]
        info = {k: mon[k] for k in ("index", "left", "top", "width", "height")}
        try:
            cap = ScreenCapture(monitor_index=idx)
            frame = cap.grab()
            name = f"monitor_{idx}.png"
            ScreenCapture.save_png(frame, os.path.join(OUT_DIR, name))
            info["snapshot"] = name
            print(f"  モニター{idx}: {mon['width']}x{mon['height']} "
                  f"（位置 left={mon['left']}, top={mon['top']}）-> {name}")
        except Exception as exc:  # noqa: BLE001
            info["error"] = str(exc)
            print(f"  モニター{idx}: 撮影に失敗しました: {exc}")
        results.append(info)

    meta = {"checked_at": datetime.now().isoformat(timespec="seconds"), "monitors": results}
    with open(os.path.join(OUT_DIR, "monitors.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    print("[monitor_check] ゲームが映っているモニターの番号を config.json の "
          "\"monitor_index\" に書いてください（GUI のボタンでも変更できます）。")


if __name__ == "__main__":
    main()
