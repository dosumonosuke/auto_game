"""ローカル操作係 シミュレーション検証スイート。

実機（Windows PC＋ゲーム）が無くても、仮想世界（偽の画面と偽の入力）で
操作係一式を実際に動かして検証するための自己完結テスト。

実行方法（リポジトリのルートから）:
    python -m local_operator.sim_check

検証内容:
  1. 方位推定の精度（合成矢印を 10°刻みで全周）
  2. 実スナップショットの回帰（参照画像がある場合のみ）
  3. 回転スキル: 目標方位への収束／符号が逆の設定では "timeout" で止まること
  4. 歩行スキル: 前進と方位維持／壁に当たると自動復帰→"stuck" でキーを離すこと
  5. 操作係の通し動作（dry-run）: コマンド実行・STOP・再起動で再実行しないこと
  6. 設定まわりの異常系: 壊れた JSON・BOM 付きファイル・型違いの commands
  7. F プロンプト検知: テンプレート有り／無し

すべて合格すると "ALL CHECKS PASSED" と表示して終了コード 0 を返す。
"""
from __future__ import annotations

import json
import math
import os
import sys
import tempfile
import threading
import time
import types

import cv2
import numpy as np

# ---------------------------------------------------------------------------
# 仮想世界: 偽の pydirectinput と偽の mss で「ゲーム画面」を再現する
# ---------------------------------------------------------------------------

WORLD_PX_PER_DEG = 8.0  # 仮想世界の真理: ドラッグ 8px で 1° 回転（符号は実機実測に合わせ右ドラッグで方位減少）
SCREEN_W, SCREEN_H = 1920, 1080
MAP_CENTER = (140, 150)
MAP_RADIUS = 93
ARROW_BGR = (254, 199, 3)  # 実測した矢印中心色（シアン）

# 北向き矢印スプライト（中心原点、実測形状の近似: 先端・両翼・底辺ノッチ・尾）
_SPRITE = np.array(
    [[1, -11], [9, 5], [7, 11], [3, 6], [0, 3], [-10, 7]],
    dtype=np.float64,
)


class VirtualWorld:
    def __init__(self) -> None:
        self.heading = 10.0
        self.pos = np.array([500.0, 500.0])  # 世界座標（歩行で変化）
        self.blocked = False  # True なら壁で進めない
        self.keys_held: set = set()
        self.mouse_down = False
        self.input_log: list = []
        rng = np.random.default_rng(42)
        self._map_texture = rng.integers(30, 90, (1200, 1200, 3), dtype=np.uint8)

    # --- 画面描画 ---------------------------------------------------------
    def render(self, width: int = SCREEN_W, height: int = SCREEN_H) -> np.ndarray:
        frame = np.full((height, width, 3), (24, 22, 30), dtype=np.uint8)
        # ミニマップ: 円形クリップした地図テクスチャ（位置でスクロール）
        x0 = int(self.pos[0]) % 600
        y0 = int(self.pos[1]) % 600
        patch = self._map_texture[y0 : y0 + 186, x0 : x0 + 186]
        cx, cy = MAP_CENTER
        yy, xx = np.mgrid[0:186, 0:186]
        mask = (xx - 93) ** 2 + (yy - 93) ** 2 <= MAP_RADIUS**2
        region = frame[cy - 93 : cy + 93, cx - 93 : cx + 93]
        region[mask] = patch[mask]
        cv2.circle(frame, MAP_CENTER, MAP_RADIUS, (120, 110, 100), 2)
        # 矢印（heading 方向へ回転して描く）
        theta = math.radians(self.heading)
        rot = np.array(
            [[math.cos(theta), -math.sin(theta)], [math.sin(theta), math.cos(theta)]]
        )
        pts = (_SPRITE @ rot.T + np.array([93, 93])).astype(np.int32)
        crop = frame[cy - 93 : cy + 93, cx - 93 : cx + 93]
        cv2.fillPoly(crop, [pts], ARROW_BGR)
        return frame

    # --- 入力の反映（ゲームの物理として働く） ------------------------------
    def apply_drag(self, pixels: int) -> None:
        if self.mouse_down:
            # 実機実測（2026-11-29 t4）: 右ドラッグで方位は減少する
            self.heading = (self.heading - pixels / WORLD_PX_PER_DEG) % 360.0

    def tick(self, dt: float) -> None:
        if "w" in self.keys_held and not self.blocked:
            theta = math.radians(self.heading)
            self.pos += np.array([math.sin(theta), -math.cos(theta)]) * 60.0 * dt


