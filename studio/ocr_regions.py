"""Select several cell-relative OCR regions on the same image, in return order."""
from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget


class RegionCanvas(QWidget):
    changed = Signal()

    def __init__(self, image, boxes):
        super().__init__()
        self.image = image
        self.boxes = [list(b) for b in boxes]
        self.selected = len(boxes)-1
        self.start = self.end = None
        self.setMinimumSize(200, 120)
        self.setCursor(Qt.CrossCursor)

    def target(self):
        rect = QRect(QPoint(), self.image.size().scaled(self.size(), Qt.KeepAspectRatio))
        rect.moveCenter(self.rect().center())
        return rect

    def rect_for(self, box):
        r = self.target()
        x,y = r.left(),r.top()
        l,t,right,bottom = box
        return QRect(QPoint(x+l*r.width()//1000, y+t*r.height()//1000),
                     QPoint(x+(right*r.width()+999)//1000-1, y+(bottom*r.height()+999)//1000-1))

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#111823"))
        p.drawImage(self.target(), self.image)
        for i, box in enumerate(self.boxes):
            rect = self.rect_for(box)
            color = QColor("#ffce59" if i == self.selected else "#30dcc5")
            p.setPen(QPen(color, 2))
            p.drawRect(rect.adjusted(0,0,-1,-1))
            badge = QRect(rect.topLeft(), rect.size()).adjusted(1,1,0,0)
            badge.setWidth(24)
            badge.setHeight(18)
            p.fillRect(badge, color)
            p.setPen(QColor("#121923"))
            p.drawText(badge, Qt.AlignCenter, str(i+1))
        if self.start is not None:
            p.setPen(QPen(QColor("white"), 2, Qt.DashLine))
            p.drawRect(QRect(self.start, self.end).normalized().intersected(self.target()))

    def mousePressEvent(self, event):
        pt = event.position().toPoint()
        if event.button() == Qt.LeftButton and self.target().contains(pt):
            self.start = self.end = pt
            self.update()

    def mouseMoveEvent(self, event):
        if self.start is not None:
            self.end = event.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, event):
        if self.start is None or event.button() != Qt.LeftButton:
            return
        pt = event.position().toPoint()
        r = self.target()
        selection = QRect(self.start, pt).normalized().intersected(r)
        self.start = self.end = None
        if selection.width() >= 3 and selection.height() >= 3:
            x,y = selection.x()-r.x(), selection.y()-r.y()
            self.boxes.append([x*1000//r.width(), y*1000//r.height(),
                               ((x+selection.width())*1000+r.width()-1)//r.width(),
                               ((y+selection.height())*1000+r.height()-1)//r.height()])
            self.selected = len(self.boxes)-1
        else:
            self.selected = next((i for i in reversed(range(len(self.boxes)))
                                  if self.rect_for(self.boxes[i]).contains(pt)), -1)
        self.changed.emit()
        self.update()


class ReturnRegions(QDialog):
    def __init__(self, image, boxes, parent):
        super().__init__(parent)
        self.setWindowTitle("框选命中后要读取的区域")
        self.canvas = RegionCanvas(image, boxes)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("依次拖框，每松手一次添加一个区域。点击已有框可删除或调整读取顺序。"))
        layout.addWidget(self.canvas, 1)
        row = QHBoxLayout()
        self.count = QLabel()
        row.addWidget(self.count)
        row.addStretch()
        self.tools = []
        for name, action in (("提前", "up"), ("推后", "down"), ("删除选中框", "delete"), ("清空", "clear")):
            b = QPushButton(name)
            b.setAutoDefault(False)
            b.clicked.connect(lambda _, k=action: self.edit(k))
            row.addWidget(b)
            self.tools.append(b)
        layout.addLayout(row)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.canvas.changed.connect(self.refresh)
        self.refresh()
        bounds = parent.screen().availableGeometry()
        self.resize(min(1000,bounds.width()-36), min(620,bounds.height()-64))

    def edit(self, action):
        c = self.canvas
        i = c.selected
        if action == "clear":
            c.boxes.clear()
            c.selected = -1
        elif i >= 0:
            if action == "delete":
                c.boxes.pop(i)
                c.selected = min(i,len(c.boxes)-1)
            else:
                j = i + (1 if action == "down" else -1)
                if 0 <= j < len(c.boxes):
                    c.boxes[i],c.boxes[j] = c.boxes[j],c.boxes[i]
                    c.selected = j
        self.refresh()
        c.update()

    def refresh(self):
        c = self.canvas
        n = len(c.boxes)
        self.count.setText(f"共 {n} 个读取区" if n else "整格读取")
        for b,enabled in zip(self.tools,(c.selected>0, 0<=c.selected<n-1, c.selected>=0, n>0)):
            b.setEnabled(enabled)
