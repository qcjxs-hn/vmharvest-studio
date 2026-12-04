"""给 studio 界面用的 OCR 小工具：裁图识别、找目标文字框的中心。

用途
----
「相对位移」的基准是 **OCR 返回的文字框中心**，而那是用户眼睛读不出来
的东西。所以需要真的跑一次 OCR 把基准点算出来，用户再点一下目标控件，
差值就是该填的 offset——一次到位，不用猜数试错。

和引擎保持一致的两点：
1. **先裁区域再识别**。整图 OCR 会丢掉小字（实测「我已详细阅读并同意…」
   整图只认出最后一个「策」，裁出那一块才能整行认全）；
2. **坐标不缩放**。识别框本来就落在截图原始像素上，乘任何比例都会引入
   "误差随位置线性放大"的问题。
"""

from __future__ import annotations

import io
from typing import Iterable

#: 裁剪时四周留的余量，和引擎的 CROP_MARGIN 一致。框太紧会把字切掉半个。
CROP_MARGIN = 6


def crop_image_bytes(data: bytes, width: int, height: int,
                     region: Iterable[int] | None) -> tuple[bytes, int, int]:
    """把 BGRA 原始像素裁到 ``region``，返回 ``(png_bytes, dx, dy)``。"""
    left, top = 0, 0
    try:
        from PIL import Image
    except ImportError:
        return _encode_png(data, width, height), 0, 0

    if region:
        try:
            left = max(0, int(region[0]) - CROP_MARGIN)
            top = max(0, int(region[1]) - CROP_MARGIN)
            right = min(width, int(region[2]) + CROP_MARGIN)
            bottom = min(height, int(region[3]) + CROP_MARGIN)
        except (TypeError, ValueError, IndexError):
            left = top = 0
            right, bottom = width, height
        if right <= left or bottom <= top:
            left = top = 0
            right, bottom = width, height
    else:
        right, bottom = width, height

    # 字节数和宽高对不上就别硬喂给 PIL：frombuffer 会抛 ValueError，
    # 截屏偶尔拿回半帧（窗口刚变大/刚启动）时不能让上层崩溃。
    if len(data) < width * height * 4:
        return b"", 0, 0
    try:
        image = Image.frombuffer("RGBA", (width, height), data, "raw", "BGRA", 0, 1)
        crop = image.crop((left, top, right, bottom)).convert("RGB")
    except (ValueError, OSError):
        return b"", 0, 0
    buffer = io.BytesIO()
    crop.save(buffer, "PNG")
    return buffer.getvalue(), left, top


def _encode_png(data: bytes, width: int, height: int) -> bytes:
    """没有 PIL 时，退回"不裁"，但仍要把 BGRA 转成 PNG 交给 OCR。"""
    try:
        from PySide6.QtGui import QImage
    except ImportError:
        return b""
    image = QImage(data, width, height, width * 4, QImage.Format_RGB32)
    buffer = io.BytesIO()
    # QImage 不能直接写 bytes，用 Qt 的保存到 QBuffer
    try:
        from PySide6.QtCore import QBuffer, QByteArray

        array = QByteArray()
        buf = QBuffer(array)
        buf.open(QBuffer.WriteOnly)
        image.copy().save(buf, "PNG")
        buf.close()
        return bytes(array.data())
    except Exception:  # noqa: BLE001
        return b""


def locate_text(data: bytes, width: int, height: int,
                needle: str, region: Iterable[int] | None = None,
                ocr=None) -> tuple[int, int, int, int] | None:
    """在画面里找 ``needle``，返回命中文字框在**整图**里的 ``(l, t, r, b)``。"""
    if not needle:
        return None
    png, dx, dy = crop_image_bytes(data, width, height, region)
    if not png:
        return None
    if ocr is None:
        ocr = _service_ocr()
    if ocr is None:
        return None
    try:
        blocks = ocr.recognize(png, width, height)
    except Exception:  # noqa: BLE001 —— OCR 挂了就当没找到
        return None
    want = _norm(needle)
    hits = []
    for block in blocks:
        if want and want in _norm(getattr(block, "text", "")):
            hits.append(block)
    if not hits:
        # 「包含」匹配也失败时，退一步只比前 4 个字（OCR 可能把后半段切走）
        short = want[:4]
        if short:
            for block in blocks:
                if short in _norm(getattr(block, "text", "")):
                    hits.append(block)
    if not hits:
        return None
    hits.sort(key=lambda b: (b.top, b.left))
    b = hits[0]
    return (int(b.left) + dx, int(b.top) + dy, int(b.right) + dx, int(b.bottom) + dy)


