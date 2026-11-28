"""インタラクト検知（F キーのプロンプト）。

画面内の「F」プロンプト画像をテンプレートマッチングで探す。
テンプレート画像（config の interact.template_path）が無い場合は
例外にせず「検出不可」として None を返し、ログに残す（graceful no-op）。
テンプレートは実機でプロンプト表示中の画面から切り出して用意する（要校正）。
"""
from __future__ import annotations

import os
from typing import Callable, Optional, Tuple

import cv2
import numpy as np


class InteractDetector:
    def __init__(self, config: dict, event_cb: Optional[Callable[[str, str], None]] = None) -> None:
        cfg = config.get("interact", {})
        self._template_path = cfg.get("template_path", "local_operator/templates/f_prompt.png")
        self._threshold = float(cfg.get("threshold", 0.85))
        self._search_region = cfg.get("search_region")  # {left, top, width, height} or None=全画面
        self._event_cb = event_cb
        self._template: Optional[np.ndarray] = None
        self._template_loaded = False

    def _log(self, kind: str, detail: str) -> None:
        if self._event_cb:
            self._event_cb(kind, detail)

    def _load_template(self) -> Optional[np.ndarray]:
        if self._template_loaded:
            return self._template
        self._template_loaded = True
        if not os.path.exists(self._template_path):
            self._log(
                "interact",
                f"template not found: {self._template_path} (F検知は無効。実機で切り出して配置すること)",
            )
            return None
        img = cv2.imread(self._template_path, cv2.IMREAD_GRAYSCALE)
        if img is None:
            self._log("interact", f"template unreadable: {self._template_path}")
            return None
        self._template = img
        return self._template

    def find_prompt(self, frame_bgr: np.ndarray) -> Optional[Tuple[int, int, float]]:
        """F プロンプトの中心座標 (x, y) とスコアを返す。見つからなければ None。

        返り値の座標は、渡された frame 内の座標（探索領域を指定した場合は領域内座標）。
        """
        template = self._load_template()
        if template is None:
            return None

        target = frame_bgr
        offset_x = offset_y = 0
        if self._search_region:
            r = self._search_region
            offset_x, offset_y = int(r["left"]), int(r["top"])
            target = frame_bgr[
                offset_y : offset_y + int(r["height"]), offset_x : offset_x + int(r["width"])
            ]

        gray = cv2.cvtColor(target, cv2.COLOR_BGR2GRAY)
        if gray.shape[0] < template.shape[0] or gray.shape[1] < template.shape[1]:
            return None
        result = cv2.matchTemplate(gray, template, cv2.TM_CCOEFF_NORMED)
        _min_val, max_val, _min_loc, max_loc = cv2.minMaxLoc(result)
        if max_val < self._threshold:
            return None
        cx = offset_x + max_loc[0] + template.shape[1] // 2
        cy = offset_y + max_loc[1] + template.shape[0] // 2
        return (cx, cy, float(max_val))