def install_fakes(world: VirtualWorld) -> None:
    """pydirectinput と mss を仮想世界の物に差し替える（import 前に呼ぶ）。"""
    pdi = types.ModuleType("pydirectinput")
    pdi.FAILSAFE = True
    pdi.keyDown = lambda k: (world.keys_held.add(k), world.input_log.append(("keyDown", k)))
    pdi.keyUp = lambda k: (world.keys_held.discard(k), world.input_log.append(("keyUp", k)))

    def _down(button="left"):
        world.mouse_down = True
        world.input_log.append(("mouseDown", button))

    def _up(button="left"):
        world.mouse_down = False
        world.input_log.append(("mouseUp", button))

    pdi.mouseDown = _down
    pdi.mouseUp = _up
    pdi.moveRel = lambda xOffset=0, yOffset=0, duration=0: (
        world.apply_drag(int(xOffset)),
        world.input_log.append(("moveRel", int(xOffset))),
    )
    pdi.moveTo = lambda x=None, y=None: world.input_log.append(("moveTo", x, y))
    pdi.click = lambda x=None, y=None: world.input_log.append(("click", x, y))
    sys.modules["pydirectinput"] = pdi

    class _Shot:
        def __init__(self, arr_bgra):
            self._arr = arr_bgra

        def __array__(self, dtype=None):
            return self._arr.astype(dtype) if dtype else self._arr

    class _FakeMSS:
        monitors = [
            {"left": 0, "top": 0, "width": 3840, "height": 1080},
            {"left": 0, "top": 0, "width": SCREEN_W, "height": SCREEN_H},
            {"left": 1920, "top": 0, "width": SCREEN_W, "height": SCREEN_H},
        ]

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def grab(self, region):
            frame = world.render()
            left = int(region["left"])
            top = int(region["top"])
            w = int(region["width"])
            h = int(region["height"])
            crop = frame[top : top + h, left : left + w]
            bgra = np.dstack([crop, np.full((h, w), 255, dtype=np.uint8)])
            return _Shot(bgra)

    mss_mod = types.ModuleType("mss")
    mss_mod.mss = _FakeMSS
    sys.modules["mss"] = mss_mod

    # input_driver の Windows API 層（user32）も仮想世界に差し替える
    import local_operator.input_driver as _drv

    class _FakeUser32:
        def SetProcessDPIAware(self):
            return True

        def SetCursorPos(self, x, y):
            world.input_log.append(("moveTo", int(x), int(y)))
            return True

        def mouse_event(self, flags, dx=0, dy=0, data=0, extra=0):
            if flags & 0x0002:  # LEFTDOWN
                world.mouse_down = True
                world.input_log.append(("mouseDown", "left"))
            if flags & 0x0004:  # LEFTUP
                world.mouse_down = False
                world.input_log.append(("mouseUp", "left"))
            if flags & 0x0001:  # MOVE (相対)
                world.apply_drag(int(dx))
                world.input_log.append(("moveRel", int(dx)))

    _drv._get_user32 = lambda: _FakeUser32()


# ---------------------------------------------------------------------------
# チェック基盤
# ---------------------------------------------------------------------------

RESULTS: list = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")


BASE_CFG = {
    "minimap": {
        "region": {"left": 47, "top": 57, "width": 186, "height": 186},
        "arrow_hsv_low": [90, 90, 190],
        "arrow_hsv_high": [104, 255, 255],
    },
    "walker": {"px_per_degree": 6, "steering_sign": -1, "deadband_deg": 12, "control_hz": 50},
    "keys": {"forward": "w", "back": "s", "left": "a", "right": "d"},
}


def ang_err(a: float, b: float) -> float:
    return abs((a - b + 180.0) % 360.0 - 180.0)


# ---------------------------------------------------------------------------
# 各検証
# ---------------------------------------------------------------------------

def test_analyzer_sweep(world: VirtualWorld) -> None:
    from local_operator.capture import ScreenCapture
    from local_operator.minimap import MinimapAnalyzer

    cap = ScreenCapture(monitor_index=1)
    analyzer = MinimapAnalyzer(BASE_CFG)
    region = BASE_CFG["minimap"]["region"]
    errors = []
    none_count = 0
    for target in range(0, 360, 10):
        world.heading = float(target)
        est = analyzer.estimate_heading(cap.grab(region))
        if est is None:
            none_count += 1
            continue
        errors.append(ang_err(est.heading_deg, target))
    within = sum(1 for e in errors if e <= 15.0)
    flipped = sum(1 for e in errors if e > 90.0)
    check(
        "analyzer sweep (36 headings)",
        none_count == 0 and within >= 34 and flipped == 0,
        f"max_err={max(errors):.1f}deg within15={within}/36 none={none_count} flipped={flipped}",
    )


