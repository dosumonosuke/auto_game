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


class ScreenStateReader:
    def __init__(self, config: dict) -> None:
        self._analyzer = MinimapAnalyzer(config)
        self._minimap_region = config.get("minimap", {}).get("region", {"left": 47, "top": 57, "width": 186, "height": 186})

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


def _plain(s: str) -> str:
    """濁点・半濁点を取り、全角英数を半角に、大文字にそろえる（OCR の読み違いに強くするため）"""
    s = unicodedata.normalize("NFKC", s)
    s = unicodedata.normalize("NFD", s)
    s = "".join(ch for ch in s if ch not in ("゙", "゚"))
    return unicodedata.normalize("NFC", s).upper().replace(" ", "")


def _quest_panel(texts) -> Tuple[Optional[str], Optional[str]]:
    """左側のクエスト欄（x<600, y 270〜400）から、クエスト名と目的を読む"""
    panel = [(t, b) for t, b in texts if b[0] < 600 and 260 <= b[1] <= 420]
    panel.sort(key=lambda tb: tb[1][1])
    title = panel[0][0].lstrip(".・") if panel else None
    objective = panel[1][0].lstrip(".・") if len(panel) > 1 else None
    return title, objective
