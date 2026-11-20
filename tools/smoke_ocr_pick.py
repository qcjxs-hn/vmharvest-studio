"""Check read_region_text assembles text the way engine matching needs."""

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from studio.ocr_probe import read_region_text  # noqa: E402

# a valid all-black BGRA frame: 100x100
W, H = 100, 100
FRAME = b"\x00" * (W * H * 4)


class Block:
    def __init__(self, text, left, top, right, bottom):
        self.text, self.left, self.top, self.right, self.bottom = text, left, top, right, bottom


class FakeOcr:
    def __init__(self, blocks):
        self.blocks = blocks

    def recognize(self, png, width=0, height=0):
        return list(self.blocks)


# A button split into 3 blocks on one line must join with no separator:
# engine `text` is contains-matched, so a stray space/newline breaks it.
one_line = FakeOcr([
    Block("今天", 10, 100, 60, 130),
    Block("不再", 65, 101, 115, 131),
    Block("提示", 120, 99, 170, 129),
])
got = read_region_text(FRAME, 100, 100, None, ocr=one_line)
print("one line ->", repr(got))
assert got == "今天不再提示", got

# Out-of-order input still gets sorted left-to-right.
shuffled = FakeOcr([
    Block("提示", 120, 99, 170, 129),
    Block("今天", 10, 100, 60, 130),
    Block("不再", 65, 101, 115, 131),
])
assert read_region_text(FRAME, 100, 100, None, ocr=shuffled) == "今天不再提示"

# Two lines: concatenated, no newline.
two_lines = FakeOcr([
    Block("连接失败", 10, 50, 200, 80),
    Block("请重新登录", 10, 120, 220, 150),
])
got = read_region_text(FRAME, 100, 100, None, ocr=two_lines)
print("two lines ->", repr(got))
assert got == "连接失败请重新登录", got
assert "\n" not in got and " " not in got

# Empty OCR -> empty string, never an exception
assert read_region_text(b"", 100, 100, None, ocr=FakeOcr([])) == ""
assert read_region_text(b"", 100, 100, None, ocr=FakeOcr([Block("   ", 0, 0, 1, 1)])) == ""


class Boom:
    def recognize(self, *a, **k):
        raise RuntimeError("ocr down")


assert read_region_text(b"", 100, 100, None, ocr=Boom()) == ""

print("OCR PICK OK")
