"""無料の文字読み取り（Windows に最初から入っている OCR = Windows.Media.Ocr）。

インターネット不要・無料。日本語の言語パックが入っている Windows なら日本語が読める
（2026-11-30 利用者 PC で ja が使えることを確認）。

使い方:
    from local_operator.ocr import read_text
    lines = read_text(frame_bgr, region=(x0, y0, x1, y1))   # [(文字列, (x0, y0, x1, y1)), ...]

必要な部品: pip install winrt-runtime winrt-Windows.Media.Ocr winrt-Windows.Graphics.Imaging
            winrt-Windows.Storage.Streams winrt-Windows.Globalization winrt-Windows.Foundation
            winrt-Windows.Foundation.Collections
部品が無い・Windows 以外では、例外を出さずに空のリストを返す（他の機能は止めない）。
"""
from __future__ import annotations

import asyncio
from typing import List, Optional, Tuple

import cv2
import numpy as np

Line = Tuple[str, Tuple[int, int, int, int]]

_engine = None
_engine_tried = False


def _get_engine():
    global _engine, _engine_tried
    if _engine_tried:
        return _engine
    _engine_tried = True
    try:
        from winrt.windows.globalization import Language
        from winrt.windows.media.ocr import OcrEngine

        lang = Language("ja")
        if OcrEngine.is_language_supported(lang):
            _engine = OcrEngine.try_create_from_language(lang)
    except Exception:  # noqa: BLE001
        _engine = None
    return _engine


def available() -> bool:
    return _get_engine() is not None


async def _recognize(png_bytes: bytes):
    from winrt.windows.graphics.imaging import BitmapDecoder
    from winrt.windows.storage.streams import DataWriter, InMemoryRandomAccessStream

    stream = InMemoryRandomAccessStream()
    writer = DataWriter(stream)
    writer.write_bytes(png_bytes)
    await writer.store_async()
    await writer.flush_async()
    writer.detach_stream()
    stream.seek(0)
    decoder = await BitmapDecoder.create_async(stream)
    bitmap = await decoder.get_software_bitmap_async()
    return await _get_engine().recognize_async(bitmap)


def read_text(frame_bgr: np.ndarray, region: Optional[Tuple[int, int, int, int]] = None,
              scale: float = 1.0) -> List[Line]:
    """画像（BGR）の文字を行ごとに読む。region=(x0,y0,x1,y1) で範囲を絞れる。座標は元画像の座標で返す。

    小さい文字は scale=2 などで拡大すると読みやすくなる。失敗しても例外は出さず [] を返す。
    """
    if _get_engine() is None:
        return []
    try:
        x0 = y0 = 0
        img = frame_bgr
        if region is not None:
            x0, y0, x1, y1 = region
            img = frame_bgr[y0:y1, x0:x1]
        if scale != 1.0:
            img = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        ok, buf = cv2.imencode(".png", img)
        if not ok:
            return []
        result = asyncio.run(_recognize(buf.tobytes()))
        lines: List[Line] = []
        for line in result.lines:
            words = list(line.words)
            if not words:
                continue
            xs0 = min(w.bounding_rect.x for w in words)
            ys0 = min(w.bounding_rect.y for w in words)
            xs1 = max(w.bounding_rect.x + w.bounding_rect.width for w in words)
            ys1 = max(w.bounding_rect.y + w.bounding_rect.height for w in words)
            # 日本語は単語の間に空白が入るので詰める
            text = "".join(w.text for w in words)
            box = (int(x0 + xs0 / scale), int(y0 + ys0 / scale), int(x0 + xs1 / scale), int(y0 + ys1 / scale))
            lines.append((text, box))
        return lines
    except Exception:  # noqa: BLE001
        return []
