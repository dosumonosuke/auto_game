"""ミニマップ解析（「目」の解釈側）。

想定している前提（いずれも実機での校正が必須＝要校正）:
- ミニマップは画面上の固定矩形（config の minimap.region）に表示される。
- プレイヤー矢印はミニマップ中央付近にあり、明るい色（低彩度・高明度）で描かれる。
- 矢印ピクセルの重心が中央からずれる方向が、キャラクターの向きを表す。

heading の定義: 0=北（マップ上）, 90=東, 180=南, 270=西（時計回り、度数法）。

移動検知は、連続するミニマップ画像の位相相関（cv2.phaseCorrelate）で
画面内容のずれ量を見る。ずれが小さい状態が続けば「進んでいない」とみなす。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple

import cv2
import numpy as np


@dataclass
class HeadingEstimate:
    heading_deg: float  # 0=北, 時計回り
    arrow_pixels: int  # 検出に使えた矢印ピクセル数（信頼度の目安）


class MinimapAnalyzer:
    def __init__(self, config: dict) -> None:
        cfg = config.get("minimap", {})
        # --- 要校正パラメータ群（実機の表示に合わせて config で調整する） ---
        self._hsv_low = np.array(cfg.get("arrow_hsv_low", [0, 0, 200]), dtype=np.uint8)
        self._hsv_high = np.array(cfg.get("arrow_hsv_high", [179, 45, 255]), dtype=np.uint8)
        self._center_radius_ratio = float(cfg.get("center_radius_ratio", 0.38))
        self._min_arrow_pixels = int(cfg.get("min_arrow_pixels", 12))
        # ------------------------------------------------------------------
        self._prev_gray: Optional[np.ndarray] = None
        self._last_shift: float = 0.0

    # --- 向き推定 ---------------------------------------------------------
    def estimate_heading(self, minimap_bgr: np.ndarray) -> Optional[HeadingEstimate]:
        """ミニマップ画像からプレイヤーの向きを推定する。検出できなければ None。"""
        h, w = minimap_bgr.shape[:2]
        cx, cy = w / 2.0, h / 2.0
        radius = min(w, h) * self._center_radius_ratio

        hsv = cv2.cvtColor(minimap_bgr, cv2.COLOR_BGR2HSV)
        mask = cv2.inRange(hsv, self._hsv_low, self._hsv_high)

        # 中央の円内だけを見る（外周の地形やアイコンの誤検出を避ける）
        circle = np.zeros(mask.shape, dtype=np.uint8)
        cv2.circle(circle, (int(cx), int(cy)), int(radius), 255, -1)
        mask = cv2.bitwise_and(mask, circle)

        ys, xs = np.nonzero(mask)
        if len(xs) < self._min_arrow_pixels:
            return None

        # 矢印ピクセルの重心と中央との差分ベクトル → 向き
        dx = float(xs.mean() - cx)
        dy = float(ys.mean() - cy)
        if abs(dx) < 1e-6 and abs(dy) < 1e-6:
            return None
        # 画像座標: 北は -y 方向。heading = atan2(dx, -dy)
        heading = (np.degrees(np.arctan2(dx, -dy)) + 360.0) % 360.0
        return HeadingEstimate(heading_deg=float(heading), arrow_pixels=int(len(xs)))

    # --- 移動検知 ---------------------------------------------------------
    def update_movement(self, minimap_bgr: np.ndarray) -> float:
        """前フレームとの画面ずれ量（ピクセル相当）を返す。呼び出しごとに内部状態を更新する。"""
        gray = cv2.cvtColor(minimap_bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
        if self._prev_gray is None or self._prev_gray.shape != gray.shape:
            self._prev_gray = gray
            self._last_shift = 0.0
            return 0.0
        shift, _response = cv2.phaseCorrelate(self._prev_gray, gray)
        self._prev_gray = gray
        self._last_shift = float(np.hypot(shift[0], shift[1]))
        return self._last_shift

    @property
    def last_shift(self) -> float:
        return self._last_shift


def heading_error(target_deg: float, current_deg: float) -> float:
    """-180〜+180 に正規化した方位誤差（正 = 現在が目標より反時計回りにずれている目安）。

    符号とカメラ回転方向の対応は実機依存のため、walker 側の steering_sign で吸収する。
    """
    err = (target_deg - current_deg + 180.0) % 360.0 - 180.0
    return float(err)