def test_analyzer_fuzz() -> None:
    """複雑な輪郭でも estimate_heading が例外を投げないこと（実機 t3 の事故の回帰防止）。"""
    import math as _math

    from local_operator.minimap import MinimapAnalyzer

    analyzer = MinimapAnalyzer(BASE_CFG)
    rng = np.random.default_rng(7)
    cyan = (254, 199, 3)
    crashes = 0
    trials = 300
    for _ in range(trials):
        frame = np.full((186, 186, 3), (40, 36, 30), np.uint8)
        cx = 93 + int(rng.integers(-15, 16))
        cy = 93 + int(rng.integers(-15, 16))
        base = np.array([[1, -11], [9, 5], [7, 11], [3, 6], [0, 3], [-10, 7]], float)
        base += rng.normal(0, 2.5, base.shape)
        th = _math.radians(rng.uniform(0, 360))
        s = rng.uniform(0.7, 1.6)
        rot = np.array(
            [[_math.cos(th), -_math.sin(th)], [_math.sin(th), _math.cos(th)]]
        )
        pts = (base @ rot.T * s + [cx, cy]).astype(np.int32)
        cv2.fillPoly(frame, [pts], cyan)
        for _ in range(int(rng.integers(0, 3))):
            cv2.circle(
                frame,
                (cx + int(rng.integers(-25, 26)), cy + int(rng.integers(-25, 26))),
                int(rng.integers(2, 10)),
                cyan,
                -1,
            )
        frame[rng.random((186, 186)) < 0.002] = cyan
        try:
            analyzer.estimate_heading(frame)
        except Exception:  # noqa: BLE001
            crashes += 1
    check("analyzer fuzz never throws (300 frames)", crashes == 0, f"crashes={crashes}")


def test_real_snapshot() -> None:
    path = os.environ.get(
        "SIM_REF_SNAPSHOT",
        os.path.expanduser("~/workspace/user/media_library/image/snap_20261128_214801.png"),
    )
    if not os.path.exists(path):
        print("[SKIP] real snapshot regression (reference image not found)")
        return
    from local_operator.minimap import MinimapAnalyzer

    img = cv2.imread(path)
    crop = img[57 : 57 + 186, 47 : 47 + 186]
    est = MinimapAnalyzer(BASE_CFG).estimate_heading(crop)
    ok = est is not None and ang_err(est.heading_deg, 10.0) <= 12.0
    check(
        "real snapshot regression",
        ok,
        f"heading={None if est is None else round(est.heading_deg, 1)} (expected ~10)",
    )


def _make_walker(world: VirtualWorld, steering_sign: int = -1, events: list | None = None):
    from local_operator.capture import ScreenCapture
    from local_operator.input_driver import InputDriver
    from local_operator.minimap import MinimapAnalyzer
    from local_operator.walker import Walker

    cfg = json.loads(json.dumps(BASE_CFG))
    cfg["walker"]["steering_sign"] = steering_sign
    driver = InputDriver(dry_run=False)  # 偽 pydirectinput が入っている
    event_cb = (lambda kind, detail: events.append((kind, detail))) if events is not None else None
    return Walker(ScreenCapture(monitor_index=1), MinimapAnalyzer(cfg), driver, cfg, event_cb=event_cb)


def test_turn(world: VirtualWorld) -> None:
    world.heading = 10.0
    events: list = []
    walker = _make_walker(world, events=events)
    t0 = time.monotonic()
    res = walker.turn_to_heading(100.0, timeout_sec=6.0)
    elapsed = time.monotonic() - t0
    check(
        "turn converges",
        res["result"] == "done" and ang_err(world.heading, 100.0) <= 12.0,
        f"result={res['result']} world_heading={world.heading:.1f} elapsed={elapsed:.1f}s",
    )
    seq = [c[0] for c in world.input_log]
    check(
        "turn used button-held drag",
        "mouseDown" in seq and "moveRel" in seq and "mouseUp" in seq,
        f"first inputs={seq[:5]}",
    )
    check(
        "turn trace logged",
        any("turn trace:" in detail and "h=" in detail for _, detail in events),
        f"events={len(events)}",
    )


def test_drag_test(world: VirtualWorld) -> None:
    world.heading = 10.0
    world.input_log.clear()
    events: list = []
    walker = _make_walker(world, events=events)
    res = walker.drag_test(240)
    expected = -240.0 / WORLD_PX_PER_DEG  # 仮想世界では右ドラッグで方位が減る
    ok = (
        res["result"] == "done"
        and res["before"] is not None
        and abs(res["before"] - 10.0) <= 3.0
        and res["delta"] is not None
        and abs(res["delta"] - expected) <= 3.0
    )
    check("drag_test measures gain", ok, f"result={res} expected_delta={expected}")
    check(
        "drag_test logged",
        any("drag_test pixels=240" in detail for _, detail in events),
        f"events={len(events)}",
    )


