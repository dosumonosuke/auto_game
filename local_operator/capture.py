"""画面キャプチャ（「目」の入力側）。

mss を使って画面を高速に取得する。region は
{"left": int, "top": int, "width": int, "height": int} の dict で指定する。
返り値は OpenCV でそのまま扱える BGR の numpy 配列。
"""
from __future__ import annotations

from typing import Dict, Optional

import numpy as np
from PIL import Image

try:
    import mss
except ImportError:  # 依存未導入でも import 自体は通し、生成時に明示エラーにする
    mss = None  # type: ignore[assignment]


def list_monitors() -> list:
    """接続中のモニター一覧を返す（マルチモニター対応）。

    各要素は {"index", "left", "top", "width", "height"}。
    index 0 は全モニターを合わせた仮想画面、1 以降が物理モニター。
    mss が無い場合は空リストを返す。
    """
    if mss is None:
        return []
    with mss.mss() as sct:
        return [
            {
                "index": i,
                "left": int(m["left"]),
                "top": int(m["top"]),
                "width": int(m["width"]),
                "height": int(m["height"]),
            }
            for i, m in enumerate(sct.monitors)
        ]


class ScreenCapture:
    """mss の薄いラッパ。モニタ全体／矩形領域の取得と PNG 保存を提供する。"""

    def __init__(self, monitor_index: int = 1) -> None:
        if mss is None:
            raise RuntimeError(
                "mss がインストールされていません。"
                "pip install -r requirements-local-operator.txt を実行してください。"
            )
        self._sct = mss.mss()
        # 範囲外の番号が指定されたら最初の物理モニター（1）に落とす
        last = len(self._sct.monitors) - 1
        if monitor_index < 0 or monitor_index > last:
            print(f"[capture] monitor_index={monitor_index} は範囲外のため 1 を使います")
            monitor_index = 1
        self._monitor_index = monitor_index

    def monitor_info(self) -> dict:
        """現在使っているモニターの番号と大きさを返す。"""
        m = self._sct.monitors[self._monitor_index]
        return {
            "index": self._monitor_index,
            "left": int(m["left"]),
            "top": int(m["top"]),
            "width": int(m["width"]),
            "height": int(m["height"]),
            "monitor_count": len(self._sct.monitors) - 1,
        }

    def grab(self, region: Optional[Dict[str, int]] = None) -> np.ndarray:
        """region 指定時はその矩形、未指定時は選択中モニタ全体を BGR 配列で返す。

        region の left/top は「選択中モニターの左上を原点」とした相対座標。
        マルチモニターでも、ゲームがあるモニターを選べば設定値をそのまま使える
        ように、内部でモニターの絶対位置ぶんずらして取得する。
        """
        if region:
            mon = self._sct.monitors[self._monitor_index]
            absolute = {
                "left": int(mon["left"]) + int(region["left"]),
                "top": int(mon["top"]) + int(region["top"]),
                "width": int(region["width"]),
                "height": int(region["height"]),
            }
            shot = self._sct.grab(absolute)
        else:
            shot = self._sct.grab(self._sct.monitors[self._monitor_index])
        frame = np.asarray(shot)  # BGRA
        return frame[:, :, :3].copy()  # アルファを落として BGR にする

    @staticmethod
    def save_png(frame_bgr: np.ndarray, path: str) -> None:
        """BGR 配列を PNG として保存する（頭脳側が目視確認するためのスナップショット用）。"""
        rgb = frame_bgr[:, :, ::-1]  # BGR -> RGB
        Image.fromarray(rgb).save(path)
