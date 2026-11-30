"""画面の状況判定（自動プレイソフトの「目」の土台、v0.5 ステップ①）。

1枚の画面写真（1920x1080, BGR）から「いま何の画面か」を判定する。すべて無料（画像のルール＋Windows の OCR）。

判定する状況（state）:
- "danger"   : 課金・ガチャ・購入に関係する画面（文字で判定）。ここでは絶対に何も押さず止まる
- "loading"  : 読み込み中・暗転（画面のほとんどが同じ色）
- "map"      : 地図（ナビゲーション）画面
- "field"    : フィールドを歩ける状態（ミニマップの矢印が読める）
- "dialogue" : 会話（画面下の会話文・「クリックして続ける」など）
- "combat"   : 戦闘中
- "menu"     : その他のメニュー・ウィンドウ（上のどれでもない）

判定の順番は「安全第一」: まず danger を調べ、次に読み込み・地図・フィールド…の順。
会話・戦闘の見分け方は、実機の画面写真が集まりしだい調整する（今は文字の手がかりで判定）。
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import cv2
import numpy as np

import unicodedata

from .minimap import MinimapAnalyzer
from .navigator import parse_map
from .ocr import read_text

# 課金・ガチャ・購入の画面に出る言葉（1つでも見えたら danger）。誤検出しても「止まるだけ」なので広めに取る
DANGER_WORDS = [
    "購入", "課金", "チャージ", "決済", "支払", "古海の夢", "星玉を購入", "夢華", "ギフトショップ",
    "ショップ", "跳躍", "ガチャ", "星軌専用チケット", "星軌通行券", "限定", "有料",
    "スターゲイザー", "列車補給", "交換する", "購入する",
]
# ただし、フィールドのクエスト欄などに普通に出る言葉と重ならないよう、画面中央〜下の「ボタン・見出し」から探す
DIALOGUE_WORDS = ["クリックして続ける", "スキップ", "自動再生", "ログ"]
COMBAT_WORDS = ["AUTO", "オート", "必殺技", "戦闘スキル", "通常攻撃"]
MAP_WORDS = ["ナビゲーション"]


@dataclass
class ScreenState:
    state: str
    reasons: List[str] = field(default_factory=list)
    quest_title: Optional[str] = None
    quest_objective: Optional[str] = None
    texts: List[Tuple[str, Tuple[int, int, int, int]]] = field(default_factory=list)
    heading: Optional[float] = None
    choices: List[str] = field(default_factory=list)  # 会話の選択肢（上から順）


# 会話中は画面右上に、いつも同じボタンの列（▷| ▷▷ ⋈ ◈）が出る（2026-11-30 実機）。これを目印にする
_TEMPLATE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates")
DIALOGUE_TEMPLATE = "dialogue_topright.png"
DIALOGUE_SEARCH = (1360, 10, 1910, 110)  # x0, y0, x1, y1
DIALOGUE_THRESHOLD = 0.75
# 会話中は画面左上にも「ログ(L)・設定(M)」のボタンが出る。右上のボタン列が出ない会話
# （2026-11-30 実機: 監視室で丹恒「行くぞ。」）でも、こちらは出ていた
DIALOGUE_TEMPLATE2 = "dialogue_topleft.png"
DIALOGUE_SEARCH2 = (0, 0, 400, 130)
# 戦闘中は画面右上に、いつも同じボタンの列（倍速・オート・一時停止 ||）が出る（2026-11-30 実機の初戦闘）
COMBAT_TEMPLATE = "combat_topright.png"
COMBAT_SEARCH = (1540, 0, 1915, 100)  # x0, y0, x1, y1
COMBAT_THRESHOLD = 0.75
# 倍速・オートのボタンの位置（画面の座標、1920x1080）
COMBAT_SPEED_BUTTON = (1660, 47)
COMBAT_AUTO_BUTTON = (1762, 47)
# 選択肢が出る場所（画面右寄り・会話文より上）
CHOICE_REGION = (1200, 540, 1900, 840)


class ScreenStateReader:
    def __init__(self, config: dict) -> None:
        self._analyzer = MinimapAnalyzer(config)
        self._minimap_region = config.get("minimap", {}).get("region", {"left": 47, "top": 57, "width": 186, "height": 186})
        self._dialogue_tpl = _load_template(DIALOGUE_TEMPLATE)
        self._dialogue_tpl2 = _load_template(DIALOGUE_TEMPLATE2)
        self._combat_tpl = _load_template(COMBAT_TEMPLATE)

    def dialogue_score(self, frame: np.ndarray) -> float:
        """会話画面の目印（右上のボタン列・左上のログ/設定ボタン）との一致度の高いほう（0〜1）"""
        return max(_match(frame, self._dialogue_tpl, DIALOGUE_SEARCH),
                   _match(frame, self._dialogue_tpl2, DIALOGUE_SEARCH2))

    def combat_score(self, frame: np.ndarray) -> float:
        """戦闘画面の右上のボタン列（倍速・オート・||）との一致度（0〜1）。テンプレートが無ければ 0"""
        return _match(frame, self._combat_tpl, COMBAT_SEARCH)

    def classify(self, frame: np.ndarray) -> ScreenState:
        h, w = frame.shape[:2]
        reasons: List[str] = []

        # 1) 読み込み中・暗転: 画面のほとんどが同じ明るさ
        gray = cv2.cvtColor(cv2.resize(frame, (192, 108)), cv2.COLOR_BGR2GRAY)
        if float(gray.std()) < 6.0:
            return ScreenState("loading", [f"flat screen std={gray.std():.1f}"])

        # 2) 文字を読む（画面全体を1回。約0.2秒）
        texts = read_text(frame)
        # 2026-11-30 実機: OCR は濁点・半濁点を落とすことがある（「ナビゲーション」→「ナヒケーション」）。
        # → 読んだ文字も探す言葉も、濁点を取ってから比べる
        joined = _plain("".join(t for t, _ in texts))

        # 3) 危険（課金・ガチャ）: 見えたら最優先で止まる
        hits = [wd for wd in DANGER_WORDS if _plain(wd) in joined]
        if hits:
            return ScreenState("danger", [f"danger words: {hits}"], texts=texts)

        # 4) 地図（地図の読み取りが成功する、または「ナビゲーション」の見出し＋明るい背景）
        if parse_map(frame) is not None or (
                any(_plain(wd) in joined for wd in MAP_WORDS) and float((gray > 170).mean()) > 0.35):
            return ScreenState("map", ["map screen"], texts=texts)

        # 4.5) 会話: 右上のボタン列（画像の目印）。選択肢があれば読んでおく
        score = self.dialogue_score(frame)
        if score >= DIALOGUE_THRESHOLD:
            cx0, cy0, cx1, cy1 = CHOICE_REGION
            choices = [t for t, b in sorted(texts, key=lambda tb: tb[1][1])
                       if cx0 <= b[0] and b[2] <= cx1 and cy0 <= b[1] <= cy1 and len(t) >= 2]
            return ScreenState("dialogue", [f"dialogue buttons score={score:.2f}"], texts=texts, choices=choices)

        # 4.6) 戦闘: 右上のボタン列（倍速・オート・||）
        cscore = self.combat_score(frame)
        if cscore >= COMBAT_THRESHOLD:
            return ScreenState("combat", [f"combat buttons score={cscore:.2f}"], texts=texts)

        # 5) フィールド: ミニマップの矢印が読める
        r = self._minimap_region
        mini = frame[r["top"]:r["top"] + r["height"], r["left"]:r["left"] + r["width"]]
        est = self._analyzer.estimate_heading(mini)
        quest_title, quest_obj = _quest_panel(texts)
        if est is not None:
            reasons.append(f"minimap heading={est.heading_deg:.0f}")
            return ScreenState("field", reasons, quest_title, quest_obj, texts, est.heading_deg)

        # 6) 会話・戦闘（文字の手がかり。実機の写真が集まったら画像の手がかりも足す）
        if any(_plain(wd) in joined for wd in DIALOGUE_WORDS):
            return ScreenState("dialogue", ["dialogue words"], quest_title, quest_obj, texts)
        if any(_plain(wd) in joined for wd in COMBAT_WORDS):
            return ScreenState("combat", ["combat words"], quest_title, quest_obj, texts)

        return ScreenState("menu", ["no field/map/dialogue/combat cue"], quest_title, quest_obj, texts)


def _load_template(name: str):
    path = os.path.join(_TEMPLATE_DIR, name)
    if not os.path.exists(path):
        return None
    tpl = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
    return _edges(tpl) if tpl is not None else None


def _match(frame: np.ndarray, tpl, region) -> float:
    if tpl is None:
        return 0.0
    x0, y0, x1, y1 = region
    roi = _edges(cv2.cvtColor(frame[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY))
    if roi.shape[0] < tpl.shape[0] or roi.shape[1] < tpl.shape[1]:
        return 0.0
    res = cv2.matchTemplate(roi, tpl, cv2.TM_CCOEFF_NORMED)
    return float(res.max())


def _edges(gray: np.ndarray) -> np.ndarray:
    """明るい線（ボタンの白い線）だけを残す。背景の絵が変わっても一致度がぶれにくい"""
    # 明るい線を強調しつつ、背景の明るさの違いはならす（真っ白・真っ黒の領域で一致度が壊れないように）
    g = gray.astype(np.float32)
    return cv2.Laplacian(cv2.GaussianBlur(g, (3, 3), 0), cv2.CV_32F)


def _plain(s: str) -> str:
    """濁点・半濁点を取り、全角英数を半角に、大文字にそろえる（OCR の読み違いに強くするため）"""
    s = unicodedata.normalize("NFKC", s)
    s = unicodedata.normalize("NFD", s)
    s = "".join(ch for ch in s if ch not in ("゙", "゚"))
    return unicodedata.normalize("NFC", s).upper().replace(" ", "")


def find_tutorial_highlight(frame: np.ndarray) -> Optional[Tuple[int, int]]:
    """チュートリアルで「ここを押して」と光っている丸い枠（明るい水色の輪）の中心を返す。無ければ None。

    2026-11-30 実機: 「パーティ編成画面を開き…」の案内で、右上のボタンが水色の輪で囲まれていた。
    説明の四角い枠（横長）も同じ色なので、縦横比が丸に近く、中が空いている（輪の）ものだけを選ぶ。
    """
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, np.array((78, 120, 190), np.uint8), np.array((100, 255, 255), np.uint8))
    num, _labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    best = None
    for i in range(1, num):
        x, y, w, h, area = (int(v) for v in stats[i])
        if w < 60 or h < 60 or area < 1500:
            continue
        fill = area / float(w * h)
        # 光っている枠は「太くぼやけた光」なので fill≒0.1〜0.2。説明の吹き出しは細い線で fill≒0.05
        # （2026-11-30 実機4場面で確認: 丸いボタン・キャラ枠・横長の「編入」ボタン）
        # 光は点滅するので、暗い瞬間は fill≒0.073 まで下がる（キャラ画面の丸い枠で実測）→ 下限 0.065
        if not (0.065 <= fill <= 0.6):
            continue
        if best is None or area > best[0]:
            best = (area, x + w // 2, y + h // 2)
    return (best[1], best[2]) if best else None


def minimap_target_heading(frame: np.ndarray, region: dict) -> Optional[Tuple[float, float]]:
    """ミニマップの中の金色のクエストアイコンの向き（0=北, 時計回り）と、中心からの距離（px）を返す。
    無ければ None。地図ナビが「着いた」と言ったのに目的地に届かないときの、最後のひと歩き用。

    2026-11-30 実機: 目的地が段差の上などにあると、地図の経路は「近くまで」で終わる。
    ミニマップの縁にある金色のアイコンの方向へ歩くと、話が進んだ。
    """
    x, y, w, h = region["left"], region["top"], region["width"], region["height"]
    mini = frame[y:y + h, x:x + w]
    hsv = cv2.cvtColor(mini, cv2.COLOR_BGR2HSV)
    gold = cv2.inRange(hsv, np.array((12, 120, 150), np.uint8), np.array((35, 255, 255), np.uint8))
    # 円の外側（角）は除く
    yy, xx = np.ogrid[:h, :w]
    gold[((xx - w / 2) ** 2 + (yy - h / 2) ** 2) > (min(w, h) / 2) ** 2] = 0
    num, _l, stats, cents = cv2.connectedComponentsWithStats(gold, connectivity=8)
    if num <= 1:
        return None
    idx = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    if int(stats[idx, cv2.CC_STAT_AREA]) < 25:
        return None
    dx = float(cents[idx][0]) - w / 2
    dy = float(cents[idx][1]) - h / 2
    heading = (np.degrees(np.arctan2(dx, -dy)) + 360.0) % 360.0
    return float(heading), float(np.hypot(dx, dy))


def _quest_panel(texts) -> Tuple[Optional[str], Optional[str]]:
    """左側のクエスト欄（x<600, y 270〜400）から、クエスト名と目的を読む"""
    panel = [(t, b) for t, b in texts if b[0] < 600 and 260 <= b[1] <= 420]
    panel.sort(key=lambda tb: tb[1][1])
    title = panel[0][0].lstrip(".・") if panel else None
    objective = panel[1][0].lstrip(".・") if len(panel) > 1 else None
    return title, objective