def test_key_test(world: VirtualWorld) -> None:
    world.input_log.clear()
    events: list = []
    walker = _make_walker(world, events=events)
    res = walker.key_test(key="w", count=3, interval_sec=0.0)
    downs = [c for c in world.input_log if c == ("keyDown", "w")]
    ups = [c for c in world.input_log if c == ("keyUp", "w")]
    check(
        "key_test presses key",
        res["result"] == "done" and len(downs) == 3 and len(ups) == 3,
        f"result={res} downs={len(downs)} ups={len(ups)}",
    )
    check(
        "key_test logged",
        any("key_test end" in detail for _, detail in events),
        f"events={len(events)}",
    )


def test_turn_wrong_sign(world: VirtualWorld) -> None:
    world.heading = 10.0
    world.input_log.clear()
    walker = _make_walker(world, steering_sign=1)  # 世界の真理と逆の設定
    res = walker.turn_to_heading(100.0, timeout_sec=1.5)
    check(
        "turn wrong sign -> timeout (bounded)",
        res["result"] == "timeout",
        f"result={res['result']} world_heading={world.heading:.1f}",
    )


def test_walk(world: VirtualWorld) -> None:
    from local_operator.minimap import MinimapAnalyzer

    world.heading = 100.0
    world.blocked = False
    world.pos = np.array([500.0, 500.0])
    walker = _make_walker(world)
    stop_flag = threading.Event()

    def _ticker():
        last = time.monotonic()
        while not stop_flag.is_set():
            now = time.monotonic()
            world.tick(now - last)
            last = now
            time.sleep(0.02)

    th = threading.Thread(target=_ticker, daemon=True)
    th.start()
    try:
        res = walker.walk_to_heading(100.0, duration_sec=2.0)
    finally:
        stop_flag.set()
    moved = float(np.linalg.norm(world.pos - np.array([500.0, 500.0])))
    check(
        "walk moves and finishes",
        res["result"] == "done" and moved > 30.0 and "w" not in world.keys_held,
        f"result={res['result']} moved={moved:.0f} heading={world.heading:.1f}",
    )
    _ = MinimapAnalyzer  # silence linter


def test_walk_stuck(world: VirtualWorld) -> None:
    world.heading = 100.0
    world.blocked = True  # 壁: 前進しても画面が動かない
    walker = _make_walker(world)
    res = walker.walk_to_heading(100.0, duration_sec=30.0)
    check(
        "walk stuck -> auto recovery x2 -> stuck, key released",
        res["result"] == "stuck" and res["recoveries"] == 2 and "w" not in world.keys_held,
        f"result={res['result']} recoveries={res.get('recoveries')}",
    )


def test_config_robustness(tmp: str) -> None:
    from local_operator.operator import load_config

    bad = os.path.join(tmp, "bad.json")
    with open(bad, "w", encoding="utf-8") as f:
        f.write("{ this is not json")
    cfg = load_config(bad)
    check("malformed config -> defaults + dry-run", cfg["dry_run"] is True)

    bom = os.path.join(tmp, "bom.json")
    with open(bom, "wb") as f:
        f.write(b'\xef\xbb\xbf{"dry_run": false, "monitor_index": 2}')
    cfg = load_config(bom)
    check(
        "BOM config parsed",
        cfg["dry_run"] is False and cfg["monitor_index"] == 2,
        f"dry_run={cfg['dry_run']} monitor={cfg['monitor_index']}",
    )


