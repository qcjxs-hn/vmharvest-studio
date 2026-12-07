"""跨游戏积木的参数样例。编辑器、积木库和功能说明共用同一份定义。"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Recipe:
    label: str
    purpose: str
    example: str
    defaults: dict
    fields: dict


RECIPES = {
    "identify_page": Recipe("识别当前页面", "用同一帧按顺序检查多种页面，命中后保存状态，可跳到指定流程项。",
        "大厅同时出现「背包」和「设置」时进入背包流程。断线时走重连流程。未知页面保存在 diagnostics。",
        {"states": [{"name": "大厅", "all": [{"text": "背包"}, {"text": "设置"}], "to": ""},
                    {"name": "断线", "all": [{"text": "重新连接"}], "to": ""}],
         "variable": "page", "unknown_to": "", "max_visits": 10},
        {"states": "页面列表，all 内的条件须全部命中，to 填流程项名称，留空继续", "variable": "保存页面名的变量",
         "unknown_to": "未知页出口，留空则保存现场并报错", "max_visits":"同一出口最多可跳几次，超过即报错"}),
    "anchor_action": Recipe("定位元素并在附近操作", "找到锚点后，把第二次查找、截图或读数限定在相对区域内。",
        "找到装备名后，在同一行右侧点「详情」。相对区域以锚点中心为原点，可填负数。",
        {"anchor": {"text": "装备名称"}, "relative": [0,-30,400,30], "operation": "tap", "target": {"text":"详情"},
         "variable":"value", "file":"detail.png"},
        {"anchor":"锚点条件", "relative":"相对区域 [左,上,右,下]", "operation":"tap 点击、read 读字、shot 截图",
         "target":"附近点击条件，空对象点相对区域中心", "variable":"读数保存到", "file":"截图文件名"}),
    "foreach_item": Recipe("遍历集合并执行流程", "把区域划分为行列，按可见条目标识去重，逐项运行操作。",
        "背包设为多行多列，横向卡片设为一行，竖向列表设为一列。每项点开、截图、返回，然后滑动或点下一页。",
        {"region":[40,100,640,620], "rows":4, "cols":3, "identity":"text", "include":{}, "scope":"inventory",
         "max_pages":10, "body":[{"op":"tap_item"},{"op":"wait","ms":500},{"op":"shot","file":"item_{item_id}.png"},{"op":"key","key":"back"},{"op":"wait","ms":500}],
         "next":[{"op":"swipe","from":[600,580],"to":[600,180],"ms":450},{"op":"wait","ms":600}]},
        {"region":"列表区域", "rows":"行数", "cols":"列数", "identity":"text 读单元格文字，image 用画面指纹（须另设空格判据）",
         "include":"单元格有效条件，空对象表示不筛选。可用颜色或文字排除未拥有或空白条目", "scope":"已采记录名称", "max_pages":"最多翻页数", "body":"逐项操作，item_id 可用于命名", "next":"翻页操作，可留空表示单页"}),
    "wait_stable": Recipe("等待画面变化并稳定", "先取基准帧，再触发操作。观察区变化并连续稳定后才继续。",
        "切换皮肤前取基准帧，把时钟和粒子区域加入 masks，模型稳定三帧后再截图。",
        {"region":[], "masks":[], "trigger":[], "require_change":True, "frames":3, "interval_ms":200,"threshold":0.015,"timeout_ms":10000},
        {"region":"观察区域，留空取全屏","masks":"忽略区域列表，使用画面绝对坐标","trigger":"取基准帧后执行的操作",
         "require_change":"等待偏离基准帧","frames":"连续稳定帧数","interval_ms":"采样间隔（毫秒）","threshold":"平均 RGB 差异阈值（0 到 1）","timeout_ms":"超时（毫秒）"}),
    "read_fields": Recipe("读取字段并保存为变量", "从指定区域读文字，可提取数字，再用于条件、去重和命名。",
        "把名称和等级分别存为 name、level，截图名可用 {name}_{level}.png。勾选输出可写入本地 fields.json。",
        {"fields":[{"name":"name","region":[100,100,400,145],"type":"text"},{"name":"level","region":[400,100,500,145],"type":"number"}],"output":False},
        {"fields":"字段列表，每项填写 name、region 和 type（text 或 number），optional 表示可缺省","output":"同时写入本次采集目录的 fields.json"}),
    "input_sequence": Recipe("悬停、拖拽和焦点导航", "按顺序执行输入，可按住保持、拖动，或逐次按键直到焦点条件成立。",
        "PC 将鼠标移到装备上显示提示，或设 focus 的 key 和 until 验证高亮。触屏可用长按或拖动。",
        {"actions":[{"op":"focus","key":"right","until":{"text":"详情"},"max":5,"ms":250}]},
        {"actions":"操作列表，例如 hover、hold、drag、focus。hold 使用 point 和 ms；拖动使用 from、to、ms"}),
    "capture_views": Recipe("平移、缩放与视角采集", "在起始视角截图，按指定操作移动视野，画面稳定后继续，重复视角即停。",
        "地图可拖动，车库可横向旋转，缩放可点游戏的加减按钮。可设置退出标志和最大视角数。",
        {"move":[{"op":"swipe","from":[600,380],"to":[320,380],"ms":450}],"region":[],"masks":[],
         "file":"view_{view}.png","max_views":8,"settle_ms":400,"threshold":0.015,"stop":{}},
        {"move":"每次切换视角的操作","region":"比较区域","masks":"排除动画区域","file":"各视角文件名模板",
         "max_views":"最多视角数","settle_ms":"切换后最短等待（毫秒）","threshold":"判断同一视角的差异阈值","stop":"完成条件，空对象表示只检查重复或上限"}),
    "checkpoint": Recipe("保存进度和恢复现场", "保存已采条目标识及选定变量，恢复后可以从列表首页重新扫描并跳过成功项。",
        "在遍历前放一块 resume，设置同名 scope 和回到列表页的 recovery。逐项操作成功后自动更新。也可放 save 单独存档。",
        {"mode":"resume","scope":"inventory","variables":[],"recovery":[]},
        {"mode":"resume 读取并开启逐项存档，save 写入当前进度","scope":"与集合记录名称相同","variables":"需要跨次恢复的变量名","recovery":"发现存档后回到列表的操作"}),
}
