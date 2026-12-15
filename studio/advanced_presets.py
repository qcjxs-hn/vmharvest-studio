"""跨游戏积木的参数样例。编辑器、积木库和功能说明共用同一份定义。"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Recipe:
    label: str
    purpose: str
    example: str
    defaults: dict
    fields: dict


WINDOW_CHOICES = {
    "operation": [("读取当前窗口状态", "state"), ("切换后续截图方式", "capture"),
                  ("切换后续键鼠方式", "input"), ("激活绑定窗口", "activate"), ("最小化", "minimize"), ("还原", "restore"),
                  ("最大化", "maximize"), ("枚举可见窗口", "list")],
    "source": [("自动（PrintWindow → BitBlt）", "auto"), ("后台自动（WGC / PrintWindow）", "background"), ("窗口绘制（PrintWindow）", "printwindow"),
               ("窗口 DC（BitBlt）", "bitblt"), ("Windows 图形捕获（WGC）", "wgc"),
               ("DirectX 桌面复制（DXGI，前台客户区）", "dxgi"), ("前台桌面客户区（GDI）", "desktop")],
    "background_first": [("Windows 图形捕获（WGC）", "wgc"), ("窗口绘制（PrintWindow）", "printwindow")],
    "background_fallback": [("切换并记住当前窗口可用的方式", "remember"),
                            ("切换，下次从首选方式开始", "retry"), ("报错并停止取图", "stop")],
    "input": [("自动选择", "auto"), ("优先后台窗口消息", "post"), ("前台系统输入", "send")],
    "format": [("BMP 24 位", "bmp"), ("GIF 动画", "gif")],
}

RECIPES = {
    "qr_capture": Recipe("扫码截图回传", "扫码登录时框选二维码，供调度器立即读取。独立于业务截图和 OCR 属性。",
        "仅用于 PC 扫码任务（login_mode=qr）。先等二维码显示，再框选含白边的区域。"
        "调度器取图后继续下一步。请接「等画面出现文字」确认登录，再上报 scan_confirmed。",
        {"region": [], "timeout": 120}, {}),
    "icon_property": Recipe("图标识别返回属性", "框选一个图标位置，按样本匹配一个值，写入 OCR 属性 properties。",
        "自定义属性名和 Key，为每个样本填写返回值。支持同一值多个样本，未命中或难以区分时不猜测。",
        {"region": [], "fieldKey": "", "fieldName": "", "samples": [], "similarity": 90, "required": True}, {}),
    "select_slot": Recipe("按任务序号选角色", "在一排等距位置中，点击任务指定的角色、卡片或列表项。",
        "框住全部位置，让每格中心对准可点击处。横排从左到右，竖排从上到下，序号从 1 开始。例如 role_slot 为 2 时点第二位。",
        {"region": [], "direction": "horizontal", "count": 3, "field": "role_slot"},
        {"region": "全部位置的区域", "direction": "排列方向", "count": "位置总数", "field": "任务字段名"}),
    "assess_action": Recipe("学习判断操作结果（PC）", "对照操作前后两张图，判断成功、未成功、加载中或未知。每个积木可维护自己的样本。",
        "在已有操作两侧各放一块，使用相同的操作名称。前一块选「记录操作前画面」，后一块选「判断结果」。"
        "第一次可选「只采样」并设置等待时长，超时后从本次采集的 diagnostics/outcome_* 导入 before.png 和 after.png。"
        "在后一块中选取能区分状态的小区域，保持游戏分辨率和样本裁切区域一致。每种状态分别标注不同任务的训练对和验证对。"
        "只有验证达标、没有误判成功且成绩没有下降的候选模型才能生效。保存并发布流程后采集端随版本更新。"
        "连续确认成功才继续下一步。其余状态等到超时才走指定出口，留空则报错。重试应回到记录前画面的步骤。",
        {"mode":"check","slot":"操作结果","region":[],"learning":{},"timeout_ms":3000,"interval_ms":250,
         "confirm_frames":2,"save_pair":True,"failure_to":"","unknown_to":"","max_visits":3},
        {"mode":"用途","slot":"操作名称（前后两块保持一致）","region":"判断区域","learning":"样本与模型",
         "timeout_ms":"最多观察毫秒","interval_ms":"观察间隔毫秒","confirm_frames":"连续成功帧数",
         "save_pair":"保存未确认的画面对","failure_to":"未成功时跳到","unknown_to":"加载超时、未知或采样后的出口","max_visits":"同一出口跳转上限"}),
    "screen_query": Recipe("图色与文字定位（PC）", "在游戏窗口或样图上取色、截模板、框选区域，先试查，再让流程查找或点击。",
        "可以只查右下角的「续费」，保存 hit_text、hit_x、hit_y，或返回所有命中的列表。"
        "RGB 和 HSV 可混合，多个候选色用 | 分隔，每个点最多 10 色。RGB 偏色示例 9F2E3F-020202，HSV 示例 20.30.20-0.0.20。"
        "多点找色的每个偏移点都须满足。找图支持多个透明 PNG，返回图标中心。文字留空读取区域内全部文字。"
        "点阵词库支持导入明文 TXT（点阵HEX$文本$参数$高度）和框选学习。导入时可预览字形，旧库可选固定 11 行点阵。每个积木可混用十个词库。词库可导出为口令加密文件，发布流程中内嵌可读取的词条。"
        "hit_count 是实际返回的数量，受上限限制。取色和均色另有 hit_rgb、hit_hsv。命中后点击可单独勾选。",
        {"mode":"color", "region":[], "colors":"FFFFFF", "points":[], "templates":[], "text":"",
         "point":[0,0], "exact":False, "ocr_colors":"", "background":False, "similarity":100,
         "banks":[], "direction":"tl", "limit":1, "variable":"hit", "click":False, "required":False}, {}),
    "window_control": Recipe("窗口控制与截图方式（PC）", "操作本次任务已绑定的游戏窗口，也可以查询可见窗口。",
        "在第一张截图前设置截图方式，后续通过本流程窗口通道取图的 OCR、找色和截图都会使用该方式。"
        "窗口可能被盖住时选「后台自动」，可选首选方式和失败处理。切换只在接口报错时触发。WGC 可设置等帧超时和是否捕获鼠标。"
        "DXGI 复制显示器上实际可见的画面，按目标客户区裁剪，会包含遮挡物。显示器可选跟随窗口或指定序号，目标须在前台并完整位于一块未旋转的屏幕内。"
        "DXGI 首帧全黑时可继续取图，最多补取帧数由你设置。达到帧数或超时仍全黑时保留已取得的黑图。要记录首次黑屏可关闭此项。"
        "后台窗口最小化时请先还原，部分游戏暂停渲染时可能返回静止帧或黑图。"
        "键鼠可选自动、优先窗口消息、前台输入。HID 绑定和特殊按键沿用设备策略。"
        "读取状态后，window_title、window_width、window_height、window_minimized 等变量可供后续使用。",
        {"operation":"state", "source":"auto", "input":"auto", "variable":"window",
         "background_first":"wgc", "background_fallback":"remember", "timeout_ms":4000,
         "cursor_capture":False, "monitor_index":0, "retry_black":True, "black_retry_frames":6},
        {"operation":"窗口操作", "source":"截图方式", "background_first":"后台首选方式",
         "background_fallback":"首选方式失败时", "timeout_ms":"等帧超时", "cursor_capture":"WGC 捕获鼠标指针",
         "monitor_index":"DXGI 显示器序号", "retry_black":"首帧全黑时继续取图", "black_retry_frames":"全黑时最多补取",
         "input":"键鼠方式", "variable":"保存结果的变量"}),
    "frame_export": Recipe("保存区域位图或动画（PC）", "将指定区域保存到本次采集目录，支持 24 位 BMP 和多帧 GIF。",
        "用 GIF 记录按钮点击后的连续画面。区域留空取整张图。文件保存到本地，业务交付图片沿用原有截图积木。",
        {"format":"bmp", "file":"capture", "region":[], "frames":5, "interval_ms":250},
        {"format":"文件格式", "file":"文件名（自动补扩展名）", "region":"保存区域",
         "frames":"GIF 帧数（2–60）", "interval_ms":"GIF 帧间隔（毫秒）"}),
    "image_collage": Recipe("按截图大类拼图", "每个截图大类单独计数，超过门槛只交付一张拼图。其余分类按原图交付。",
        "例如门槛 5、每行 4 张，6 张背包图拼成两行。OCR 仍逐张读取原图，失败现场单独交付。"
        "放在会执行的流程中，交付时统一处理。多条规则同时适用时使用最后执行的一条。"
        "按文件名中的数字顺序排列，等比缩放。单张拼图最长边 8192 像素，总面积最多约 420 万像素。",
        {"group": "", "threshold": 5, "columns": 3, "width": 640, "fill": "solid", "color": "#20242c"},
        {"group": "适用截图大类", "threshold": "超过多少张开始拼图", "columns": "每行张数",
         "width": "每格目标宽度（像素）", "fill": "末行空位", "color": "背景颜色"}),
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
         "next":[{"op":"swipe","from":[600,580],"to":[600,180],"ms":450},{"op":"wait","ms":600}],
         "detail_mode":False, "skip_locked":True, "dedup_names":True, "stop_locked":False,
         "reference":[1280,720], "row_pitch":100.0, "card_height":96, "lock_marker":[],
         "selection_color":"#fff7ce", "detail_name":[], "quality_hsv":[], "quality_box":[], "quality_coverage":1.0,
         "detail_file":"detail_{n}.png", "overview_file":"overview_{n}.png",
         "settle_ms":400, "detail_timeout_ms":3000},
        {"region":"列表区域", "rows":"行数", "cols":"列数", "identity":"text 读单元格文字，image 用画面指纹（须另设空格判据）",
         "include":"单元格有效条件，空对象表示不筛选。可用颜色或文字排除未拥有或空白条目", "scope":"已采记录名称", "max_pages":"最多翻页数", "body":"逐项操作，item_id 可用于命名", "next":"翻页操作，可留空表示单页",
         "detail_mode":"逐项点开原页详情（PC）","skip_locked":"跳过中心有锁的条目","dedup_names":"相同详情名称只保存一次",
         "stop_locked":"完整可见行全部带锁时停止翻页","reference":"配置区域时的基准宽、高",
         "row_pitch":"相邻两行顶部的距离（像素）","card_height":"完整卡片高度（像素）",
         "lock_marker":"锁图标的多点样本 [相对 x, 相对 y, #RRGGBB]，与滚动连拍的结束标记通用",
         "selection_color":"选中卡片上边或左边的高亮颜色","detail_name":"详情名称区域",
         "quality_hsv":"品质色，可填多组 [最低色相°, 最高色相°, 最低饱和度%, 最低亮度%]，留空读取所有品质",
         "quality_box":"卡片内品质取色范围 [左, 上, 右, 下]，每边按 0–1000 填写。留空则在详情名称取色",
         "quality_coverage":"取色区域中品质色的最低占比 (%)","detail_file":"合格详情图文件名（含 {n}）",
         "overview_file":"列表截图文件名（含 {n}）","settle_ms":"点击后最少等待毫秒数","detail_timeout_ms":"确认详情的超时毫秒数"}),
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