def test_operator_e2e(world: VirtualWorld, tmp: str) -> None:
    from local_operator.operator import Operator

    out_dir = os.path.join(tmp, "out")
    commands_path = os.path.join(tmp, "commands.json")
    config = {
        "dry_run": True,
        "monitor_index": 1,
        "commands_file": commands_path,
        "out_dir": out_dir,
        "stop_file": os.path.join(tmp, "STOP"),
        "poll_interval_sec": 0.1,
        "snapshot_interval_sec": 0.5,
        "minimap": BASE_CFG["minimap"],
        "walker": BASE_CFG["walker"],
        "keys": BASE_CFG["keys"],
        "interact": {},
    }
    with open(commands_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "commands": [
                    {"id": "e1", "type": "snapshot"},
                    {"id": "e2", "type": "turn", "heading": 40, "timeout_sec": 3},
                    {"id": "e3", "type": "wait", "duration_sec": 0.2},
                ]
            },
            f,
        )

    op = Operator(config)
    th = threading.Thread(target=op.run, daemon=True)
    th.start()
    deadline = time.monotonic() + 10
    done = False
    while time.monotonic() < deadline:
        if os.path.exists(op._processed_ids_path):
            with open(op._processed_ids_path, encoding="utf-8") as f:
                if set(json.load(f)) >= {"e1", "e2", "e3"}:
                    done = True
                    break
        time.sleep(0.2)
    check("operator executes queued commands", done)
    status_path = os.path.join(out_dir, "status.json")
    with open(status_path, encoding="utf-8") as f:
        status = json.load(f)
    turn_events = [e for e in status["events"] if "turn result" in e["message"]]
    check(
        "operator turn result recorded",
        len(turn_events) >= 1 and status["version"] == __import__("local_operator.operator", fromlist=["x"]).OPERATOR_VERSION,
        f"events={len(status['events'])} version={status.get('version')}",
    )
    snaps = [n for n in os.listdir(out_dir) if n.startswith("snap_")]
    check("operator snapshots written", len(snaps) >= 1, f"count={len(snaps)}")

    # STOP ファイルで stopped 状態になること
    with open(config["stop_file"], "w") as f:
        f.write("")
    time.sleep(0.6)
    with open(status_path, encoding="utf-8") as f:
        status = json.load(f)
    check("STOP file halts operator", status["state"] == "stopped", f"state={status['state']}")
    os.remove(config["stop_file"])

    # 再起動しても同じ commands.json を再実行しないこと（実行済み ID の永続化）
    op2 = Operator(config)
    check(
        "restart does not re-execute commands",
        {"e1", "e2", "e3"} <= op2._processed_ids,
        f"processed={sorted(op2._processed_ids)}",
    )

    # 型違いの commands でも落ちないこと
    with open(commands_path, "w", encoding="utf-8") as f:
        f.write('{"commands": "not-a-list"}')
    check("malformed commands tolerated", op2._read_commands() == [])


def test_operator_defer(world: VirtualWorld, tmp: str) -> None:
    """旧版の操作係が新命令を読み捨てないこと（未知の種別・新しい min_version は保留）。"""
    from local_operator.operator import Operator

    sub = os.path.join(tmp, "defer")
    os.makedirs(sub, exist_ok=True)
    out_dir = os.path.join(sub, "out")
    commands_path = os.path.join(sub, "commands.json")
    config = {
        "dry_run": True,
        "monitor_index": 1,
        "commands_file": commands_path,
        "out_dir": out_dir,
        "stop_file": os.path.join(sub, "STOP"),
        "poll_interval_sec": 0.1,
        "snapshot_interval_sec": 0.5,
        "minimap": BASE_CFG["minimap"],
        "walker": BASE_CFG["walker"],
        "keys": BASE_CFG["keys"],
        "interact": {},
    }
    with open(commands_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "commands": [
                    {"id": "f1", "type": "future_cmd"},
                    {"id": "f2", "type": "key_test", "min_version": "99.0.0"},
                    {"id": "f3", "type": "wait", "duration_sec": 0.1},
                ]
            },
            f,
        )
    op = Operator(config)
    th = threading.Thread(target=op.run, daemon=True)
    th.start()
    time.sleep(1.5)
    check(
        "unknown/future commands deferred, not consumed",
        "f3" in op._processed_ids and "f1" not in op._processed_ids and "f2" not in op._processed_ids,
        f"processed={sorted(op._processed_ids)} deferred={sorted(op._deferred_ids)}",
    )
    with open(os.path.join(out_dir, "status.json"), encoding="utf-8") as f:
        status = json.load(f)
    deferred_events = [e for e in status["events"] if "deferred" in e["message"]]
    check("deferral is logged", len(deferred_events) >= 1, f"events={len(status['events'])}")
    with open(config["stop_file"], "w") as f:
        f.write("")


def test_turn_align_walk(world: VirtualWorld) -> None:
    """turn_align_walk_sec>0（実機設定）でも turn が収束し、W を離して終わること。"""
    from local_operator.capture import ScreenCapture
    from local_operator.input_driver import InputDriver
    from local_operator.minimap import MinimapAnalyzer
    from local_operator.walker import Walker

    cfg = json.loads(json.dumps(BASE_CFG))
    cfg["walker"]["turn_align_walk_sec"] = 0.05
    world.heading = 10.0
    world.input_log.clear()
    walker = Walker(ScreenCapture(monitor_index=1), MinimapAnalyzer(cfg), InputDriver(dry_run=False), cfg)
    res = walker.turn_to_heading(120.0, timeout_sec=8.0)
    downs = sum(1 for c in world.input_log if c == ("keyDown", "w"))
    check(
        "turn with align-walk converges and releases W",
        res["result"] == "done" and ang_err(world.heading, 120.0) <= 12.0 and "w" not in world.keys_held and downs >= 1,
        f"result={res['result']} heading={world.heading:.1f} w_presses={downs}",
    )


