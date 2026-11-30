"""クエスト自動ナビ（v0.4）。

「V で地図を開く → 自分の位置・目的地・通れる道を地図画像から読む → 最短ルートを計算 →
地図を閉じて次の曲がり角まで歩く」をくり返して、クエストの目的地まで自動で向かう。

2026-11-30 実機で分かったこと（手動ナビの反省）:
- 目的地にまっすぐ向かうと、手すり・机・段差にぶつかる → 地図の「通れる道（黒い部分）」の上で
  経路を探し、曲がり角を中継点にして進む。
- V の地図は「クエストの説明」付きで開き、Esc 1回目で説明が閉じ、2回目で地図が閉じる。
  地図が閉じたかは「ミニマップの矢印が読めるか」で確かめる（フィールドで余計に Esc を押すと
  スマホメニューが開くため、押す前に毎回確かめる）。

地図画像の読み取り（1920x1080、2026-11-30 実機の地図で調整）:
- 通れる道 = 地図の濃い黒（灰色の明るさ < 70）
- 自分 = シアンの矢印（ミニマップの矢印と同じ色）
- 目的地 = 金色のクエストアイコン
"""
from __future__ import annotations

import heapq
import math
import time
from typing import Callable, List, Optional, Tuple

import cv2
import numpy as np

ShouldStop = Callable[[], bool]
EventCallback = Callable[[str, str], None]

# 地図として読む範囲（右のクエスト説明・左下の階層ボタン・下のズームバーを除く）
MAP_ROI = (100, 110, 1410, 940)  # x0, y0, x1, y1
GRID = 4  # 経路探索は 4px 単位の格子で行う
# 地図の左下の階ボタン（2026-11-30 実機「ヘルタ 収容部分」、1920x1080）。階の数は場所によって変わる
MAP_FLOOR_BUTTONS = {"2F": (64, 792), "1F": (64, 878), "B1F": (64, 964)}


def _largest_blob(mask: np.ndarray, min_area: int = 20) -> Optional[Tuple[float, float, int]]:
    num, labels, stats, cents = cv2.connectedComponentsWithStats(mask, connectivity=8)
    if num <= 1:
        return None
    idx = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    area = int(stats[idx, cv2.CC_STAT_AREA])
    if area < min_area:
        return None
    return float(cents[idx][0]), float(cents[idx][1]), area


class MapReading:
    def __init__(self, player, target, walkable, player_heading):
        self.player = player  # (x, y) 画面座標
        self.target = target  # (x, y) 画面座標 or None
        self.walkable = walkable  # ROI 内の bool 配列
        self.player_heading = player_heading


# 地図上の自分の矢印（2026-11-30 実測: 色相≒95・彩度≒236）。
# 目的地の横の青いワープ地点アイコン（色相≒103・彩度≒192）と区別するため、ミニマップより狭い範囲にする
MAP_ARROW_LOW = (88, 215, 180)
MAP_ARROW_HIGH = (99, 255, 255)


def find_elevator_icon(frame_bgr: np.ndarray, avoid: Optional[Tuple[float, float]] = None) -> Optional[Tuple[float, float]]:
    """地図のエレベーターのアイコン（くすんだ金色の「E→」）の中心（画面座標）。無ければ None。

    2026-11-30 実機: クエスト「最上層へ行ってエレベーターに乗り…」で、目的地は別の階にあり、
    今の階の地図の道ではたどり着けなかった。階の移動には地図の真ん中のエレベーターを使う。
    エレベーターのアイコンは 色相≒18・彩度≒85（クエストの金色は彩度 120 以上）で見分ける。
    """
    x0, y0, x1, y1 = MAP_ROI
    hsv = cv2.cvtColor(frame_bgr[y0:y1, x0:x1], cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, np.array((14, 60, 140), np.uint8), np.array((24, 115, 240), np.uint8))
    num, _l, stats, cents = cv2.connectedComponentsWithStats(mask, connectivity=8)
    best = None
    for i in range(1, num):
        area = int(stats[i, cv2.CC_STAT_AREA])
        cx, cy = float(cents[i][0]) + x0, float(cents[i][1]) + y0
        if area < 60 or (cx < 340 and cy < 200):  # 左上の宝箱カウンターは除く
            continue
        if avoid is not None and math.hypot(cx - avoid[0], cy - avoid[1]) < 40:
            continue
        if best is None or area > best[0]:
            best = (area, cx, cy)
    return (best[1], best[2]) if best else None