def text_block_centre(data: bytes, width: int, height: int,
                      needle: str, region: Iterable[int] | None = None,
                      ocr=None) -> tuple[int, int] | None:
    """找 ``needle`` 并返回它在整图里的框中心。"""
    box = locate_text(data, width, height, needle, region, ocr)
    if box is None:
        return None
    return ((box[0] + box[2]) // 2, (box[1] + box[3]) // 2)


def read_region_text(data: bytes, width: int, height: int,
                     region: Iterable[int] | None = None,
                     ocr=None) -> str:
    """把框里的字**读出来**，用于「框一下就把文字填进输入框」。

    跟 :func:`locate_text` 的方向相反：那边是「我知道字、找它在哪」，
    这里是「我只知道位置、字是什么让 OCR 说」。

    多行会按阅读顺序拼起来（先上后下、同一行先左后右），
    拼的时候不加分隔符——脚本里的 ``text`` 是**包含匹配**，
    带换行/空格反而会让它在引擎里永远匹配不上。

    ``data`` 是 **BGRA 原始像素**（``grab_client_bytes`` 的产物）。
    如果手上已经是 PNG（比如从拾取器带回来的 QImage 编码出来的），
    请用 :func:`read_png_region_text`，别把 PNG 往这里塞——
    长度对不上会被当成"裁不出来"直接返回空串，看起来就像 OCR 认不出字。
    """
    png, _dx, _dy = crop_image_bytes(data, width, height, region)
    if not png:
        return ""
    return _read_png_text(png, ocr)


def read_png_region_text(png: bytes, region: Iterable[int] | None = None,
                         ocr=None) -> str:
    """从 **PNG 字节**里裁一块并把字读出来。

    框选识别走这条：拾取器给回来的是一张已经编码好的 PNG，
    再按截图坐标裁一次即可，不用（也不能）当成原始像素处理。
    """
    if not png:
        return ""
    if region:
        png = _crop_png(png, region)
        if not png:
            return ""
    return _read_png_text(png, ocr)


def _crop_png(png: bytes, region: Iterable[int]) -> bytes:
    """按 ``[左, 上, 右, 下]`` 裁一块 PNG，四周留 ``CROP_MARGIN`` 余量。"""
    try:
        from PIL import Image
    except ImportError:
        return png          # 没有 PIL 就整张丢给 OCR，靠它自己找回字
    try:
        left, top, right, bottom = (int(v) for v in region)
    except (TypeError, ValueError):
        return png
    try:
        image = Image.open(io.BytesIO(png)).convert("RGB")
    except (ValueError, OSError):
        return b""
    width, height = image.size
    box = (max(0, left - CROP_MARGIN), max(0, top - CROP_MARGIN),
           min(width, right + CROP_MARGIN), min(height, bottom + CROP_MARGIN))
    if box[2] <= box[0] or box[3] <= box[1]:
        return b""
    buffer = io.BytesIO()
    _trimmed = image.crop(box)
    _trimmed.save(buffer, "PNG")
    return buffer.getvalue()


def _read_png_text(png: bytes, ocr=None) -> str:
    if ocr is None:
        ocr = _service_ocr()
    if ocr is None:
        return ""
    try:
        blocks = ocr.recognize(png, 0, 0)
    except Exception:  # noqa: BLE001 —— OCR 挂了就当没读到
        return ""
    rows = [b for b in blocks if str(getattr(b, "text", "")).strip()]
    if not rows:
        return ""
    # 先按纵向分组（同一行），再在行内按左到右拼
    rows.sort(key=lambda b: (int(b.top), int(b.left)))
    heights = [max(1, int(b.bottom) - int(b.top)) for b in rows]
    line_height = max(1, sum(heights) // len(heights))
    lines: list[list] = []
    for block in rows:
        if lines:
            last_top = min(int(b.top) for b in lines[-1])
            if abs(int(block.top) - last_top) < line_height * 0.6:
                lines[-1].append(block)
                continue
        lines.append([block])
    pieces = []
    for line in lines:
        line.sort(key=lambda b: int(b.left))
        pieces.append("".join(str(b.text).strip() for b in line))
    return "".join(pieces)


def bright_ratio_of(window_title: str, region: Iterable[int],
                    threshold: int = 120) -> float | None:
    """截游戏客户区，量 ``region`` 里亮度 ≥ ``threshold`` 的像素占比。

    用于"复选框是不是空心的"这种判断：实测一个未勾选的复选框，边框是
    亮度 ~98 的浅色、**框内是亮度 0~28 的深色**，所以阈值取 120 时
    未勾选占比接近 0、勾选后明显上升，两种状态分得很开。
    """
    try:
        from .picker import find_game_window, grab_client_bytes
    except ImportError:
        return None
    hwnd = find_game_window(window_title)
    if not hwnd:
        return None
    grabbed = grab_client_bytes(hwnd)
    if grabbed is None:
        return None
    data, width, height = grabbed
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        left = max(0, int(region[0]))
        top = max(0, int(region[1]))
        right = min(width, int(region[2]))
        bottom = min(height, int(region[3]))
        if right <= left or bottom <= top:
            return None
        image = Image.frombuffer("RGBA", (width, height), data, "raw", "BGRA", 0, 1)
        crop = image.convert("L").crop((left, top, right, bottom))
        pixels = list(crop.getdata())
    except Exception:  # noqa: BLE001
        return None
    if not pixels:
        return None
    return sum(1 for value in pixels if value >= threshold) / len(pixels)


def _norm(text: str) -> str:
    """归一化：去掉空白和常见全角标点，减少 OCR 断行带来的假差异。"""
    keep = []
    for ch in str(text or ""):
        if ch.isspace():
            continue
        keep.append(ch)
    return "".join(keep)


def _service_ocr():
    """拿到 studio 配置里那个 OCR 服务地址，建一个可用的识别器。"""
    try:
        from .model import Settings
        import urllib.request
        import json
        import base64

        settings = _load_settings()
        url = (getattr(settings, "ocr_url", "") or "").strip() if settings else ""
        if not url:
            return None

        class _HttpOcr:
            name = "studio-http"

            def recognize(self, png: bytes, width: int = 0, height: int = 0):
                body = json.dumps({
                    "image": base64.b64encode(png).decode("ascii"),
                }).encode()
                request = urllib.request.Request(
                    url.rstrip("/") + "/ocr/json", data=body,
                    headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(request, timeout=30) as response:
                    payload = json.loads(response.read().decode("utf-8", "replace"))
                return _parse(payload)

        return _HttpOcr()
    except Exception:  # noqa: BLE001
        return None


def _parse(payload):
    """把 OCR 服务的响应转成带 left/top/right/bottom 的简单对象。"""
    class _Block:
        __slots__ = ("text", "left", "top", "right", "bottom", "score")

        def __init__(self, text, left, top, right, bottom, score):
            self.text = text
            self.left = left
            self.top = top
            self.right = right
            self.bottom = bottom
            self.score = score

    out = []
    if not isinstance(payload, dict):
        return out
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    lines = data.get("lines") if isinstance(data, dict) else None
    if not isinstance(lines, list):
        return out
    for item in lines:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        box = item.get("bbox")
        if not text or not isinstance(box, list) or len(box) < 4:
            continue
        try:
            l, t, r, b = (int(float(v)) for v in box[:4])
        except (TypeError, ValueError):
            continue
        try:
            score = float(item.get("score") or 0.0)
        except (TypeError, ValueError):
            score = 0.0
        out.append(_Block(text, l, t, r, b, score))
    return out


def list_texts(data: bytes, width: int, height: int,
               region: Iterable[int] | None = None,
               ocr=None) -> list[str]:
    """列出画面某块区域里认出来的文字，按阅读顺序（上→下、左→右）。

    给「轮完再点」的**拾取**用：作者框一下区域，直接从里面挑一个名字，
    不用手打、也不会打错字。

    识别不到（没配 OCR 地址 / 服务没起 / 图是空的）就返回空列表——
    调用方据此退回手动输入，不报错。
    """
    png, _dx, _dy = crop_image_bytes(data, width, height, region)
    if not png:
        return []
    if ocr is None:
        ocr = _service_ocr()
    if ocr is None:
        return []
    try:
        blocks = ocr.recognize(png, width, height)
    except Exception:  # noqa: BLE001 —— OCR 挂了就当没认出来
        return []
    seen: list[str] = []
    ordered = sorted(
        (b for b in blocks if getattr(b, "text", "").strip()),
        key=lambda b: (getattr(b, "top", 0) // 20, getattr(b, "left", 0)))
    for block in ordered:
        text = str(getattr(block, "text", "")).strip()
        if text and text not in seen:
            seen.append(text)
    return seen


def _load_settings():
    """读 studio 当前工作区的 OCR 地址（读 data/studio.json 里的 settings）。"""
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    for candidate in (root / "data" / "studio.json", root / "studio.json"):
        try:
            if candidate.is_file():
                raw = json.loads(candidate.read_text(encoding="utf-8-sig"))
                settings = raw.get("settings") or {}
                return type("S", (), {"ocr_url": settings.get("ocr_url") or ""})()
        except (OSError, ValueError):
            continue
    return None