def test_operator_quit_and_reload(world: VirtualWorld, tmp: str) -> None:
    """QUIT ファイルで終了する／プログラム更新で再起動を要求する（タスクスケジューラ裏起動用）。"""
    import local_operator.operator as opmod

    sub = os.path.join(tmp, "quit")
    os.makedirs(sub, exist_ok=True)
    config = {
        "dry_run": True, "monitor_index": 1, "commands_file": os.path.join(sub, "commands.json"),
        "out_dir": os.path.join(sub, "out"), "stop_file": os.path.join(sub, "STOP"),
        "quit_file": os.path.join(sub, "QUIT"), "poll_interval_sec": 0.1, "snapshot_interval_sec": 5,
        "minimap": BASE_CFG["minimap"], "walker": BASE_CFG["walker"], "keys": BASE_CFG["keys"], "interact": {},
    }
    op = opmod.Operator(config)
    th = threading.Thread(target=op.run, daemon=True)
    th.start()
    time.sleep(0.5)
    with open(config["quit_file"], "w") as f:
        f.write("")
    th.join(timeout=3)
    check("QUIT file makes operator exit", not th.is_alive() and op.state == "exited"
          and not os.path.exists(config["quit_file"]), f"alive={th.is_alive()} state={op.state}")

    op2 = opmod.Operator(dict(config, out_dir=os.path.join(sub, "out2")))
    op2.auto_reload = True
    real_stamp = opmod._code_stamp
    calls = {"n": 0}

    def fake_stamp():
        calls["n"] += 1
        return ("v1",) if calls["n"] == 1 else ("v2",)

    opmod._code_stamp = fake_stamp
    try:
        th2 = threading.Thread(target=op2.run, daemon=True)
        th2.start()
        th2.join(timeout=5)
    finally:
        opmod._code_stamp = real_stamp
    check("program change requests restart", not th2.is_alive() and op2.restart_requested,
          f"alive={th2.is_alive()} restart={op2.restart_requested}")


def test_navigator_map() -> None:
    """地図画像の読み取りと、壁を回り込む経路（まっすぐ突っ込まない）。"""
    from local_operator.navigator import parse_map, plan_path

    img = np.full((1080, 1920, 3), (215, 215, 215), np.uint8)  # 明るい灰色の地図
    # L 字の通路: 自分(400,800) → 上へ (400,300) → 右へ (1000,300) → 下へ目的地 (1000,800)。
    # 自分と目的地の間（真ん中）は壁なので、まっすぐは行けない
    cv2.rectangle(img, (370, 280), (430, 830), (20, 20, 20), -1)
    cv2.rectangle(img, (370, 280), (1030, 330), (20, 20, 20), -1)
    cv2.rectangle(img, (970, 280), (1030, 830), (20, 20, 20), -1)
    arrow = np.uint8([[[95, 236, 237]]])
    cv2.circle(img, (400, 800), 9, tuple(int(v) for v in cv2.cvtColor(arrow, cv2.COLOR_HSV2BGR)[0, 0]), -1)
    gold = np.uint8([[[22, 220, 240]]])
    cv2.circle(img, (1000, 800), 12, tuple(int(v) for v in cv2.cvtColor(gold, cv2.COLOR_HSV2BGR)[0, 0]), -1)
    r = parse_map(img)
    ok_read = r is not None and abs(r.player[0] - 400) < 4 and abs(r.player[1] - 800) < 4 \
        and r.target is not None and abs(r.target[0] - 1000) < 5
    path = plan_path(r) if r else None
    ys = [p[1] for p in path] if path else []
    ok_path = bool(path) and min(ys) < 340  # 一度上（y≈300）の通路を通って回り込む
    check("navigator reads map (player/target)", ok_read, f"player={r and r.player} target={r and r.target}")
    check("navigator path goes around the wall", ok_path, f"path={[(round(x), round(y)) for x, y in path] if path else None}")
    check("not a map screen -> None", parse_map(np.zeros((1080, 1920, 3), np.uint8)) is None)