def parse_map(frame_bgr: np.ndarray, arrow_hsv_low=MAP_ARROW_LOW, arrow_hsv_high=MAP_ARROW_HIGH,
              target_kind: str = "quest") -> Optional[MapReading]:
    """地図画面から自分・目的地・通れる道を読む。地図画面でなければ None。
    target_kind="elevator" のときは、クエストの目的地の代わりにエレベーターのアイコンを目的地にする。"""
    try:
        x0, y0, x1, y1 = MAP_ROI
        roi = frame_bgr[y0:y1, x0:x1]
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        # 地図画面らしさ: 明るい灰色の背景が大半
        if float((gray > 170).mean()) < 0.35:
            return None
        arrow = cv2.inRange(hsv, np.array(arrow_hsv_low, np.uint8), np.array(arrow_hsv_high, np.uint8))
        pb = _largest_blob(arrow, 15)
        if pb is None:
            return None
        player = (pb[0] + x0, pb[1] + y0)
        # 金色（クエストアイコン）: 色相 15〜35、彩度・明るさ高め
        gold = cv2.inRange(hsv, np.array((12, 120, 150), np.uint8), np.array((35, 255, 255), np.uint8))
        tb = _largest_blob(gold, 40)
        target = (tb[0] + x0, tb[1] + y0) if tb else None
        if target_kind == "elevator":
            target = find_elevator_icon(frame_bgr, avoid=target)
        elif target_kind.startswith("point:"):
            # "point:640,655" = 地図画面の決まった場所（中継点）を目的地にする（階段の入口など）
            try:
                px, py = (float(v) for v in target_kind[6:].split(","))
                target = (px, py)
            except ValueError:
                target = None
        elif target_kind.startswith("qrel:"):
            # "qrel:45,-125" = クエストの目的地から (dx,dy) ずれた所。地図は開くたびに自分が真ん中に
            # 来るよう動くので、動かない目印（クエストの金色）からの位置で中継点を指す
            try:
                dx, dy = (float(v) for v in target_kind[5:].split(","))
                target = (target[0] + dx, target[1] + dy) if target else None
            except ValueError:
                target = None
        walk = gray < 70
        walk = cv2.morphologyEx(walk.astype(np.uint8), cv2.MORPH_OPEN, np.ones((3, 3), np.uint8)) > 0
        return MapReading(player, target, walk, None)
    except Exception:  # noqa: BLE001
        return None


