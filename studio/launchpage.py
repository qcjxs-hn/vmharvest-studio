"""把拾取的停止页面特征保存成不依赖本机路径的小图。"""

import base64
import io


def stop_page_from_snapshot(snapshot) -> dict:
    from PIL import Image, ImageStat
    from .dialogs import _image_to_png

    if not snapshot or not snapshot.is_usable:
        raise ValueError("没有可用画面，请还原启动器后重新拾取")
    with Image.open(io.BytesIO(_image_to_png(snapshot.image))) as frame:
        left, top, right, bottom = map(int, snapshot.shot_region)
        if not (0 <= left < right <= frame.width and 0 <= top < bottom <= frame.height):
            raise ValueError("拾取区域超出截图范围")
        crop = frame.crop((left, top, right, bottom)).convert("RGB")
        crop.thumbnail((256, 256), Image.Resampling.LANCZOS)
        if min(crop.size) < 8 or ImageStat.Stat(crop.convert("L")).stddev[0] < 4:
            raise ValueError("请框选此页面稳定、独有的文字或图案，避开空白、账号和动态内容")
        output = io.BytesIO()
        crop.save(output, "PNG")
        return {"image_png": base64.b64encode(output.getvalue()).decode("ascii"),
                "region": [left, top, right, bottom],
                "screen_size": [frame.width, frame.height], "threshold": 0.9}