def test_screen_state() -> None:
    """画面の状況判定: 暗転 = loading、課金の言葉 = danger（文字は Windows OCR で読む。無ければ SKIP）"""
    from local_operator.ocr import available
    from local_operator.screen_state import ScreenStateReader

    reader = ScreenStateReader({"minimap": BASE_CFG["minimap"]})
    flat = np.full((1080, 1920, 3), 12, np.uint8)
    check("screen: flat black -> loading", reader.classify(flat).state == "loading")
    if not available() or os.name != "nt":
        print("[SKIP] screen: danger words (Windows OCR not available)")
        return
    from PIL import Image as _Image, ImageDraw as _Draw, ImageFont as _Font

    img = _Image.new("RGB", (1920, 1080), (70, 60, 90))
    d = _Draw.Draw(img)
    font = _Font.truetype(r"C:\Windows\Fonts\meiryo.ttc", 56)
    for i in range(30):  # 背景に少し模様（暗転と区別するため）。文字の上には重ねない
        d.line((0, i * 36, 1920, i * 36 + 50), fill=(90 + i, 80, 110), width=3)
    d.rectangle((600, 700, 1320, 820), fill=(230, 200, 120))
    d.text((640, 720), "星玉を購入する", font=font, fill=(20, 20, 20))
    frame = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)
    s = reader.classify(frame)
    check("screen: purchase words -> danger", s.state == "danger", f"state={s.state} reasons={s.reasons}")


def test_uipi_reason() -> None:
    """UIPI（権限分離）の判定: 通常権限の操作係 → 管理者のゲーム だけが「届かない」。"""
    from local_operator.input_driver import uipi_block_reason

    game_admin = {"exe": "StarRail.exe", "elevated": True, "access_denied": False}
    game_denied = {"exe": "StarRail.exe", "elevated": None, "access_denied": True}
    browser = {"exe": "chrome.exe", "elevated": False, "access_denied": False}
    ok = (
        uipi_block_reason(False, game_admin) is not None
        and uipi_block_reason(False, game_denied) is not None
        and uipi_block_reason(True, game_admin) is None
        and uipi_block_reason(False, browser) is None
        and uipi_block_reason(None, game_admin) is None
        and uipi_block_reason(False, None) is None
    )
    check("uipi block reason (normal->admin blocked, admin->admin ok, ->browser ok)", ok)


def test_operator_uipi_guard(world: VirtualWorld, tmp: str) -> None:
    """UIPI で捨てられると分かっているときは、入力を送らずに blocked と記録する。"""
    from local_operator.operator import Operator

    sub = os.path.join(tmp, "uipi")
    os.makedirs(sub, exist_ok=True)
    out_dir = os.path.join(sub, "out")
    commands_path = os.path.join(sub, "commands.json")
    config = {
        "dry_run": False,  # 偽 pydirectinput / 偽 user32 に向けた実入力モード
        "monitor_index": 1,
        "commands_file": commands_path,
        "out_dir": out_dir,
        "stop_file": os.path.join(sub, "STOP"),
        "poll_interval_sec": 0.1,
        "snapshot_interval_sec": 5,
        "minimap": BASE_CFG["minimap"],
        "walker": BASE_CFG["walker"],
        "keys": BASE_CFG["keys"],
        "interact": {},
    }
    with open(commands_path, "w", encoding="utf-8") as f:
        json.dump({"commands": [{"id": "u1", "type": "key_test", "key": "w", "count": 3}]}, f)
    op = Operator(config)
    op.driver.blocked_reason = lambda: "test: game is admin, operator is not"
    op.driver.foreground = lambda: None  # 前面アプリは「分からない」扱い（本物の前面窓に左右されない）
    world.input_log.clear()
    th = threading.Thread(target=op.run, daemon=True)
    th.start()
    time.sleep(1.2)
    sent = [c for c in world.input_log if c[0] == "keyDown"]
    with open(os.path.join(out_dir, "status.json"), encoding="utf-8") as f:
        status = json.load(f)
    blocked = [e for e in status["events"] if "input_blocked_uipi" in e["message"]]
    check("blocked input is not sent and is logged", not sent and len(blocked) == 1 and "u1" in op._processed_ids,
          f"sent={len(sent)} blocked_events={len(blocked)}")
    with open(config["stop_file"], "w") as f:
        f.write("")

    # 届く状況（blocked_reason=None）なら普通に送る
    sub2 = os.path.join(tmp, "uipi_ok")
    os.makedirs(sub2, exist_ok=True)
    config2 = dict(config, out_dir=os.path.join(sub2, "out"), commands_file=os.path.join(sub2, "commands.json"),
                   stop_file=os.path.join(sub2, "STOP"))
    with open(config2["commands_file"], "w", encoding="utf-8") as f:
        json.dump({"commands": [{"id": "u2", "type": "key_test", "key": "w", "count": 3}]}, f)
    op2 = Operator(config2)
    op2.driver.blocked_reason = lambda: None
    op2.driver.foreground = lambda: None
    world.input_log.clear()
    th2 = threading.Thread(target=op2.run, daemon=True)
    th2.start()
    time.sleep(2.0)
    sent2 = [c for c in world.input_log if c == ("keyDown", "w")]
    check("reachable input is sent", len(sent2) == 3, f"sent={len(sent2)}")
    with open(config2["stop_file"], "w") as f:
        f.write("")

    # 前面がゲーム以外（Discord など）のときは、キーもクリックも送らない
    drv = op2.driver
    drv.foreground = lambda: {"exe": "Discord.exe", "elevated": False}
    world.input_log.clear()
    drv.press("m")
    drv.click(10, 10)
    not_sent = not [c for c in world.input_log if c[0] in ("keyDown", "click")]
    drv.foreground = lambda: {"exe": "StarRail.exe", "elevated": True}
    drv.press("m")
    sent3 = [c for c in world.input_log if c == ("keyDown", "m")]
    check("no input when another app is in front", not_sent and len(sent3) == 1, f"log={world.input_log[:4]}")