def plan_path(reading: MapReading, blocked: Optional[List[Tuple[float, float]]] = None) -> Optional[List[Tuple[float, float]]]:
    """自分 → 目的地の経路（画面座標の中継点リスト）。見つからなければ None。"""
    if reading.target is None:
        return None
    x0, y0, _, _ = MAP_ROI
    walk = reading.walkable
    h, w = walk.shape
    gh, gw = h // GRID, w // GRID
    # 格子のセルの過半数が黒なら通れる。さらに壁から少し離れたところを好むよう、距離でコストを足す
    cells = walk[: gh * GRID, : gw * GRID].reshape(gh, GRID, gw, GRID).mean(axis=(1, 3)) > 0.5
    for (bx, by) in blocked or []:
        cx, cy = int((bx - x0) / GRID), int((by - y0) / GRID)
        cv2.circle(cells.view(np.uint8), (cx, cy), 2, 0, -1)
    dist = cv2.distanceTransform(cells.astype(np.uint8), cv2.DIST_L2, 3)
    # 自分の矢印・視野の扇が黒い道に重なって、そこだけ小さな「島」に見えることがある（2026-11-30 実機）。
    # → いちばん大きくつながった道の上に、自分と目的地を寄せる
    #    → 小さすぎるかたまりは無視して自分を寄せ、目的地は「自分と同じかたまり」の中で一番近い所に寄せる
    num, labels, stats, _ = cv2.connectedComponentsWithStats(cells.astype(np.uint8), connectivity=8)
    big = np.zeros_like(cells)
    for i in range(1, num):
        if stats[i, cv2.CC_STAT_AREA] >= 40:
            big |= labels == i

    def snap(pt, mask):
        cx, cy = int((pt[0] - x0) / GRID), int((pt[1] - y0) / GRID)
        ys, xs = np.nonzero(mask)
        if len(xs) == 0:
            return None
        k = int(np.argmin((xs - cx) ** 2 + (ys - cy) ** 2))
        return int(xs[k]), int(ys[k])

    s = snap(reading.player, big if big.any() else cells)
    g = snap(reading.target, labels == labels[s[1], s[0]]) if s is not None else None
    if s is None or g is None:
        return None
    # A*（8方向）。壁ぎわはコスト高め
    INF = 1e18
    cost = np.full((gh, gw), INF)
    prev = -np.ones((gh, gw, 2), np.int32)
    cost[s[1], s[0]] = 0.0
    pq = [(0.0, s[0], s[1])]
    steps = [(1, 0, 1.0), (-1, 0, 1.0), (0, 1, 1.0), (0, -1, 1.0), (1, 1, 1.414), (1, -1, 1.414), (-1, 1, 1.414), (-1, -1, 1.414)]
    while pq:
        c, x, y = heapq.heappop(pq)
        if (x, y) == g:
            break
        if c > cost[y, x]:
            continue
        for dx, dy, sc in steps:
            nx, ny = x + dx, y + dy
            if 0 <= nx < gw and 0 <= ny < gh and cells[ny, nx]:
                wall = 1.0 + 2.0 / max(1.0, float(dist[ny, nx]))
                nc = c + sc * wall
                if nc < cost[ny, nx]:
                    cost[ny, nx] = nc
                    prev[ny, nx] = (x, y)
                    h_ = math.hypot(g[0] - nx, g[1] - ny)
                    heapq.heappush(pq, (nc + h_ * 0.0, nx, ny))
    if cost[g[1], g[0]] >= INF:
        return None
    path = []
    cur = g
    while cur != s:
        path.append(cur)
        px, py = prev[cur[1], cur[0]]
        cur = (int(px), int(py))
    path.append(s)
    path.reverse()
    pts = np.array(path, np.int32).reshape(-1, 1, 2)
    simple = cv2.approxPolyDP(pts, 2.0, False).reshape(-1, 2)
    return [(float(px * GRID + GRID / 2 + x0), float(py * GRID + GRID / 2 + y0)) for px, py in simple]


def bearing(a: Tuple[float, float], b: Tuple[float, float]) -> float:
    """地図上で a → b の方位（0=北=上, 時計回り）"""
    return (math.degrees(math.atan2(b[0] - a[0], -(b[1] - a[1]))) + 360.0) % 360.0


