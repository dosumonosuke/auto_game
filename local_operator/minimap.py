"""ミニマップ解析（「目」の解釈側）。

想定している前提（実機で検証済みのものを含む）:
- ミニマップは画面上の固定矩形（config の minimap.region）に表示され、地図は回転しない
  （2026-11-28 実機確認: 回転するのは中央の矢印だけ）。
- プレイヤー矢印はミニマップ中央付近にあり、明るいシアン色で描かれる（実測 HSV は
  docs/CALIBRATION.md）。向きは矢印スプライトの先端（tip）の方向で読む。
  重心のずれで読む方式は実画像で約180度逆を示したため使わない。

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
        # --- 校正パラメータ群（既定値は 2026-11-28 実機実測のシアン矢印用） ---
        self._hsv_low = np.array(cfg.get("arrow_hsv_low", [90, 90, 190]), dtype=np.uint8)
        self._hsv_high = np.array(cfg.get("arrow_hsv_high", [104, 255, 255]), dtype=np.uint8)
        self._center_radius_ratio = float(cfg.get("center_radius_ratio", 0.38))
        self._min_arrow_pixels = int(cfg.get("min_arrow_pixels", 12))
        # ------------------------------------------------------------------
        self._prev_gray: Optional[np.ndarray] = None
        self._last_shift: float = 0.0

    # --- 向き推定 ---------------------------------------------------------
    def estimate_heading(self, minimap_bgr: np.ndarray) -> Optional[HeadingEstimate]:
        """公開窓口: センサー関数は絶対に例外を投げない（異常時は None）。"""
        try:
            return self._estimate_heading_impl(minimap_bgr)
        except Exception:  # noqa: BLE001 - 読み取り失敗は「不明」として扱うのが安全
            return None

    def _estimate_heading_impl(self, minimap_bgr: np.ndarray) -> Optional[HeadingEstimate]:
        """ミニマップ画像からプレイヤーの向きを推定する。検出できなければ None。

        方式（2026-11-28 実機スナップショットで検証して差し替え）:
        当初の「マスク重心の中央からのずれ」方式は、矢印が真北を向いた実画像で
        約180度（真逆）を示した。矢印スプライトは重心が底辺側に寄るためである。
        また「最も遠い頂点ペアを底辺とする」方式も、スプライトの尾びれが最長軸を
        ずらすため先端を取り違えた。現方式は矢印の底辺中央にある凹み（ノッチ）を
        使う:
          1. 最大の連結成分（＝矢印）の輪郭から凸包の欠損（convexity defect）を取る
          2. 最も深い欠損点をノッチ（底辺中央）とみなす
          3. ノッチから最も遠い凸包頂点を先端（tip）とし、重心から先端への
             ベクトルを向きとする
        実画像では真北で heading ≒ 10度、画像を90度ずつ回すと推定も90度ずつ
        ずれることを確認済み（docs/CALIBRATION.md）。
        """
        h, w = minimap_bgr.shape[:2]
        cx, cy = w / 2.0, h / 2.0
        radius = min(w, h) * self._center_radius_ratio

        hsv = cv2.cvtColor(minimap_bgr, cv2.COLOR_BGR2HSV)
        mask = cv2.inRange(hsv, self._hsv_low, self._hsv_high)

        # 中央の円内だけを見る（外周の地形やアイコンの誤検出を避ける）
        circle = np.zeros(mask.shape, dtype=np.uint8)
        cv2.circle(circle, (int(cx), int(cy)), int(radius), 255, -1)
        mask = cv2.bitwise_and(mask, circle)

        # 最大の連結成分だけを矢印とみなす（小さな誤検出を捨てる）
        num, labels, stats, cents = cv2.connectedComponentsWithStats(mask, connectivity=8)
        if num <= 1:
            return None
        idx = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        area = int(stats[idx, cv2.CC_STAT_AREA])
        if area < self._min_arrow_pixels:
            return None

        # 矢印の輪郭から、底辺中央の凹み（ノッチ）と先端を探す
        comp = np.where(labels == idx, 255, 0).astype(np.uint8)
        contours, _ = cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        if not contours:
            return None
        contour = max(contours, key=cv2.contourArea)
        tip = self._find_tip(contour)
        if tip is None:
            return None  # 凹みが浅い／輪郭が複雑で、底辺と先端の判別ができない

        # 重心から先端へのベクトル → 向き（画像座標: 北は -y。heading = atan2(dx, -dy)）
        cen_x, cen_y = float(cents[idx][0]), float(cents[idx][1])
        dx = float(tip[0] - cen_x)
        dy = float(tip[1] - cen_y)
        if abs(dx) < 1e-6 and abs(dy) < 1e-6:
            return None
        heading = (np.degrees(np.arctan2(dx, -dy)) + 360.0) % 360.0
        return HeadingEstimate(heading_deg=float(heading), arrow_pixels=area)

    def _find_tip(self, contour: np.ndarray) -> Optional[np.ndarray]:
        """輪郭から先端座標を返す。判別できなければ None（例外は外に出さない）。

        cv2.convexityDefects は、輪郭が自己交差するような複雑な形だと
        OpenCV の例外を投げる（2026-11-28 実機の回転テスト t3 で実際に発生、
        3000回のファズで約1.2%再現）。そのため:
        - 生の輪郭 → 単純化した輪郭（approxPolyDP）の順に試す
        - 各試行は try/except で守り、失敗したら次の単純化度へ進む
        """
        candidates = [contour]
        for eps in (1.5, 3.0):
            approx = cv2.approxPolyDP(contour, eps, True)
            if approx is not None and len(approx) >= 4:
                candidates.append(approx)
        for cand in candidates:
            try:
                hull_idx = cv2.convexHull(cand, returnPoints=False)
                if hull_idx is None or len(hull_idx) < 3:
                    continue
                defects = cv2.convexityDefects(cand, hull_idx)
                if defects is None:
                    continue
                d = defects.reshape(-1, 4)
                k = int(np.argmax(d[:, 3]))
                depth = float(d[k, 3]) / 256.0
                if depth < 3.0:
                    continue  # 凹みが浅い候補は捨てて次の単純化度へ
                notch = cand[d[k, 2]][0].astype(np.float64)
                hull = cv2.convexHull(cand).reshape(-1, 2).astype(np.float64)
                return hull[int(np.argmax(np.linalg.norm(hull - notch, axis=1)))]
            except cv2.error:
                continue  # 複雑すぎる輪郭は捨てて次の候補へ
        return None

    # --- 移動検知 ---------------------------------------------------------
    def update_movement(self, minimap_bgr: np.ndarray, now: Optional[float] = None) -> float:
        """約 movement_window 秒前のミニマップと比べた地図のずれ量（px）を返す。

        2026-11-30 実機: 連続2フレーム（0.1秒差）の比較では、1フレームのずれが小さすぎて
        雑音（四隅に映るゲーム画面・中央の矢印と視野の扇・点滅するアイコン）と区別できず、
        壁に向かって歩き続けても「進んでいる」と判定していた。
        → 円の内側のドーナツ部分（中央の矢印と、円の外の四隅を除く）だけを使い、
          約0.6秒前の画像と比べる。
        """
        import time as _time

        now = _time.monotonic() if now is None else now
        gray = cv2.cvtColor(minimap_bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
        h, w = gray.shape
        if getattr(self, "_ring_mask", None) is None or self._ring_mask.shape != gray.shape:
            m = np.zeros((h, w), np.float32)
            r = min(h, w) / 2.0
            cv2.circle(m, (w // 2, h // 2), int(r * 0.92), 1.0, -1)
            cv2.circle(m, (w // 2, h // 2), int(r * 0.30), 0.0, -1)
            self._ring_mask = m
            self._hann = cv2.createHanningWindow((w, h), cv2.CV_32F)
            self._history = []
        mean = float(gray[self._ring_mask > 0].mean()) if (self._ring_mask > 0).any() else 0.0
        masked = gray * self._ring_mask + mean * (1.0 - self._ring_mask)
        self._history.append((now, masked))
        window = float(getattr(self, "movement_window", 0.6))
        self._history = [(t, g) for (t, g) in self._history if now - t <= window * 3]
        ref = None
        for t, g in self._history:
            if now - t >= window:
                ref = g
        if ref is None:
            return self._last_shift if self._history and len(self._history) > 1 else 0.0
        shift, _response = cv2.phaseCorrelate(ref, masked, self._hann)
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
