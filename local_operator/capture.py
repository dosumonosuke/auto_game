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


class ScreenCapture:
    """mss の薄いラッパ。モニタ全体／矩形領域の取得と PNG 保存を提供する。"""

    def __init__(self, monitor_index: int = 1) -> None:
        if mss is None:
            raise RuntimeError(
                "mss がインストールされていません。"
                "pip install -r requirements-local-operator.txt を実行してください。"
            )
        self._sct = mss.mss()
        self._monitor_index = monitor_index

    def grab(self, region: Optional[Dict[str, int]] = None) -> np.ndarray:
        """region 指定時はその矩形、未指定時はプライマリモニタ全体を BGR 配列で返す。"""
        if region:
            shot = self._sct.grab(region)
        else:
            shot = self._sct.grab(self._sct.monitors[self._monitor_index])
        frame = np.asarray(shot)  # BGRA
        return frame[:, :, :3].copy()  # アルファを落として BGR にする

    @staticmethod
    def save_png(frame_bgr: np.ndarray, path: str) -> None:
        """BGR 配列を PNG として保存する（頭脳側が目視確認するためのスナップショット用）。"""
        rgb = frame_bgr[:, :, ::-1]  # BGR -> RGB
        Image.fromarray(rgb).save(path)