class Navigator:
    def __init__(self, capture, analyzer, driver, walker, config: dict, event_cb: Optional[EventCallback] = None):
        self._capture = capture
        self._analyzer = analyzer
        self._driver = driver
        self._walker = walker
        ncfg = config.get("navigator", {})
        # 地図のキー。2026-11-30 実機: V（クエスト案内）は目的地の近くでは地図が開かないことがあった。
        # M（地図）はどこでも開き、クエストの目的地も表示されるので M を使う
        self._map_key = str(ncfg.get("map_key", "m"))
        self._speed = float(ncfg.get("speed_px_per_sec", 12.0))  # 地図上の歩く速さ（実測で更新）
        self._arrive_px = float(ncfg.get("arrive_px", 14.0))
        self._max_leg_sec = float(ncfg.get("max_leg_sec", 4.0))
        self._lookahead_px = float(ncfg.get("lookahead_px", 18.0))
        self._event_cb = event_cb
        mcfg = config.get("minimap", {})
        self._arrow_low = tuple(mcfg.get("arrow_hsv_low", [90, 90, 190]))
        self._arrow_high = tuple(mcfg.get("arrow_hsv_high", [104, 255, 255]))
        self.last_frame = None
        self._out_dir = config.get("out_dir")

    def _log(self, kind: str, detail: str) -> None:
        if self._event_cb:
            self._event_cb(kind, detail)

    # --- 地図の開け閉め ----------------------------------------------------
    def _in_field(self) -> bool:
        frame = self._walker._minimap_frame()
        return frame is not None and self._analyzer.estimate_heading(frame) is not None

    def open_map(self, target_kind: str = "quest") -> Optional[MapReading]:
        # V は「開く／閉じる」の切りかえなので、押したあとは読めるまで何度か見直す（押し直しは最後の手段）
        for _ in range(2):
            if not self._in_field():
                # すでに地図などが開いている → まず閉じてから
                self.close_map()
            self._driver.press(self._map_key)
            deadline = time.monotonic() + 3.0
            time.sleep(0.9)
            while time.monotonic() < deadline:
                frame = self._capture.grab()
                self.last_frame = frame
                reading = parse_map(frame, target_kind=target_kind)
                if reading is not None:
                    return reading
                time.sleep(0.4)
        return None

    def close_map(self) -> bool:
        for _ in range(3):
            if self._in_field():
                return True
            self._driver.press("esc")
            time.sleep(0.9)
        return self._in_field()

    # --- 本体 --------------------------------------------------------------
    def navigate(self, max_legs: int = 12, should_stop: Optional[ShouldStop] = None,
                 target_kind: str = "quest") -> dict:
        self._log("skill", f"navigate start max_legs={max_legs} target={target_kind}")
        blocked: List[Tuple[float, float]] = []
        last_pos = None
        prev_gray = None
        hann = None
        offset = (0.0, 0.0)  # 世界座標 → 今の地図の画面座標 へのずれ
        stuck_count = 0
        legs = 0
        result = "max_legs"
        trace = []
        while legs < max_legs:
            if should_stop and should_stop():
                result = "stopped"
                break
            reading = self.open_map(target_kind)
            if reading is None:
                result = "map_unreadable"
                break
            pos = reading.player
            if reading.target is None:
                result = "no_target"  # クエストが進んで目的地が変わった・消えた可能性
                break
            dist = math.hypot(reading.target[0] - pos[0], reading.target[1] - pos[1])
            # 2026-11-30 実機: M の地図は開くたびに自分を中心近くに寄せて表示する（地図そのものがずれる）。
            # → 前回の地図との「地図のずれ」を画像の位置合わせで求めて、全部「最初の地図の座標（世界座標）」で扱う
            x0, y0, x1, y1 = MAP_ROI
            gray = cv2.cvtColor(self.last_frame[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY).astype(np.float32)
            if prev_gray is not None:
                (sdx, sdy), _resp = cv2.phaseCorrelate(prev_gray, gray, hann)
                offset = (offset[0] + sdx, offset[1] + sdy)
            else:
                hann = cv2.createHanningWindow((gray.shape[1], gray.shape[0]), cv2.CV_32F)
            prev_gray = gray
            screen_pos = pos
            pos = (pos[0] - offset[0], pos[1] - offset[1])  # 世界座標
            if last_pos is not None:
                moved = math.hypot(pos[0] - last_pos[0], pos[1] - last_pos[1])
                # 狙った方向にどれだけ進めたか（2026-11-30 実機: 部屋の中の机・手すりは地図に描かれておらず、
                # ぶつかって左右に流されるだけで目的の方向に進めない、をくり返した）
                ax, ay = self._last_aim[0] - last_pos[0], self._last_aim[1] - last_pos[1]
                an = math.hypot(ax, ay) or 1.0
                progress = ((pos[0] - last_pos[0]) * ax + (pos[1] - last_pos[1]) * ay) / an
                if moved < 3.0 or progress < 0.3 * min(self._last_expected, 25.0):
                    stuck_count += 1
                    blocked.append(self._last_aim)  # 進めなかった方向の少し先を通行止めにして別ルートを探す
                    trace.append(f"blocked at ({self._last_aim[0]:.0f},{self._last_aim[1]:.0f}) progress={progress:.0f}")
                else:
                    stuck_count = 0
                    if self._last_walk_sec > 0.5:
                        measured = moved / self._last_walk_sec
                        self._speed = 0.6 * self._speed + 0.4 * max(4.0, min(40.0, measured))
            trace.append(f"leg{legs} pos=({pos[0]:.0f},{pos[1]:.0f}) dist={dist:.0f} speed={self._speed:.1f}")
            if dist <= self._arrive_px:
                result = "arrived"
                break
            if stuck_count >= 4:
                result = "stuck"
                break
            blocked_screen = [(b[0] + offset[0], b[1] + offset[1]) for b in blocked]
            path = plan_path(reading, blocked_screen)
            if not path:
                # 2026-11-30 実機: 地図が開ききる途中の画像だと道が読めないことがあった → 少し待って読み直す
                time.sleep(0.8)
                frame = self._capture.grab()
                again = parse_map(frame, target_kind=target_kind)
                if again is not None:
                    self.last_frame = frame
                    reading = again
                    path = plan_path(reading, blocked_screen)
            self._save_debug(reading, path)
            if not path or len(path) < 2:
                result = "no_path"
                break
            # 目的地のアイコンは通れない所（エレベーターの中など）にあることがある →
            # 「目的地に一番近い通れる場所」まで、残りがわずかなら到着とみなす
            remaining = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(path, path[1:]))
            if remaining <= self._arrive_px:
                result = "arrived"
                break
            # 自分から lookahead 以上離れた最初の中継点を目標にする（経路は今の地図の画面座標）
            sp = screen_pos
            aim = path[-1]
            for p in path[1:]:
                if math.hypot(p[0] - sp[0], p[1] - sp[1]) >= self._lookahead_px:
                    aim = p
                    break
            leg_dist = math.hypot(aim[0] - sp[0], aim[1] - sp[1])
            heading = bearing(sp, aim)
            walk_sec = max(0.4, min(self._max_leg_sec, leg_dist / self._speed))
            k = min(1.0, 10.0 / max(1.0, leg_dist))
            # 「進めなかったら通行止めにする場所」は世界座標で覚える
            self._last_aim = (pos[0] + (aim[0] - sp[0]) * k, pos[1] + (aim[1] - sp[1]) * k)
            trace[-1] += f" -> aim=({aim[0]:.0f},{aim[1]:.0f}) heading={heading:.0f} walk={walk_sec:.1f}s"
            if not self.close_map():
                result = "cannot_close_map"
                break
            self._walker.turn_to_heading(heading, timeout_sec=8.0, should_stop=should_stop)
            self._walker.walk_to_heading(heading, walk_sec, should_stop=should_stop)
            self._last_walk_sec = walk_sec
            self._last_expected = min(leg_dist, walk_sec * self._speed)
            last_pos = pos
            legs += 1
        if result in ("arrived", "no_target", "stuck", "no_path", "max_legs"):
            self.close_map()
        self._log("skill", "navigate trace: " + " | ".join(trace))
        self._log("skill", f"navigate end result={result} legs={legs}")
        return {"result": result, "legs": legs}

    def _save_debug(self, reading: MapReading, path) -> None:
        """切り分け用: 最後に読んだ地図と、計算した経路を out/nav_last_map.png に保存（上書き）"""
        try:
            if self.last_frame is None or not self._out_dir:
                return
            vis = self.last_frame.copy()
            cv2.circle(vis, (int(reading.player[0]), int(reading.player[1])), 10, (0, 0, 255), 2)
            if reading.target:
                cv2.circle(vis, (int(reading.target[0]), int(reading.target[1])), 12, (0, 255, 0), 2)
            for a, b in zip(path or [], (path or [])[1:]):
                cv2.line(vis, (int(a[0]), int(a[1])), (int(b[0]), int(b[1])), (255, 0, 255), 3)
            cv2.imwrite(f"{self._out_dir}/nav_last_map.png", vis)
        except Exception:  # noqa: BLE001
            pass

    _last_aim = (0.0, 0.0)
    _last_walk_sec = 0.0
    _last_expected = 0.0