def test_interact(tmp: str) -> None:
    from local_operator.interact import InteractDetector

    frame = np.full((400, 600, 3), (30, 30, 30), dtype=np.uint8)
    patch = np.full((28, 28, 3), (230, 230, 230), dtype=np.uint8)
    cv2.putText(patch, "F", (6, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (10, 10, 10), 2)
    frame[200:228, 300:328] = patch
    tpl_path = os.path.join(tmp, "f_prompt.png")
    cv2.imwrite(tpl_path, cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY))
    det = InteractDetector({"interact": {"template_path": tpl_path, "threshold": 0.9}})
    found = det.find_prompt(frame)
    check(
        "F prompt detected",
        found is not None and abs(found[0] - 314) <= 2 and abs(found[1] - 214) <= 2,
        f"found={found}",
    )
    det2 = InteractDetector({"interact": {"template_path": os.path.join(tmp, "none.png")}})
    check("F prompt missing template -> None", det2.find_prompt(frame) is None)


def test_combat_and_minimap_target() -> None:
    """戦闘の判定（右上のボタン列のテンプレートを貼った画面 = combat）と、ミニマップの金色アイコンの向き"""
    from local_operator.screen_state import (COMBAT_TEMPLATE, ScreenStateReader, _TEMPLATE_DIR,
                                             minimap_target_heading)

    reader = ScreenStateReader({"minimap": BASE_CFG["minimap"]})
    rng = np.random.default_rng(3)
    frame = rng.integers(20, 90, (1080, 1920, 3), dtype=np.uint8)
    check("combat: no buttons -> low score", reader.combat_score(frame) < 0.5,
          f"score={reader.combat_score(frame):.2f}")
    tpl = cv2.imread(os.path.join(_TEMPLATE_DIR, COMBAT_TEMPLATE))
    if tpl is None:
        check("combat: template exists", False)
        return
    frame[20:20 + tpl.shape[0], 1590:1590 + tpl.shape[1]] = tpl
    check("combat: buttons -> combat score high", reader.combat_score(frame) >= 0.75,
          f"score={reader.combat_score(frame):.2f}")
    region = {"left": 47, "top": 57, "width": 186, "height": 186}
    mm = np.full((1080, 1920, 3), 60, np.uint8)
    cx, cy = 47 + 93, 57 + 93
    cv2.circle(mm, (cx + 50, cy), 7, (40, 200, 240), -1)  # 東（右）に金色アイコン（BGR）
    th = minimap_target_heading(mm, region)
    check("minimap target: east -> heading 90", th is not None and abs(th[0] - 90) < 5, f"{th}")


def main() -> int:
    world = VirtualWorld()
    install_fakes(world)
    tmp = tempfile.mkdtemp(prefix="sim_check_")

    test_analyzer_sweep(world)
    test_analyzer_fuzz()
    test_real_snapshot()
    test_turn(world)
    test_turn_wrong_sign(world)
    test_drag_test(world)
    test_key_test(world)
    test_walk(world)
    test_walk_stuck(world)
    test_config_robustness(tmp)
    test_operator_e2e(world, tmp)
    test_operator_defer(world, tmp)
    test_turn_align_walk(world)
    test_operator_quit_and_reload(world, tmp)
    test_navigator_map()
    test_screen_state()
    test_uipi_reason()
    test_operator_uipi_guard(world, tmp)
    test_interact(tmp)
    test_combat_and_minimap_target()

    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    if failed:
        print("FAILED:", ", ".join(name for name, _, _ in failed))
        return 1
    print("ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
