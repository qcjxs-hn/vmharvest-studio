"""给三个游戏预置弹窗处理 + 突发失败兜底（写进 data/studio.json）。

只动 dismiss / failure，不碰流程、坐标和其它字段。
先备份一份 studio.json 再写，出问题能直接换回来。
"""

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from studio.model import FailureSetting, Workspace  # noqa: E402

PATH = ROOT / "data" / "studio.json"

#: 所有游戏通用的弹窗。只写**足够特别**的文字：
#: 单独一个「确定」绝不能当弹窗规则——那是正常流程里天天要点的按钮，
#: 一旦命中就会把该点的按钮当成弹窗提前点掉。
#:
#: 写法受引擎 ``rules._parse_dismiss`` 限制，实测只有这几种能过：
#: * 裸 match：``{"by": "ocr", "text": "关闭"}``      → 点这个字
#: * ``{"match": {...}, "press": "esc"}``              → 按模拟器映射键
#: * ``{"match": {...}, "key": "back"|"home"}``        → 安卓按键
#: * ``{"match": {...}, "tap": [x, y]}``               → 绝对整数像素坐标
#:
#: 注意：``{"match": {...}}`` 这种「有 match、没动作」的写法**会解析失败**
#: （引擎把整个 dict 当裸 match 解析，取不到 by）。要"点文字本身"必须写成裸 match。
#: 另外 match 之外不能再加任何键，注释也不行。
COMMON = [
    {"by": "ocr", "text": "今日不再提示"},
    {"match": {"by": "ocr", "text": "版本公告"}, "press": "esc"},
    {"match": {"by": "ocr", "text": "我知道了"}, "press": "esc"},
    {"by": "ocr", "text": "断线重连"},
    {"match": {"by": "ocr", "text": "网络异常"}, "press": "esc"},
    {"match": {"by": "ocr", "text": "重新登录"}, "press": "esc"},
]

#: 游戏专属的弹窗，按游戏 key 加在前面（优先级更高）
EXTRA = {
    "mhxzx": [
        {"match": {"by": "ocr", "text": "每日签到"}, "press": "esc"},
        {"match": {"by": "ocr", "text": "限时活动"}, "press": "esc"},
    ],
    "fengyan": [
        {"match": {"by": "ocr", "text": "烽烟公告"}, "press": "esc"},
        {"match": {"by": "ocr", "text": "赛季更新"}, "press": "esc"},
    ],
    "tlbbhj": [
        {"match": {"by": "ocr", "text": "怀旧公告"}, "press": "esc"},
        {"match": {"by": "ocr", "text": "新手礼包"}, "press": "esc"},
    ],
}

#: 突发失败兜底：窗口模式（generic）的两款游戏先开起来，
#: 模拟器那款依赖 mumu 自己的重连，就别乱回桌面重进了。
FAILURE = {
    "mhxzx": FailureSetting(guard_blank=True, guard_frozen=True, frozen_frames=3),
    "fengyan": FailureSetting(abort_after=2, relaunch=True, relaunch_rounds=1,
                              guard_blank=True, guard_frozen=True, frozen_frames=3),
    "tlbbhj": FailureSetting(abort_after=2, relaunch=True, relaunch_rounds=1,
                             guard_blank=True, guard_frozen=True, frozen_frames=3),
}


def main() -> None:
    backup = PATH.with_suffix(".json.bak-before-dismiss")
    if not backup.exists():
        shutil.copy2(PATH, backup)
        print("备份 →", backup)

    ws = Workspace()
    ws.load(PATH)
    for game in ws.games:
        rows = EXTRA.get(game.key, []) + COMMON
        # 去重：同一个匹配文字只留优先级最高的那条
        seen: set[str] = set()
        kept = []
        for row in rows:
            # 裸 match 直接有 text；带动作的藏在 match 里
            text = str((row.get("match") or row).get("text") or "")
            if text in seen:
                continue
            seen.add(text)
            kept.append(row)
        game.dismiss = kept
        game.failure = FAILURE.get(game.key, FailureSetting())
        print(f"{game.key}: {len(kept)} 条弹窗，failure={game.failure.as_dict()}")

    ws.save(PATH)
    # 回读确认真的落到文件里了
    check = Workspace()
    check.load(PATH)
    for game in check.games:
        all_rows = EXTRA.get(game.key, []) + COMMON
        want = len({str((r.get("match") or r).get("text") or "") for r in all_rows})
        assert len(game.dismiss) == want, (game.key, len(game.dismiss), want)
        errs = [i for i in game.validate() if i.level == "error"]
        assert not errs, (game.key, [(e.where, e.message) for e in errs])
    print("已写入并回读确认：", PATH)


if __name__ == "__main__":
    main()
