"""页面：功能说明 / 帮助。

点左边的「功能说明」进来，右边按主题分块：每个功能配一张示意图 + 操作步骤 +
常见问题。图都是矢量现画的（diagrams.py），不依赖图片文件。
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea,
                               QSizePolicy, QVBoxLayout, QWidget)

from .advanced_presets import RECIPES
from .presets import PRESETS, PRESET_GROUPS
from . import diagrams
from .widgets import Card, Separator, hbox

TOPICS = [
    ("start", "快速上手", "5 分钟走完一遍：配 → 拖 → 发"),
    ("flow", "流程编排", "拖拽换顺序、禁用、设为默认"),
    ("params", "改这一步的参数", "既要通用又要能改：识别什么、在哪找"),
    ("sms", "验证码怎么填", "不是配死的值：运行时取码，别填数字"),
    ("presets", "通用积木", "识别、遍历、字段、视角和进度恢复"),
    ("keymap", "键位映射", "keymap 坐标 与 键盘键"),
    ("publish", "发布到 app", "脚本热更包怎么生成"),
    ("stats", "数据看板", "查看积木成功率、耗时和导出统计"),
    ("ocr", "OCR 模式", "内置 / 远程 / 关闭，随推送生效"),
    ("modes", "两种发键方式", "key-post 还是 key-window"),
    ("faq", "常见问题", "删不掉 / 推送被拒 / 没图"),
]


class TopicButton(QPushButton):
    def __init__(self, key: str, label: str, sub: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.key = key
        self.setObjectName("NavItem")
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(46)
        self.setText(f"  {label}")
        self.setToolTip(sub)


class Section(QWidget):
    """一个说明块：标题 + 一段话 + 可选示意图 + 步骤 + 提示。"""

    def __init__(self, title: str, intro: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.layout.setSpacing(10)
        head = QLabel(title)
        head.setObjectName("CardTitle")
        font = QFont()
        font.setPixelSize(16)
        font.setBold(True)
        head.setFont(font)
        self.layout.addWidget(head)
        body = QLabel(intro)
        body.setObjectName("Muted")
        body.setWordWrap(True)
        body.setTextFormat(Qt.RichText)
        body.setOpenExternalLinks(False)
        self.layout.addWidget(body)
        self._body = body

    def add_image(self, pixmap) -> None:
        # 用固定尺寸的容器包住，避免 QLabel 在 QVBoxLayout 里被纵向拉伸留白
        holder = QWidget()
        holder.setFixedHeight(int(pixmap.height() / pixmap.devicePixelRatio()) + 2)
        holder.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        label = QLabel(holder)
        label.setPixmap(pixmap)
        label.setScaledContents(False)
        label.setGeometry(0, 0, int(pixmap.width() / pixmap.devicePixelRatio()),
                          holder.height())
        label.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.layout.addWidget(holder)

    def add_steps(self, items: list[tuple[str, str]]) -> None:
        host = QWidget()
        col = QVBoxLayout(host)
        col.setContentsMargins(0, 4, 0, 0)
        col.setSpacing(8)
        for number, (head, detail) in enumerate(items, start=1):
            row = QHBoxLayout()
            row.setSpacing(10)
            badge = QLabel(str(number))
            badge.setFixedSize(22, 22)
            badge.setAlignment(Qt.AlignCenter)
            badge.setStyleSheet(
                "background: rgba(123,97,255,0.22); border: 1px solid rgba(123,97,255,0.6);"
                "border-radius: 11px; font-size: 11px; font-weight: 700; color: #B9A8FF;")
            row.addWidget(badge, 0, Qt.AlignTop)
            text = QLabel(f"<b>{head}</b><br><span style='color:#8B9AB5'>{detail}</span>")
            text.setWordWrap(True)
            text.setTextFormat(Qt.RichText)
            row.addWidget(text, 1)
            col.addLayout(row)
        self.layout.addWidget(host)

    def add_note(self, text: str, color: str = "#22D3EE") -> None:
        label = QLabel(text)
        label.setWordWrap(True)
        label.setTextFormat(Qt.RichText)
        label.setStyleSheet(
            f"background: rgba(34,211,238,0.08); border-left: 3px solid {color};"
            "border-radius: 6px; padding: 9px 12px; color: #C6D2E4;")
        self.layout.addWidget(label)


class HelpPage(QWidget):
    goto = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._topic_buttons: dict[str, TopicButton] = {}
        self._sections: dict[str, QWidget] = {}
        self._build()

    # ------------------------------------------------------------------
    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        body = QHBoxLayout()
        body.setContentsMargins(26, 20, 26, 20)
        body.setSpacing(18)

        # 左侧目录
        nav_card = Card("", "")
        nav_card.body.setContentsMargins(10, 12, 10, 12)
        nav_card.setFixedWidth(210)
        nav_title = QLabel("功能说明")
        nav_title.setObjectName("CardTitle")
        nav_card.add(nav_title)
        nav_hint = QLabel("点主题跳到对应章节")
        nav_hint.setObjectName("Dim")
        nav_card.add(nav_hint)
        for key, label, sub in TOPICS:
            button = TopicButton(key, label, sub)
            button.clicked.connect(lambda _c=False, k=key: self.scroll_to(k))
            nav_card.add(button)
            self._topic_buttons[key] = button
        nav_card.body.addStretch(1)
        body.addWidget(nav_card)

        # 右侧内容
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        self.scroll = scroll
        host = QWidget()
        col = QVBoxLayout(host)
        col.setContentsMargins(0, 0, 10, 0)
        col.setSpacing(22)
        scroll.setWidget(host)
        body.addWidget(scroll, 1)
        outer.addLayout(body, 1)

        self._build_sections(col)
        col.addStretch(1)

    # ------------------------------------------------------------------
    def _add(self, col: QVBoxLayout, key: str, section: Section) -> None:
        card = Card("", "")
        card.body.setContentsMargins(20, 18, 20, 18)
        card.add(section)
        self._sections[key] = card
        col.addWidget(card)

    def _build_sections(self, col: QVBoxLayout) -> None:
        # --- 快速上手 ---
        start = Section(
            "快速上手：配 → 拖 → 发",
            "配置应用只做三件事：告诉它<b>去哪个游戏、怎么点、点什么</b>，然后把它送到设备上。"
            "下面这张图就是完整链路。")
        start.add_image(diagrams.workflow_diagram())
        start.add_steps([
            ("配游戏", "「游戏」页填包名、分辨率、区服；换游戏就是复制一份改这几个字段。"),
            ("配键位", "「键位映射」页把按钮位置记成 <code>名字 → 坐标</code>，流程里按名字点。"),
            ("拖流程", "「流程编排」页从左栏把积木拖进中间，拖动卡片换执行顺序。"),
            ("校验", "「发布推送」页会自动校验；有 error 就拒绝下发，避免坏配置上设备。"),
            ("推送", "选目标点推送：手机 app 走脚本热更，桌面走 exe 规则包。"),
        ])
        start.add_note(
            "<b>最短路径</b>：打开就是梦幻新诛仙的可用示例 → 直接去「发布推送」点「推送」，"
            "就能在 app 上看到效果。先跑通，再改。")
        self._add(col, "start", start)

        # --- 流程编排 ---
        flow = Section(
            "流程编排：积木拖进流程，上下拖动换顺序",
            "左侧是<b>积木库</b>（「怎么开背包」），中间是<b>流程</b>（「这次要开哪几个」）。"
            "同一个积木可以被多条流程复用，所以「这个游戏要背包+外观，下一个只要背包」"
            "只是两份清单的差别。")
        flow.add_image(diagrams.drag_diagram())
        flow.add_steps([
            ("拟人操作节奏", "在流程编排顶部拖动滑条，最左端关闭。向右每格增加 0.1 秒最短间隔，最高 2 秒。"
                         "连续输入过快时，采集端补足剩余间隔，并在这段补时上浮动最多 20%。"
                         "例如设为 1 秒，连续两次点击通常间隔 1 到 1.2 秒；如果识图已经用了 1 秒，下次可直接点击。"
                         "按游戏保存，重新发布后，PC 和安卓采集端在下次任务中生效。"),
            ("自然点击和按键", "当前游戏可单独开启。OCR 文字或检测框提供边界时，落点靠近上一次接触位置并留在框内。"
                        "精确坐标沿用流程设定。PC 普通前台鼠标先移动再点，后台窗口接收移动和点击，手机直接触碰。"
                        "「操作参数」可调轻按时长，适用于普通 PC 鼠标、映射键和手机轻触。"),
            ("自适应滚动", "滚动连拍沿积木配置的方向和距离起步，根据已拥有物品的颜色分布、前后两屏实际移动量缩短下一次滚动。"
                        "缺少判断依据时沿用配置距离。列表区域稳定后才保存；结束标记、首项标记和最大张数仍由积木决定。"),
            ("操作后确认画面", "按键积木先看停止条件，已经达到就跳过。操作后观察指定区域，目标出现并稳定才继续。"
                         "目标持续缺席且画面稳定时，按积木配置的次数重试；画面一直变化则报告超时。"
                         "点击积木可配置预期画面。观察间隔与稳定帧数在「操作参数」中调整，超时在积木中调整。"),
            ("拖积木进流程", "从积木库拖到中间的虚线框。拖到某张卡片的<b>上半部分</b> → 插到它前面；"
                          "拖到空白 → 追加到末尾（有青色插入线）。"),
            ("换顺序", "按住卡片上下拖，或点卡片右侧 <b>↑ ↓</b> 微调。"),
            ("临时禁用", "点卡片上的 <b>×</b>，这一步保留但不执行（灰化显示），方便对比两种编排。"),
            ("改这一步的参数", "<b>双击卡片</b>打开「流程项参数」，改<b>本流程这一次</b>怎么执行"
                          "（识别文字、区域、置信度、产出图、等待、失败策略）。"
                          "<b>不碰积木库</b>，其它流程不受影响。"),
            ("右键", "积木库右键：添加到当前流程 / 编辑母版 / 重命名 / <b>删除积木</b>；"
                   "流程卡片右键：参数覆盖 / 编辑积木定义 / 从流程移除 / 上移下移 / 启用禁用。"),
            ("多选与复制", "单击 = 单选；<b>Ctrl+点击</b> 加选（再点一次取消）、"
                     "<b>Shift+点击</b> 连选一段、<b>Ctrl+A</b> 全选、<b>Esc</b> 取消选择。<br>"
                     "<b>Ctrl+C</b> 复制选中项 → 切到另一个流程 → <b>Ctrl+V</b> 粘贴；"
                     "跨流程、跨游戏都行，粘贴时会保留每项的名字和参数覆盖。<br>"
                     "<b>Delete</b> 批量删除选中项。"),
            ("删除流程", "流程标签右键 → 删除这个流程（至少留一条）。"),
        ])
        flow.add_note(
            "<b>积木库 vs 流程项，分工不同</b><br>"
            "· <b>积木库那块</b>＝这个积木「是什么」（动作类型、默认识别什么）。<b>只有一份</b>，"
            "改它会影响所有流程，所以库里的名字和定义不该被流程改动。<br>"
            "· <b>流程里的那一项</b>＝这次「想做什么」（点哪段文字、在哪个区域、等多久）。"
            "同一个积木在 A 流程可以识别「登录」，在 B 流程识别「背包」，积木 id 没变，它还是那块积木。", "#22D3EE")
        flow.add_note(
            "<b>动作类型不允许在流程里改</b>：点击就是点击，截图就是截图。"
            "引擎在加载期就会拒绝把 <code>tap</code> 覆盖成 <code>swipe</code>——"
            "否则积木 id 所声明的含义就不成立了。要换动作，请用另一块积木。", "#F59E0B")
        flow.add_note(
            "<b>默认流程 vs 正在编辑</b>：点标签只是切过去改，<b>不动默认</b>；"
            "推送时用的是「默认流程」。想换就点画布上的 <b>设为默认</b>，"
            "标题旁胶囊会显示 <code>默认·推送用</code> / <code>非默认</code>。"
            "新建的空流程不会自动变默认——否则一推送就把能用的流程换没了。", "#F59E0B")
        self._add(col, "flow", flow)

        # --- 改这一步的参数 ---
        params = Section(
            "改这一步的参数：通用积木，但不能只会一种用法",
            "「OCR 限定区域点击」是一个<b>通用能力</b>：在某块区域里找文字、找到就点。"
            "它本身不该叫「短信登录」——那是<b>这一次的用途</b>，不是积木的定义。<br><br>"
            "所以同一个积木，在 A 流程可以识别「登录」，在 B 流程识别「背包」，"
            "<b>积木 id 不变</b>，它还是那块积木。区别只在「这次的参数」。")
        params.add_steps([
            ("双击流程卡片", "打开「流程项参数」。顶部会列出这块积木<b>实际会做什么</b>"
                        "（比如「点击 / 按键：文字「确定」@[150,700,570,900]」），一眼看到默认值。"),
            ("本次识别文字", "这块 OCR 积木<b>这一次</b>找哪段文字。留空 = 用积木默认（如「确定」）。"),
            ("本次限定区域", "这一次在哪块区域找，写 <code>左,上,右,下</code>。"
                        "缩小区域既快又不容易误点同名的按钮。"),
            ("本流程里叫", "只是这条流程里的显示名，比如「短信登录」。"
                      "方便你看懂这条流程在干什么，<b>不影响积木库</b>。"),
            ("其它执行参数", "产出文件名、点完等多久、找不到时怎么办、裁切/遮罩、前置条件——"
                        "都只影响本流程这一次。"),
        ])
        params.add_note(
            "<b>推出去是什么样</b>：流程项写成对象，参数放在 <code>overrides</code> 里，"
            "积木定义原样不动：<br>"
            "<code>{\"block\": \"ocr_click_region\", "
            "\"overrides\": {\"text\": \"短信登录\", \"region\": [150,700,570,900]}}</code><br>"
            "引擎展开时把覆盖<b>只落到本次的副本</b>上，所以积木库那份永远是「确定」。", "#22C55E")
        params.add_note(
            "<b>动作类型改不了</b>：点击就是点击。引擎在加载期直接拒绝把 <code>tap</code> "
            "覆盖成 <code>swipe</code>，否则积木 id 声明的含义就不成立了。"
            "要换动作，用另一块积木。", "#F59E0B")
        params.add_note(
            "<b>什么时候该去积木库改</b>：如果这个改动<b>所有流程都想要</b>"
            "（比如这个游戏就是要点「短信登录」），那就到积木库双击那块积木改定义，"
            "或者干脆新建一块专门的积木。只影响某一条流程时才用参数覆盖。", "#22D3EE")
        self._add(col, "params", params)

        # --- 验证码 ---
        sms = Section(
            "验证码：它不是「配死的一个值」，别填数字",
            "验证码是任务跑到一半才由玩家收到的，每次都不一样。所以它"
            "<b>不走「本次识别文字」也不走「调度器字段」</b>——那两处都在下发配置时就定死了。"
            "<br><br>验证码走的是<b>运行时取码</b>：流程执行到「输入内容」那一刻，"
            "exe 才去调度器要当前的码。")
        sms.add_steps([
            ("用哪块积木", "「按文字找输入框并输入」（OCR 找输入框 → 点进去 → 打字）。"
                      "它第二步的「本次要输入的内容」就是验证码要填的地方。"),
            ("填什么", "填 <code>{{code}}</code>，或者任何含<b>「验证码 / 校验码 / 动态码」</b>"
                    "字样的文字（比如「请输入验证码」）。<br>"
                    "引擎看到这几个关键词，就知道这一步要现取码，而不是打一串死值。"),
            ("★ 不要填具体数字", "填 <code>123456</code> 会被当成<b>固定内容</b>直接打进去，"
                          "永远不会去取真实的码。这是最常见的错。"),
            ("取码链路", "调度器 <code>POST /task/&lt;task_id&gt;/login-code</code> "
                     "传 <code>{\"code\": \"...\"}</code> → exe 存起来 → "
                     "流程跑到输入那一步才取出来打字。"),
        ])
        sms.add_note(
            "<b>顺序很重要：先操作到验证码界面，再放输入积木。</b><br>"
            "码只在「真正打字那一刻」取。如果一上来就放输入积木，任务会在还没点"
            "「获取验证码」的时候就卡着等码——2026-11-19 线上事故就是这么来的。", "#EF4444")
        sms.add_note(
            "<b>码还没到会输入空串</b>，不会被拦住。想「等到码来了再输入」，"
            "就在输入积木前面加一块 <b>「等某块区域出现文字（不看内容）」</b>，"
            "把区域框到验证码显示的那一块——验证码是随机数字，没法用「等画面出现文字」"
            "按内容等。", "#F59E0B")
        sms.add_note(
            "<b>那「调度器字段」是干什么的</b>：它取的是<b>任务下发时</b>就带下来的字段"
            "（区服名、角色 ID 这类固定值），填进「本次识别文字」或「本次要输入的内容」。"
            "验证码不是下发时就有的，所以不在这一路。", "#22D3EE")
        self._add(col, "sms", sms)

        # --- 通用积木 ---
        presets = Section(
            f"通用积木 · {len(PRESETS)} 块",
            "在「流程编排」的积木库安装通用积木。双击库里的积木设置默认值；双击流程项可单独设置本次参数。")
        presets.add_steps([(g.label, " · ".join(p.label for p in PRESETS if p.group == g.key))
                           for g in PRESET_GROUPS])
        presets.add_steps([
            ("截图文件名", "单步 OCR 截图积木会按本次识别文字生成拼音文件名，沿用积木的两位编号。同名时自动加序号，也可手动命名。"),
            ("接在流程末尾", "从积木库拖到最后执行的节点或画布末尾的加号框即可追加。暂存的虚线积木也可拖入加号框。"),
            ("读取字段并保存为变量", "每行填写变量名，选择文字或数字，从游戏窗口或整屏样图框选。勾选「可缺省」可在读不到时继续。后续步骤用 {变量名} 引用，勾选保存选项后会同时写入 fields.json。"),
        ])
        presets.add_note("跨游戏采集需要支持这些动作的采集端。配置前请在游戏的参考分辨率下确定区域。"
                         "区域按左、上、右、下填写。操作数组按顺序执行，条件可用文字、颜色或已读取的变量。")
        presets.add_steps([(r.label, r.purpose + "<br>" + r.example + "<br>" +
                            "；".join(r.fields.values())) for r in RECIPES.values()])
        presets.add_note("操作写法示例：点文字 {&quot;op&quot;:&quot;tap&quot;,&quot;match&quot;:{&quot;text&quot;:&quot;全部&quot;}}。"
                         "可用 tap、tap_item、wait、shot、key、hold、drag、swipe、focus；PC 还支持 hover 和 wheel。"
                         "按条件执行可填 if，例如 {&quot;var&quot;:&quot;level&quot;,&quot;equals&quot;:&quot;80&quot;}。"
                         "相机缩放可用游戏内按钮。焦点条件应选择随选中态变化的文字或颜色。")
        presets.add_note("在操作列表下方选择「插入操作或已有流程」可加入当前游戏的流程。"
                         "遍历中插入的子流程截图会加条目标识前缀；每项完成后重新识别位置。"
                         "文字标识使用单元格内文字，画面标识适合静态图标，显示相同的条目会合并。"
                         "如需区分同名条目，框选范围应包含等级或其他区别字段。")
        presets.add_note("PC 和 Android 都可使用上述通用积木。hover 和 wheel 需要 PC 鼠标；"
                         "真机可用手势或游戏内缩放按钮。gesture 的 path 按顺序填写 point 与 hold_ms，"
                         "首点按下，后续点移动并保持，到末点释放。变量写作 {变量名}，可在这些积木的条件和文件名中引用。"
                         "请为集合截图使用 {item_id}，视角截图使用 {view}。文件名不能含路径分隔符。")
        presets.add_note("断点恢复按任务与流程隔离。在集合前放「保存进度和恢复现场」，模式选 resume，"
                         "两块填相同的 scope。recovery 应能从重新登录后的画面回到列表首页。"
                         "任务中断后再执行，会恢复已完成项和截图。新任务从头采。PC 需要 0.1.22，Android 需要 0.5.4。")
        self._add(col, "presets", presets)

        # --- 键位映射 ---
        keymap = Section(
            "键位映射：名字 → 坐标（写进 keymap）",
            "这一页维护的就是 <code>flow.json</code> 里的 <code>keymap</code>。"
            "流程里写 <code>{ \"by\": \"key\", \"key\": \"bag_entry\" }</code>，"
            "引擎就去点 <code>bag_entry</code> 这个坐标。"
            "改坐标只动 keymap，<b>不改 blocks / flows 的结构</b>——这是对外协议要求的。")
        keymap.add_steps([
            ("加键位", "点右上「＋ 添加键位」，填名字（如 bag_entry）和 X/Y。"),
            ("改坐标", "点某行的「设坐标」改 X/Y；X 上限就是游戏分辨率宽度。"),
            ("坐标别名表", "右侧那张表给老写法的 <code>by: key</code> 用，同名时不会覆盖主表。"),
            ("键盘键", "顶部单独列出 <code>esc</code> 这类键盘键：它们走模拟器键位映射，"
                    "<b>不写进 keymap</b>（没有坐标），流程里用 <code>{ \"by\": \"press\", \"key\": \"esc\" }</code>。"),
        ])
        keymap.add_note(
            "vmharvest 实测：<b>ESC 关面板</b>比点返回箭头快，也不怕坐标漂移。"
            "所以「回到主界面」积木现在是 <code>press: esc</code>。")
        self._add(col, "keymap", keymap)

        # --- 发布到 app ---
        publish = Section(
            "发布到 app：脚本热更包",
            "app 不重装也能更新脚本。配置端把文件放到静态目录，app 定时拉 <code>latest.json</code>，"
            "校验通过才原子替换；失败保留旧版。")
        publish.add_image(diagrams.release_diagram())
        publish.add_steps([
            ("选目标", "「发布推送」页选「脚本热更」（app）目标；发布目录默认 "
                    "<code>exports/script-releases</code>。"),
            ("点推送", "自动生成 <code>releases/&lt;版本&gt;/flow.json</code> 和 "
                    "<code>latest.json</code>，版本号同一天连发自增。"),
            ("起静态服务", "<code>python -m http.server 19010 --directory …\\script-releases</code>，"
                       "模拟器填 <code>http://10.0.2.2:19010</code>，真机填本机内网 IP。"),
            ("手机上更新", "app 里点「检查脚本更新」，或等它每 6 小时自动检查。"),
        ])
        publish.add_note(
            "<b>推送被拒最常见的原因</b>：默认流程里<b>没有截图</b>。调度器要求成功单至少一张业务图，"
            "所以流程里至少放一个带 <code>file</code> 的积木（如「背包」）。")
        publish.add_note(
            "<b>手机报 download_failed / Failed to connect？</b>"
            "app 是主动 HTTP 拉取的，文件写到硬盘不等于推上去了。"
            "推送 app 目标时会自动启动<b>内置发布服务</b>（默认 19010），"
            "左侧「发布服务」卡片能看到地址和运行状态；手机填 "
            "<code>http://10.0.2.2:19010</code>（模拟器）或本机内网 IP。", "#F59E0B")
        self._add(col, "publish", publish)

        stats = Section("数据看板", "PC 采集端每次完成积木流程后生成一份统计。选定顶部游戏后，可按入口流程和时间筛选。")
        stats.add_steps([
            ("接收", "同机同一 Windows 用户自动接收。多台电脑在 PC 连接配置的「Studio 统计回传目录」填可写共享目录，保存后在 Studio「数据看板」选择该目录。离线期间报告暂存在采集端，恢复后自动补传。"),
            ("计数", "成功率为成功次数除以成功与失败的合计。条件跳过和取消单列；未执行的节点访问数为零。多步骤积木合计为一次访问，跳回或再次执行同一步另算一次。耗时为执行步骤的累计时间，包含子流程时间。"),
            ("流程标识", "重新发布流程后，同一实例改名或移动仍能关联历史。旧脚本按它发布时的位置区分。独立 Python 流程没有积木统计。"),
            ("导出", "「导出看板 HTML」生成可离线打开或打印的看板。「导出积木 CSV」可用 Excel 打开。「导出 JSON」保存当前筛选的积木汇总与运行记录。重复接收同一份报告只计一次。"),
        ])
        self._add(col, "stats", stats)

        # --- OCR 模式 ---
        ocr = Section(
            "OCR 模式：内置 / 远程 / 关闭（跟着推送走）",
            "OCR 决定「到没到那一页、该关哪个弹窗」，必须和脚本一起下发。"
            "所以它写在 <code>flow.json</code> 的 <code>ocr</code> 段里——"
            "<b>改完推送就生效，exe 和 app 都不用重装</b>。")
        ocr.add_steps([
            ("内置（builtin）", "exe / app 自带 RapidOCR 模型，<b>完全离线</b>。"
                            "适合没有内网服务、或想让每台设备独立跑的场景。"),
            ("远程（remote）", "调一个 HTTP 服务（<code>/ocr/json</code>）。多台设备共用一份模型，"
                           "省内存；必须先把这个服务起起来。"),
            ("关闭（off）", "不做识别。靠文字判定的步骤会失效，不建议。"),
            ("在哪改", "「发布推送」页的 <b>OCR 模式</b> 卡片，选完推送即可。"
                    "旁边的「测远程」只能证明<b>本机</b>通，设备侧仍要保证地址可达。"),
        ])
        ocr.add_note(
            "<b>远程地址的坑</b>：写 <code>127.0.0.1</code> 时，模拟器里它指向"
            "<b>模拟器自己</b>，不是你的电脑。模拟器要用 <code>10.0.2.2</code>，"
            "真机要用本机内网 IP（如 <code>http://10.132.1.26:8000</code>）。", "#F59E0B")
        ocr.add_note(
            "脚本里没有 <code>ocr</code> 段时，exe/app 会退回各自本地配置里的地址，"
            "并且<b>不会擅自开启</b>——避免老脚本被误当成“开了 OCR”。")
        ocr.add_steps([("OCR 识别返回", "先填显示名称，例如「等级」，字段键会自动填入 <code>dengji</code>。业务方指定了键时可手动填写，点「用拼音填入」可重新生成。"),
                       ("同一字段有多个读取位置", "先给首选截图框选位置，再点「添加备用」，选择另一张截图并框选它的位置。也可以在同一张图上指定备用框。用上移、下移调整优先级。例如先读选角页等级，跳过选角或读不到数字时再读个人信息页。普通字段只返回第一个有效值。物品字段只汇总优先级最高且有结果的一组，计数 0 也是有效结果。「选择多张」适用于多张图共用同一个识别框。"),
                       ("识别区域", "选择来源截图，在对应的游戏页面点「从游戏窗口框选」，也可以「从样图框选」。坐标基准取自「游戏」页设置的宽高，Studio 会把拖选的区域按比例换算到该基准。选择文字或整数后保存工作区并推送。"),
                       ("背包多页", "在来源中选择带 {n} 的系列，如 01_bag_{n}.png，或点「选择多张」组合不同文件名。采集端按实际编号收集，先读第 2 页再读第 10 页。同一张图命中多个来源时只处理一次。"),
                       ("文字判断与返回", "在「OCR 识别返回」编辑字段，打开物品筛选。框住整张列表后设置行列，选一格样本。开启「判断文字（OCR）」，在按钮或状态文字上框判断区，多个关键词用 | 分隔。可以添加多条条件，各自选择区域、包含任一词、包含全部词、完全相等或不含任何词。空白区域不算文字命中。"),
                       ("多区域读取", "点「命中后读取」，在同一张样本上连续拖框，点框可调整先后或删除。各区域按顺序拼成同一格的返回值，连接符可选间隔点、空格、换行或直接连接。只需卡名就只框标题，同时要有效期就再框倒计时。点「试读当前样图」查看本机 OCR 读到的判断文字和返回值。"),
                       ("逐格筛选", "在逐格筛选窗口点「从游戏窗口抓图」或「打开样图」，框选全部完整格子并设置行列。点击预览中的样本格，取品质色或截取标记图标，选择任一或全部条件。绿色显示将读取的格子，暗色表示跳过。可换另一页样图验证同一套规则。格内位置会随分辨率缩放。"),
                       ("重新打开筛选", "在字段窗口点确定后，Studio 会为这个工作区记住所选来源的样图与当前格。重新编辑时可以在全图上看到识别位置，点「放大识别区」可查看细节。若详情图尚未采到，可用已有列表图定位。标为「定位参考图」的样图只用于调整区域。"),
                       ("返回多项", "按页、行、列顺序返回，文字之间换行。列表页有重叠时，可选「相同文字只返回一次」；同名物品也将合并。「只数命中格」按出现次数计数，重叠页会重复计数，零命中返回 0。未命中的物品跳过，不调用 OCR；命中的文字读取失败时保留成功项并上报失败现场。"),
                       ("在流程中使用", "积木库「截图产出」里的「条件识别并回传 OCR 字段」可选已有字段或新建字段，在该步骤取图供回传。流程已有滚动连拍时直接给该系列配置字段即可。原「读取字段并保存为变量」可供后续流程判断。"),
                       ("只返回已拥有的条目", "PC 的「遍历集合并执行流程」支持「逐项点开原页详情」。框选列表和详情名称，填写行距与列数，设置锁图标多点样本和选中边框色。品质可以在卡片内指定位置取色，也可以按详情名字的颜色筛选。打开按名称去重、整页带锁即停，再把 OCR 字段绑定到带 {n} 的详情图系列，可返回名字或数量。"),
                       ("空值处理", "在每个 OCR 字段里单独选择「空值也返回此字段」。默认省略空字段；开启后，任务结果 result.properties 会保留字段键和名称，fieldValue 为空字符串。多页先合并再判断。有效计数 0 始终返回；没有运行到的来源保持缺省。读取失败的诊断照常记录。"),
                       ("查看结果", "当流程拍到这张图，采集端读取选区，把字段键、名称和值放到 result.properties。整数取选区内第一个整数，保留 0；未读出的字段记录错误，失败现场在 diagnostics 中查看。")])
        self._add(col, "ocr", ocr)

        # --- 两种发键方式 ---
        modes = Section(
            "两种发键方式：key-post 还是 key-window",
            "模拟器把<b>键盘事件</b>翻译成触摸。发键有两条路，取舍不同。")
        modes.add_image(diagrams.sendmethod_diagram())
        modes.add_steps([
            ("key-post（推荐多开）", "PostMessage 定向投递到窗口，<b>不抢焦点</b>，多开可真正并发。"
                                 "ESC / Backspace 这些功能键会自动退回 SendInput。"),
            ("key-window", "SendInput 发真实键盘事件，需要窗口在前台且拿到键盘焦点；"
                        "多开时只能轮流抢焦点（时分复用）。"),
            ("怎么选", "「模拟器键位」目标默认出 <code>key-post</code>；"
                    "个别游戏只认真实键盘时才用 <code>key-window</code>。"),
        ])
        self._add(col, "modes", modes)

        # --- 常见问题 ---
        faq = Section(
            "常见问题",
            "下面是实际踩过的坑。")
        faq.add_steps([
            ("点了没反应？", "每个操作都会在右上角弹提示（绿=成功/黄=注意/红=失败）。"
                        "如果完全没提示，说明该操作失败了但没报——把 <code>studio-error.log</code> 发我。"),
            ("删不掉流程？", "在<b>流程标签上右键</b> → 删除这个流程。只剩一条时会拒绝删除。"),
            ("删不掉积木？", "在<b>积木库那一行右键</b> → 删除这个积木。会同时清掉流程引用、"
                         "其它积木的 use 前置、片段成员，并先告诉你影响面。"),
            ("新建的流程推送后 app 没变？", "新流程默认是「非默认」，推送的仍是原来的默认流程。"
                                    "点「设为默认」再推。"),
            ("推送报「没有业务图」？", "默认流程里没有截图积木。加一个带产图的积木（如背包）。"),
            ("手机报 download_failed？", "没人在服务端口上提供文件。推送 app 目标时会自动起"
                                    "<b>内置发布服务</b>；看左侧「发布服务」卡片是否显示<b>运行中</b>，"
                                    "并确认手机填的 IP 能访问本机（模拟器用 <code>10.0.2.2</code>）。"),
            ("报 Could not create temporary directory！",
             "那是 PyInstaller <b>单文件版</b>启动时解压 %TEMP% 失败，与本项目逻辑无关。"
             "改用 <code>启动.cmd</code> 或目录版 exe。"),
            ("窗口在前台但按键没反应？", "模拟器窗口可能没有键盘焦点。用 <code>key-post</code> 可绕开；"
                                  "或用 <code>key-window</code> 并确保窗口真正取得焦点。"),
            ("出错了怎么查？", "未捕获异常会写 <code>studio-error.log</code>（源码运行在工作区根目录，"
                          "打包版在 exe 同级）。"),
        ])
        self._add(col, "faq", faq)

    # ------------------------------------------------------------------
    def scroll_to(self, key: str) -> None:
        widget = self._sections.get(key)
        if widget is None:
            return
        for k, button in self._topic_buttons.items():
            button.setChecked(k == key)
        target = widget.mapTo(self.scroll.widget(), widget.rect().topLeft()).y()
        self.scroll.verticalScrollBar().setValue(max(0, target - 6))

    def reset(self) -> None:
        self.scroll.verticalScrollBar().setValue(0)
        for key, button in self._topic_buttons.items():
            button.setChecked(key == "start")
