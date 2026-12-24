"""Motion Paw desktop. Widgets submit events and render snapshots, never drive the robot."""

import math
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QDialog,
    QScrollArea,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .hands import CHAINS, NAMES
from .media import STUDIO, directions
from .runtime import Desktop
from .supervisor import RECOVERABLE_STOPS, ready_finger_count

COLORS = ("#54ccff", "#ff9fc8")
TEXT = {
    "NEUTRAL": "双臂下垂",
    "FORWARD": "双臂平举",
    "LEFT": "左臂平举",
    "RIGHT": "右臂平举",
    "BACKWARD": "后退",
    "STOP": "双腕举起",
    "INVALID": "无有效姿态",
    "UNKNOWN": "姿态过渡",
    "PREVIEW": "预览",
    "TRACKING": "追踪",
    "READY": "已启用",
    "MOVING": "运动",
    "STOPPED": "停止锁定",
    "MANUAL": "人工接管",
}
ACTION = {
    "STOP": "停止",
    "HOLD": "零速保持",
    "FORWARD": "前进",
    "LEFT": "左动作",
    "RIGHT": "右动作",
    "BACKWARD": "后退",
    "HANDSHAKE": "握手",
    "JUMP": "跳跃",
    "": "—",
}
HAND_TEXT = {
    "FORWARD": "1 指 · 前进",
    "LEFT": "2 指 · 左转",
    "RIGHT": "3 指 · 右转",
    "BACKWARD": "4 指 · 后退",
    "HANDSHAKE": "握拳 · 握手",
    "JUMP": "拇指向上 · 跳跃",
    "HOLD": "零速保持",
    "STOP": "停止",
}
WHY = {
    "self_check": "自检完成",
    "locked": "锁定成功",
    "enabled": "人工启用",
    "held": "手势确认",
    "hand_immediate": "手势启动",
    "hand_action_changed": "手势切换",
    "thumb_down": "拇指向下停止",
    "gesture_changed": "手势变化",
    "source_timeout": "画面超时",
    "gesture_stop": "双腕举起",
    "stop": "紧急停止",
    "blur": "窗口失焦",
    "takeover": "人工接管",
    "manual_release": "松开点动",
    "reset": "人工复位",
    "manual_arm": "人工授权",
    "reconnect": "切换来源",
    "motion_limit": "短动结束",
    "ready_timeout": "待命超时",
    "source_recovered": "画面恢复",
    "camera_disconnect": "视频中断",
    "keypoints": "关键点不完整",
    "target_lost": "未找到人",
    "multiple_people": "多人入镜",
    "operator_jump": "目标跳变",
    "gimbal_limit": "请回到镜头范围",
    "too_small": "请靠近镜头",
    "frozen_image": "画面冻结",
    "ui_timeout": "界面超时",
    "stale": "源帧过期",
    "invalid_ack": "应答无效",
    "hand_not_stable": "请保持 1 到 4 根手指稳定入镜",
}

STYLE = """
QWidget{font-family:'Microsoft YaHei UI';font-size:12px;color:#17314d}
QMainWindow,#root,QDialog{background:#f5faff}
QFrame#panel{background:white;border:1px solid #deeffa;border-radius:18px}
QLabel{background:transparent}
QLabel#logo{font-size:27px;font-weight:800;color:#132c49}
QLabel#title{font-weight:700;font-size:14px}
QLabel#muted{color:#72899e;font-size:11px}
QLabel#badge{color:#237dad;background:#e9f7ff;border:1px solid #ceeaff;border-radius:12px;padding:8px 12px}
QLabel#value{font-size:32px;font-weight:800;color:#183b57}
QLabel#warning{color:#c14551;font-weight:700}
QPushButton,QSpinBox,QLineEdit{background:white;border:1px solid #d5eaf7;border-radius:10px;padding:8px 10px;font-weight:600}
QPushButton:hover{background:#e9f8ff;border-color:#66ccff}
QPushButton:pressed,QPushButton:checked,QPushButton#primary{background:#66ccff;color:#123c55;border-color:#66ccff}
QPushButton#stop{background:#ee5263;color:white;border:none;font-size:15px;padding:12px 22px}
QPushButton:disabled,QPushButton#primary:disabled{color:#9eafbb;background:#f5f8fb;border-color:#e6eff5}
QProgressBar{border:none;background:#eaf5fc;border-radius:4px;max-height:7px}
QProgressBar::chunk{background:#66ccff;border-radius:4px}
QSlider::groove:horizontal{background:#dceff9;height:5px;border-radius:2px}
QSlider::handle:horizontal{background:#66ccff;width:14px;margin:-5px 0;border-radius:7px}
QScrollArea{border:none;background:transparent}
QScrollBar:vertical{width:7px;background:#f5faff}
QScrollBar::handle:vertical{background:#c4eaff;border-radius:3px;min-height:25px}
"""


def label(text="", style=""):
    w = QLabel(text)
    w.setObjectName(style)
    return w


def button(text, call, style=""):
    b = QPushButton(text)
    b.setObjectName(style)
    b.setFocusPolicy(Qt.NoFocus)
    b.clicked.connect(lambda: call())
    return b


def panel(parent, title):
    box = QFrame()
    box.setObjectName("panel")
    layout = QVBoxLayout(box)
    layout.setContentsMargins(16, 14, 16, 14)
    layout.setSpacing(9)
    layout.addWidget(label(title, "title"))
    parent.addWidget(box)
    return layout


class Viewer(QWidget):
    select = Signal(float, float)

    def __init__(self):
        super().__init__()
        self.info = {}
        self.box = None
        self.track_boxes = []
        self.setMinimumSize(325, 248)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setCursor(Qt.PointingHandCursor)

    def mousePressEvent(self, e):
        for rect, center in self.track_boxes:
            if rect.contains(e.position()):
                self.select.emit(center[0], center[1])
                return
        if self.box and self.box.contains(e.position()):
            self.select.emit(-1.0, -1.0)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor("#102633"))
        s = self.info
        pose = s.get("pose")
        preview_only = bool(s.get("preview_only") and s.get("display"))
        self.box = None
        self.track_boxes = []
        if preview_only:
            shown = s["display"]
            pose = None
            f = SimpleNamespace(
                width=shown["width"],
                height=shown["height"],
                seq=shown["seq"],
                people=[],
            )
        elif pose is None:
            p.setPen(QColor("white"))
            p.drawText(
                self.rect(),
                Qt.AlignCenter,
                "正在载入本地模型…" if not s.get("error") else "等待视频源",
            )
            return
        else:
            f = pose.frame
        w, h = f.width, f.height
        r = min(self.width() / w, self.height() / h)
        ox, oy = (self.width() - w * r) / 2, (self.height() - h * r) / 2
        p.translate(ox, oy)
        p.scale(r, r)
        p.setClipRect(QRectF(0, 0, w, h))

        def line(a, b, color, weight):
            p.setPen(QPen(QColor(color), weight / r, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(*a[:2]), QPointF(*b[:2]))

        if s["image"] is not None:
            im = s["image"]
            p.drawImage(QPointF(0, 0), QImage(im.data, w, h, im.strides[0], QImage.Format_BGR888))
        if preview_only:
            # A late frame may be shown as evidence that video is arriving,
            # but no gesture boxes, tracking anchor or command state are drawn
            # from an older pose frame.
            p.resetTransform()
            p.setClipping(False)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#de102733"))
            p.drawRoundedRect(QRectF(12, 12, 225, 29), 6, 6)
            p.setPen(QColor("#ffe09b"))
            p.drawText(
                QRectF(12, 12, 225, 29),
                Qt.AlignCenter,
                f"{w} × {h}    /    #{f.seq}    ·    仅预览",
            )
            return
        elif f.people:
            for i in range(0, w, 20):
                line((i, 0), (i, h), "#1b3947", 1)
            for i in range(0, h, 20):
                line((0, i), (w, i), "#1b3947", 1)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#254b59"))
            x, y = f.people[0][0][0] - 30, f.people[0][0][1]
            p.drawEllipse(QPointF(x, y - 29), 17, 19)
            p.drawRoundedRect(QRectF(x - 31, y - 4, 62, 90), 9, 9)
        axis = s["track_axis_target"] if s.get("track_enabled") else s["target"]
        x, y = axis[0] * w, axis[1] * h
        line((x - 10 / r, y), (x + 10 / r, y), "#ffbf53", 2)
        line((x, y - 10 / r), (x, y + 10 / r), "#ffbf53", 2)
        for pts in [] if pose.error and s.get("hands") else f.people:
            if len(pts) != 6:
                continue
            for i, j in ((0, 3), (0, 1), (1, 2), (3, 4), (4, 5)):
                line(pts[i], pts[j], "#0b474c", 6)
                line(pts[i], pts[j], "#5af3ce", 3)
            for a, b, v in pts:
                p.setPen(QPen(QColor("#10323b"), 1.6 / r))
                p.setBrush(QColor("#ffffff" if v >= 0.65 else "#ed765b"))
                p.drawEllipse(QPointF(a, b), 5 / r, 5 / r)
        if pose.center and not pose.error and f.people:
            cx, cy = pose.center
            half = pose.span * 0.88
            rect = QRectF(cx - half, cy - half * 1.15, 2 * half, 2.6 * half)
            self.box = QRectF(
                ox + rect.x() * r, oy + rect.y() * r, rect.width() * r, rect.height() * r
            )
            p.setBrush(Qt.NoBrush)
            p.setPen(
                QPen(
                    QColor("#29d8b5" if s["state"] != "PREVIEW" else "#ffbb49"), 2 / r, Qt.DashLine
                )
            )
            p.drawRoundedRect(rect, 5, 5)
        for x, y, a in directions(pose):
            tip = (x + 37 * math.cos(a) / r, y + 37 * math.sin(a) / r)
            line((x, y), tip, "#ffbe44", 3)
            for d in (-0.55, 0.55):
                line(
                    tip,
                    (tip[0] - 12 * math.cos(a + d) / r, tip[1] - 12 * math.sin(a + d) / r),
                    "#ffbe44",
                    3,
                )
        for index, candidate in enumerate(s.get("track_candidates", [])):
            x0, y0, x1, y1 = candidate.box
            rect = QRectF(x0, y0, max(1, x1 - x0), max(1, y1 - y0))
            self.track_boxes.append(
                (
                    QRectF(
                        ox + rect.x() * r, oy + rect.y() * r, rect.width() * r, rect.height() * r
                    ),
                    candidate.anchor,
                )
            )
            p.setBrush(Qt.NoBrush)
            locked = s.get("track_target") is candidate
            p.setPen(
                QPen(
                    QColor("#ffe27a" if locked else "#7bb9ff"),
                    (3 if locked else 1.5) / r,
                    Qt.DashLine,
                )
            )
            p.drawRoundedRect(rect, 5, 5)
            p.setPen(QColor("#fff1ad" if locked else "#d9edff"))
            p.drawText(
                QPointF(x0 + 4, max(y0 + 13, 14)),
                f"{index + 1}  {candidate.source}  手{candidate.hands}",
            )
        target = s.get("track_target") if s.get("track_enabled") else None
        if target is not None:
            tx, ty = target.center
            line((tx - 9 / r, ty), (tx + 9 / r, ty), "#4df2c4", 2)
            line((tx, ty - 9 / r), (tx, ty + 9 / r), "#4df2c4", 2)
        for i, hand in enumerate(s.get("hands", [])):
            pts = hand["points"]
            color = COLORS[i]
            for chain in CHAINS:
                for start, end in zip(chain, chain[1:]):
                    line(pts[start], pts[end], "#132937", 4)
                    line(pts[start], pts[end], color, 2)
            for index, (px, py, _) in enumerate(pts):
                tip = index in (4, 8, 12, 16, 20)
                radius = (4 if tip else 2.8) / r
                p.setPen(QPen(QColor("#102633"), 1.3 / r))
                p.setBrush(QColor("#fff6cc" if tip else color))
                p.drawEllipse(QPointF(px, py), radius, radius)
            if hand["direction"]:
                px, py = pts[8][:2]
                angle = math.atan2(py - pts[5][1], px - pts[5][0])
                tip = (px + 32 * math.cos(angle) / r, py + 32 * math.sin(angle) / r)
                line((px, py), tip, color, 3)
                for d in (-0.55, 0.55):
                    line(
                        tip,
                        (
                            tip[0] - 10 * math.cos(angle + d) / r,
                            tip[1] - 10 * math.sin(angle + d) / r,
                        ),
                        color,
                        3,
                    )
            p.save()
            p.resetTransform()
            x = max(ox + 12, min(ox + w * r - 12, ox + pts[0][0] * r + 18))
            y = max(oy + 12, min(oy + h * r - 12, oy + pts[0][1] * r))
            p.setBrush(QColor(color))
            p.setPen(QColor("#102633"))
            p.drawEllipse(QPointF(x, y), 10, 10)
            p.drawText(QRectF(x - 10, y - 10, 20, 20), Qt.AlignCenter, str(i + 1))
            p.restore()
        p.resetTransform()
        p.setClipping(False)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#de102733"))
        p.drawRoundedRect(QRectF(12, 12, 155, 29), 6, 6)
        p.setPen(QColor("#e4fff8"))
        p.drawText(QRectF(12, 12, 155, 29), Qt.AlignCenter, f"{w} × {h}    /    #{f.seq}")


class RobotPreview(QWidget):
    """Schematic of the simulated robot. Contains no hardware telemetry."""

    def __init__(self):
        super().__init__()
        self.action = "STOP"
        self.simulated = True
        self.setMinimumHeight(145)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.scale(self.width() / 300, self.height() / 150)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#eef9ff"))
        painter.drawRoundedRect(QRectF(0, 0, 300, 150), 14, 14)
        painter.setBrush(QColor("#d5eefa"))
        painter.drawEllipse(QRectF(58, 112, 188, 17))
        for x, offset in ((98, 0), (188, 0), (116, 17), (207, 17)):
            painter.setPen(QPen(QColor("#284a61"), 10, Qt.SolidLine, Qt.RoundCap))
            painter.drawLine(QPointF(x, 64 + offset), QPointF(x - 14, 91 + offset))
            painter.drawLine(QPointF(x - 14, 91 + offset), QPointF(x + 3, 116 + offset / 3))
            painter.setPen(QPen(QColor("#66ccff"), 4, Qt.SolidLine, Qt.RoundCap))
            painter.drawPoint(QPointF(x - 14, 91 + offset))
        painter.setPen(QPen(QColor("#17394d"), 2))
        painter.setBrush(QColor("#36596e"))
        painter.drawRoundedRect(QRectF(77, 42, 140, 43), 12, 12)
        painter.setBrush(QColor("#66ccff"))
        painter.drawRoundedRect(QRectF(94, 49, 74, 8), 3, 3)
        painter.setBrush(QColor("#224358"))
        painter.drawRoundedRect(QRectF(208, 46, 27, 26), 7, 7)
        painter.setBrush(QColor("#66ccff"))
        painter.drawEllipse(QRectF(223, 52, 6, 6))
        painter.setPen(QColor("#34546c"))
        painter.drawText(QRectF(12, 8, 276, 24), Qt.AlignLeft, "动作预览 · " + ("模拟" if self.simulated else "WAVEGO"))
        painter.drawText(QRectF(12, 120, 276, 24), Qt.AlignRight, ACTION.get(self.action, "停止"))


class Window(QMainWindow):
    def __init__(self, config, out, source="sim", robot_endpoint=None):
        super().__init__()
        self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        self.cfg = config["control"]
        self.hand_only = bool(self.cfg.get("hand_only", True)) and source != "sim"
        self.arm_gestures = bool(self.cfg.get("arm_gestures", True))
        self.setWindowTitle("Motion Paw   ·   手势即时控制" if self.hand_only else "Motion Paw   ·   手部与人体识别")
        area = self.screen().availableGeometry()
        self.resize(min(1440, area.width() - 30), min(900, area.height() - 48))
        network = config.get("network", {})
        self.robot_endpoint = robot_endpoint
        self.source = source
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(22, 14, 22, 16)
        layout.setSpacing(13)
        head = QHBoxLayout()
        head.addWidget(label("M", "badge"))
        brand = QVBoxLayout()
        brand.setSpacing(2)
        brand.addWidget(label("Motion Paw", "logo"))
        brand.addWidget(label(
            "手势指挥台 · 手部识别即时控制" if self.hand_only else "手势指挥台 · 本地视觉与云台控制",
            "muted",
        ))
        head.addLayout(brand)
        head.addSpacing(14)

        head.addStretch()
        self.openmv_live = isinstance(source, str) and source.startswith("openmv:")
        self.hardware_badge = label(
            "OpenMV 相机实时   ·   云台固件待确认"
            if self.openmv_live
            else "相机跟随模拟   ·   实物舵机未连接",
            "badge",
        )
        head.addWidget(self.hardware_badge)
        self.stop = button("紧急停止    空格", lambda: self.engine.send("stop"), "stop")
        self.sources_button = button("切换源 / 设置", self.show_sources)
        head.addWidget(self.sources_button)
        head.addWidget(self.stop)
        layout.addLayout(head)
        body = QHBoxLayout()
        body.setSpacing(14)
        layout.addLayout(body, 1)
        left = QWidget()
        left.setMinimumWidth(330)
        rail = QVBoxLayout(left)
        rail.setContentsMargins(0, 0, 0, 0)
        self.sources_dialog = QDialog(self)
        self.sources_dialog.setWindowTitle("视频源与模拟设置")
        self.sources_dialog.resize(420, min(700, area.height() - 80))
        source_layout = QVBoxLayout(self.sources_dialog)
        source_scroll = QScrollArea()
        source_scroll.setWidgetResizable(True)
        source_scroll.setWidget(left)
        source_layout.addWidget(source_scroll)
        a = panel(rail, "输入来源")
        self.sim = button("模拟关键点", lambda: self.change("sim"))
        self.video = button("示例录像  ·  本地模型", lambda: self.change(STUDIO))
        self.file = button("打开本地录像…", self.browse)
        cam = QHBoxLayout()
        self.number = QSpinBox()
        self.number.setRange(0, 15)
        self.camera = button("打开摄像头", lambda: self.change(self.number.value()))
        cam.addWidget(self.camera, 1)
        cam.addWidget(self.number)
        a.addLayout(cam)
        self.openmv_port = QLineEdit("COM7")
        self.openmv_port.setMaximumWidth(70)
        self.openmv = button(
            "OpenMV USB 取流", lambda: self.change("openmv:" + self.openmv_port.text().strip())
        )
        openmv_row = QHBoxLayout()
        openmv_row.addWidget(self.openmv, 1)
        openmv_row.addWidget(self.openmv_port)
        a.addLayout(openmv_row)
        self.openmv_wifi_host = QLineEdit(str(network.get("openmv_host", "")))
        self.openmv_wifi_host.setPlaceholderText("OpenMV IP，例 192.168.4.5")
        self.openmv_wifi_port = QSpinBox()
        self.openmv_wifi_port.setRange(1, 65535)
        self.openmv_wifi_port.setValue(int(network.get("openmv_port", 8081) or 8081))
        self.openmv_wifi_port.setMaximumWidth(78)
        self.openmv_wifi = button("OpenMV Wi-Fi 取流", self.open_wifi_from_fields)
        wifi_row = QHBoxLayout()
        wifi_row.addWidget(self.openmv_wifi_host, 1)
        wifi_row.addWidget(self.openmv_wifi_port)
        a.addLayout(wifi_row)
        a.addWidget(self.openmv_wifi)
        tip = label("电脑和 OpenMV 都连 WAVEGO 热点；IP 见 OpenMV IDE 输出。", "muted")
        tip.setWordWrap(True)
        a.addWidget(tip)
        for b in [self.sim, self.video, self.file, self.camera, self.openmv, self.openmv_wifi]:
            b.setCheckable(True)
        for b in [self.sim, self.video, self.file]:
            a.addWidget(b)
        a.addWidget(button("重新接入 / 从头播放", lambda: self.change(self.source)))
        a = panel(rail, "手部识别  ·  即时手势控制")
        self.hand_panel = a.parentWidget()
        self.hand_panel.setVisible(source != "sim")
        self.hand_rows = []
        for i in range(2):
            title = label()
            title.setStyleSheet("font-weight:700;font-size:16px")
            subtitle = label("", "muted")
            progress = QProgressBar()
            progress.setTextVisible(False)
            progress.setMaximum(self.cfg["confirm_ms"])
            progress.setVisible(not self.hand_only and self.arm_gestures)
            progress.setStyleSheet(f"QProgressBar::chunk {{ background:{COLORS[i]} }}")
            for part in (title, subtitle, progress):
                a.addWidget(part)
            self.hand_rows.append((title, subtitle, progress))
        note = label(
            "1–4 指立即移动：1 前进、2 左转、3 右转、4 后退；握拳握手，拇指向上跳跃，拇指向下立即停止。一次动作不连发。"
            if self.hand_only or not self.arm_gestures
            else "单手连续保持约 0.4 秒后生效。1 指前进，2 指左转，3 指右转，4 指后退。双腕举起仍为停止。",
            "muted",
        )
        note.setWordWrap(True)
        a.addWidget(note)
        a = panel(rail, "模拟姿态")
        self.sim_panel = a.parentWidget()
        self.sim_panel.setVisible(source == "sim")
        self.buttons = {}
        grid = QGridLayout()
        for i, (name, text) in enumerate(
            [
                ("NEUTRAL", "自然下垂"),
                ("FORWARD", "双臂平举"),
                ("LEFT", "左臂平举"),
                ("RIGHT", "右臂平举"),
                ("STOP", "双腕举起"),
                ("UNKNOWN", "过渡姿态"),
            ]
        ):
            b = button(text, lambda n=name: self.engine.send("pose", n))
            b.setCheckable(True)
            grid.addWidget(b, i // 2, i % 2)
            self.buttons[name] = b
        a.addLayout(grid)
        self.sliders = []
        for name in ["肩部水平位置", "肩部垂直位置"]:
            a.addWidget(label(name, "muted"))
            slider = QSlider(Qt.Horizontal)
            slider.setRange(-44, 44)
            self.sliders.append(slider)
            slider.valueChanged.connect(self.offset)
            a.addWidget(slider)
        info = label("左右按操作者自身判断。黄色箭头仅显示肘腕二维投影。", "muted")
        info.setWordWrap(True)
        a.addWidget(info)
        rail.addStretch()
        center = QVBoxLayout()
        body.addLayout(center, 1)
        banner = QHBoxLayout()
        self.origin = label("模拟关键点", "title")
        banner.addWidget(self.origin)
        banner.addStretch()
        self.mode = label("", "muted")
        banner.addWidget(self.mode)
        center.addLayout(banner)
        self.viewer = Viewer()
        self.viewer.setMinimumSize(400, 260)
        self.viewer.select.connect(self.select_target)
        center.addWidget(self.viewer, 1)
        self.seek = QSlider(Qt.Horizontal)
        self.seek.setToolTip("拖动跳转，跳转后需人工复位")
        self.seek.setTracking(False)
        self.seek.sliderReleased.connect(
            lambda: self.engine.send("seek", self.seek.sliderPosition())
        )
        self.seek.hide()
        center.addWidget(self.seek)
        self.follow_button = button(
            (
                "启用追手（实物 30°–150°）"
                if self.hand_only
                else "启用相机跟随（实物 30°–150°）"
            )
            if self.openmv_live
            else ("启用追手（模拟）" if self.hand_only else "启用相机跟随（模拟）"),
            lambda: self.engine.send(
                "follow_toggle",
                not bool(self.engine.output and self.engine.output["track_enabled"]),
            ),
        )
        toolbar = QHBoxLayout()
        toolbar.addWidget(self.follow_button, 1)
        toolbar.addWidget(button("切换视频源", self.show_sources))
        center.addLayout(toolbar)
        self.follow_button.setToolTip(
            "只跟随画面中的手部位置；不使用肩颈、头部或人体模型。"
            if self.hand_only
            else "跟随画面中的人体、头部或手部。"
        )
        recovery = QHBoxLayout()
        self.gimbal_buttons = [
            button("云台回中", lambda: self.engine.send("gimbal_center")),
            button("抬头 10°", lambda: self.engine.send("gimbal_step", (0, -10))),
            button("低头 10°", lambda: self.engine.send("gimbal_step", (0, 10))),
        ]
        for control in self.gimbal_buttons:
            recovery.addWidget(control)
        self.gimbal_controls = QWidget()
        self.gimbal_controls.setLayout(recovery)
        center.addWidget(self.gimbal_controls)
        self.gimbal_readout = label("", "muted")
        center.addWidget(self.gimbal_readout)
        self.hint = label("", "badge")
        self.hint.setWordWrap(True)
        center.addWidget(self.hint)
        actions = QHBoxLayout()
        self.select = button("1   选择操作者", lambda: self.engine.send("select"))
        self.enable = button("2   启用手势", lambda: self.engine.send("enable"), "primary")
        self.reset = button("人工复位", lambda: self.engine.send("reset"))
        self.manual = button("人工接管", self.takeover)
        for b in [self.select, self.enable, self.reset, self.manual]:
            b.setEnabled(False)  # Wait for the first authoritative snapshot.
            actions.addWidget(b)
        self.select.setVisible(not self.hand_only)
        self.enable.setVisible(not self.hand_only)
        center.addLayout(actions)
        jog = QHBoxLayout()
        self.jogs = []
        for name, title in [("LEFT", "左动作"), ("FORWARD", "前进"), ("RIGHT", "右动作")]:
            b = button("按住" + title, lambda: None)
            b.pressed.connect(lambda n=name: self.engine.send("press", n))
            b.released.connect(lambda: self.engine.send("press", None))
            b.setEnabled(False)
            self.jogs.append(b)
            jog.addWidget(b)
        center.addLayout(jog)
        right = QWidget()
        right.setMinimumWidth(310)
        right.setMaximumWidth(360)
        side_scroll = QScrollArea()
        side_scroll.setMinimumWidth(325)
        side_scroll.setMaximumWidth(375)
        side_scroll.setWidgetResizable(True)
        right.setStyleSheet("background:transparent")
        side_scroll.setWidget(right)
        body.addWidget(side_scroll)
        rail = QVBoxLayout(right)
        rail.setContentsMargins(0, 0, 0, 0)
        a = panel(rail, "手势识别 · 即时手势控制" if self.hand_only else "手势识别 · 手指即时控制" if not self.arm_gestures else "手势识别 · 手臂模拟控制")
        self.gesture_panel_title = a.itemAt(0).widget()
        self.gesture = label("—", "value")
        a.addWidget(self.gesture)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setMaximum(self.cfg["confirm_ms"])
        a.addWidget(self.progress)
        self.duration = label("", "muted")
        a.addWidget(self.duration)
        a = panel(rail, "机器狗运动状态")
        self.robot_preview = RobotPreview()
        self.robot_preview.simulated = robot_endpoint is None
        self.robot_title = a.itemAt(0).widget()
        a.addWidget(self.robot_preview)
        self.state = label("预览", "value")
        a.addWidget(self.state)
        self.fields = {}
        for key, name in [
            ("out", "虚拟输出"),
            ("cmd", "最近指令"),
            ("ack", "模拟应答"),
            ("pan", "水平设定"),
            ("tilt", "俯仰设定"),
        ]:
            row = QHBoxLayout()
            row.addWidget(label(name, "muted"))
            row.addStretch()
            self.fields[key] = label()
            row.addWidget(self.fields[key])
            a.addLayout(row)
        a = panel(rail, "事件记录")
        self.history = label("", "muted")
        self.history.setMinimumHeight(90)
        a.addWidget(self.history)
        if self.hand_panel:
            self.hand_panel.setParent(right)
            rail.addWidget(self.hand_panel)
        rail.addStretch()
        latency = panel(center, "视觉帧年龄")
        latency_row = QHBoxLayout()
        self.latency_value = label("— ms", "value")
        latency_row.addWidget(self.latency_value)
        latency_row.addStretch()
        latency_row.addWidget(label("源帧请求至当前时刻 / 不代表机械响应延迟", "muted"))
        latency.addLayout(latency_row)
        self.status = label("", "muted")
        layout.addWidget(self.status)
        self.engine = Desktop(config, out, source, robot_endpoint=robot_endpoint)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(33)
        QApplication.instance().installEventFilter(self)

    def show_sources(self):
        self.sources_dialog.show()
        self.sources_dialog.raise_()
        self.sources_dialog.activateWindow()

    def select_target(self, x, y):
        if x >= 0:
            source = self.engine.output.get("pose") if self.engine.output else None
            if source:
                f = source.frame
                w, h = f.width, f.height
                r = min(self.viewer.width() / w, self.viewer.height() / h)
                ox, oy = (self.viewer.width() - w * r) / 2, (self.viewer.height() - h * r) / 2
                x, y = (x - ox) / r, (y - oy) / r
            self.engine.send("track_select", (x, y))
        if self.box_selectable():
            self.engine.send("select")

    def box_selectable(self):
        return bool(
            self.engine.output
            and self.engine.output["pose"]
            and self.engine.output["pose"].center
            and not self.engine.output["pose"].error
        )

    def offset(self):
        self.engine.send("offset", (self.sliders[0].value(), self.sliders[1].value() + 20))

    def change(self, source):
        self.source = source
        self.engine.send("source", source)

    def open_wifi_from_fields(self):
        from .openmv import tcp_endpoint

        host = self.openmv_wifi_host.text().strip()
        for prefix in ("openmv:", "tcp:"):
            if host.startswith(prefix):
                host = host[len(prefix):].strip()
        if host and ":" not in host:
            host = f"{host}:{self.openmv_wifi_port.value()}"
        try:
            address, port = tcp_endpoint(host)
        except ValueError as exc:
            self.hint.setText(str(exc))
            return
        self.change(f"openmv:tcp:{address}:{port}")

    def browse(self):
        self.engine.send("stop")
        path, _ = QFileDialog.getOpenFileName(
            self, "选择录像", "", "本地录像 (*.avi *.mp4 *.mkv *.mov *.webm *.m4v)"
        )
        if path:
            self.change(Path(path))

    def takeover(self):
        if self.engine.output["state"] == "STOPPED":
            self.engine.send("reset")
            self.engine.send("manual_arm")
        else:
            self.engine.send("takeover")

    def eventFilter(self, obj, event):
        if event.type() == QEvent.KeyPress and event.key() == Qt.Key_Space:
            self.engine.send("stop")
            return True
        # Keep window activation tracking in the application event filter.
        # Overriding QMainWindow.event() and calling super().event() crashes
        # inside shiboken6 on PySide6 6.12 when Windows activates/deactivates
        # the window, taking the whole desktop process down with it.
        if obj is self and event.type() == QEvent.WindowDeactivate:
            self.engine.send("blur")
        elif obj is self and event.type() == QEvent.WindowActivate:
            self.engine.send("focus")
        return False

    def closeEvent(self, e):
        self.timer.stop()
        self.sources_dialog.close()
        QApplication.instance().removeEventFilter(self)
        self.engine.close()
        e.accept()

    def show_hands(self, s):
        sim = s["source"] == "sim"
        self.hand_panel.setVisible(not sim)
        self.sim_panel.setVisible(sim)
        for i, (title, subtitle, progress) in enumerate(self.hand_rows):
            if i >= len(s["hands"]):
                title.setText(f"{i + 1}   —")
                subtitle.setText("等待手部入镜" if i == 0 else "未检测到第二只手")
                progress.setValue(0)
                continue
            hand = s["hands"][i]
            name = (
                "手部已跟踪"
                if hand["issue"] == "短时光流跟踪"
                else "手部已检测"
                if hand["issue"] == "未确定手势"
                else hand["issue"] or NAMES[hand["gesture"]]
            )
            if hand.get("finger_count") in (1, 2, 3, 4):
                name += f" · {hand['finger_count']}指"
            if hand["direction"]:
                name += " · " + hand["direction"]
            title.setText(f"{i + 1}   {name}")
            if self.hand_only:
                if ready_finger_count(hand) is not None:
                    subtitle.setText(f"已识别 {hand['finger_count']} 指，立即执行")
                elif hand.get("finger_ready") and hand.get("finger_command") is None:
                    subtitle.setText(f"已识别 {hand['finger_count']} 指，确认切换中…")
                elif hand.get("gesture") == "Closed_Fist":
                    subtitle.setText("握拳 → 握手")
                elif hand.get("gesture") == "Thumb_Up":
                    subtitle.setText("拇指向上 → 跳跃")
                elif hand.get("gesture") == "Thumb_Down":
                    subtitle.setText("拇指向下 → 立即停止")
                elif hand["issue"] == "短时光流跟踪":
                    subtitle.setText("短时补偿，动作停用")
                elif hand["issue"]:
                    subtitle.setText(hand["issue"] + " · 请伸出 1–4 指")
                else:
                    subtitle.setText("已检测到手，请伸出 1–4 指")
                continue
            finger_held = s["source_ms"] - hand.get("finger_since", hand["since"])
            held = min(progress.maximum(), finger_held if hand.get("finger_ready") else s["source_ms"] - hand["since"])
            stable = hand.get("finger_stable", False) if hand.get("finger_ready") else hand["stable"]
            status = "已稳定" if stable else f"候选 {held} ms"
            subtitle.setText(
                f"21 点已检出，{hand['finger_count']} 指控制候选 · {status}"
                if hand.get("finger_ready")
                else "21 点已检出，未确定手势仍可跟随"
                if hand["issue"] == "未确定手势"
                else "短时补偿，手势动作停用"
                if hand["issue"] == "短时光流跟踪"
                else "请调整手势或距离"
                if hand["issue"]
                else f"置信度 {hand['score']:.0%}   ·   {status}"
            )
            progress.setValue(held)

    def refresh(self):
        engine = self.engine
        engine.heartbeat = engine.clock()
        if engine.finished.is_set():
            self.show_hands({"hands": [], "source": self.source})
            self.viewer.info = {"error": True}
            self.viewer.update()
            self.hint.setText(engine.error or "控制已结束")
            self.state.setText("停止锁定")
            self.fields["out"].setText("停止")
            return
        s = engine.output
        if not s:
            return
        self.hand_only = engine.hand_only
        immediate_hand = self.hand_only or not self.arm_gestures
        self.follow_button.setVisible(True)
        self.follow_button.setToolTip(
            "只跟随画面中的手部位置；不使用肩颈、头部或人体模型。"
            if self.hand_only
            else "跟随画面中的人体、头部或手部。"
        )
        self.select.setVisible(not self.hand_only)
        self.enable.setVisible(not self.hand_only)
        self.progress.setVisible(not immediate_hand)
        for _, _, bar in self.hand_rows:
            bar.setVisible(not immediate_hand)
        self.gesture_panel_title.setText(
            "手势识别 · 即时手势控制" if self.hand_only else "手势识别 · 手指即时控制" if not self.arm_gestures else "手势识别 · 手臂模拟控制"
        )
        state = s["state"]
        pose = s["pose"]
        self.show_hands(s)
        self.viewer.info = s
        self.viewer.update()
        sim = s["source"] == "sim"
        camera = type(s["source"]) is int
        openmv = isinstance(s["source"], str) and s["source"].startswith("openmv:")
        wifi = isinstance(s["source"], str) and s["source"].startswith("openmv:tcp:")
        demo = s["source"] == STUDIO
        for b, active in zip(
            (self.sim, self.video, self.file, self.camera, self.openmv, self.openmv_wifi),
            (
                sim,
                demo,
                not (sim or camera or demo or openmv),
                camera,
                openmv and not wifi,
                wifi,
            ),
        ):
            b.setChecked(active)
        for key, b in self.buttons.items():
            b.setEnabled(sim)
            b.setChecked(sim and engine.pose_name == key)
        for slider in self.sliders:
            slider.setEnabled(sim)
        self.origin.setText(
            "模拟关键点"
            if sim
            else "摄像头 " + str(s["source"])
            if camera
            else "OpenMV Wi-Fi " + s["source"].partition("openmv:tcp:")[2]
            if wifi
            else "OpenMV USB " + s["source"].partition(":")[2]
            if openmv
            else "示例录像"
            if demo
            else Path(s["source"]).name[:26]
        )
        self.mode.setText(
            "离线模拟"
            if sim
            else f"Hands only    {s['position']} / {s['total']}"
            if self.hand_only and s["total"]
            else "Hands only"
            if self.hand_only
            else f"Pose + Hands    {s['position']} / {s['total']}"
            if s["total"]
            else "Pose + Hands"
        )
        self.seek.setVisible(bool(s["total"]))
        if s["total"] and not self.seek.isSliderDown():
            self.seek.setRange(0, s["total"] - 1)
            self.seek.setValue(max(0, s["position"] - 1))
        self.openmv_live = openmv
        if s.get("robot_simulated", True):
            robot_badge = "机器狗运动仅模拟 · 本地推理"
        elif s.get("robot_online", False):
            robot_badge = "WAVEGO 在线 · 自动寻址"
        elif s.get("robot_discovering", False):
            robot_badge = "WAVEGO 离线 · 正在查找"
        else:
            robot_badge = "WAVEGO 离线 · 等待安全重试"
        self.hardware_badge.setText(robot_badge)
        self.state.setText(TEXT.get(state, state))
        self.robot_preview.simulated = s.get("robot_simulated", True)
        self.robot_title.setText("机器狗运动状态 · " + ("模拟" if s.get("robot_simulated", True) else "WAVEGO 台架"))
        self.robot_preview.setToolTip("模拟输出" if s.get("robot_simulated", True) else "WAVEGO 指令接口状态，HTTP 200/串口写入不代表足端已完成动作")
        self.robot_preview.action = s["action"]
        self.robot_preview.update()
        self.latency_value.setText(f"{s['age']} ms" if s["age"] >= 0 else "— ms")
        if s.get("preview_only"):
            self.latency_value.setText(
                f"{s['age']} ms · 延后" if s["age"] >= 0 else "画面延后"
            )
        if self.openmv_live:
            self.hardware_badge.setText(
                "OpenMV 相机实时   ·   云台范围 30°–150°"
                if s["gimbal_supported"]
                else "OpenMV 相机实时   ·   云台固件待确认"
            )
        self.follow_button.setEnabled(not sim and not s["error"])
        physical = isinstance(s["source"], str) and s["source"].startswith("openmv:")
        self.gimbal_controls.setVisible(physical)
        self.gimbal_readout.setVisible(physical)
        for control in self.gimbal_buttons:
            control.setEnabled(bool(s["gimbal_supported"] and not s["error"]))
        ack_angles = s.get("hardware_gimbal_angles")
        self.gimbal_readout.setText(
            f"板端设定回报  水平 {ack_angles[0]}°  俯仰 {ack_angles[1]}°  ·  手动调整会关闭跟随"
            if ack_angles is not None else "等待板端角度设定回报"
        )
        follow_verb = "关闭追手" if self.hand_only else "关闭相机跟随"
        follow_start = "启用追手" if self.hand_only else "启用相机跟随"
        follow_scope = "（实物 30°–150°）" if self.openmv_live else "（模拟）"
        self.follow_button.setText(
            (follow_verb if s["track_enabled"] else follow_start) + follow_scope
        )
        one_shot = s.get("one_shot")
        if one_shot:
            self.gesture.setText(HAND_TEXT.get(one_shot, ACTION.get(one_shot, one_shot)) + " · 执行中")
        else:
            self.gesture.setText(
                (HAND_TEXT if immediate_hand else TEXT).get(pose.gesture, "—") if pose else "—"
            )
        self.duration.setText(
            "1–4 指立即执行 · 握拳握手 · 拇指上跳 / 下停"
            if immediate_hand
            else f"候选保持   {s['held']} / {self.cfg['confirm_ms']} ms"
        )
        if not immediate_hand:
            self.progress.setValue(min(s["held"], self.cfg["confirm_ms"]))
        for key, value in zip(
            self.fields,
            [
                ACTION[s["action"]],
                ACTION[s["last_cmd"]],
                "已响应" if s["ack"] == "sim_ack" else "—",
                *(f"{v:+.1f}°" for v in (
                    tuple(a - 90 for a in ack_angles) if physical and ack_angles is not None
                    else s["track_angles"] if s["track_enabled"] else s["angles"]
                )),
            ],
        ):
            self.fields[key].setText(value)
        self.history.setText(
            "\n".join(f"{t / 1000:6.2f} s    {WHY.get(k, k)}" for t, st, k in s["events"][:5])
        )
        ok = (
            pose
            and not pose.error
            and pose.gesture != "STOP"
            and 0 <= s["control_age_ms"] < self.cfg["fresh_ms"]
            and not s["error"]
        )
        hand_ok = any(
            h.get("finger_stable") and h.get("finger_count") in (1, 2, 3, 4)
            for h in s["hands"]
        )
        self.select.setEnabled(
            bool(ok and not self.hand_only and state == "PREVIEW" and s["selected"] is None)
        )
        self.enable.setEnabled(
            bool(
                ok
                and not self.hand_only
                and state == "TRACKING"
                and s["neutral"] is not None
                and s["source_ms"] - s["neutral"] >= self.cfg["neutral_ms"]
            )
        )
        # A live source normally delivers at ~5 FPS, so request-to-display age
        # crosses the 300 ms motion freshness limit between frames.  Using that
        # instantaneous age for button styling made the primary button flash
        # disabled and swallowed clicks.  Keep the control visible/clickable
        # while the session has a live camera; Supervisor evaluates the queued
        # click only against a fresh observation and still enforces every stop.
        camera_contact = bool(s["ready"] and s["age"] >= 0 and not s["error"])
        self.reset.setEnabled(bool(camera_contact and s["can_reset"] and state == "STOPPED"))
        self.manual.setText(
            "授权点动" if state == "STOPPED" else "退出点动" if state == "MANUAL" else "人工接管"
        )
        self.manual.setEnabled(state != "STOPPED" or self.reset.isEnabled())
        for b in self.jogs:
            b.setEnabled(state == "MANUAL")
        hint = {
            "PREVIEW": "保持单手指势会自动启动手部控制；也可以选择操作者后启用完整姿态控制。"
            if hand_ok
            else "点击画面中的人或选择操作者，保持单人入镜 1 秒。"
            if s["selected"] is None
            else "正在锁定，请保持姿态稳定…",
            "TRACKING": "双臂自然下垂 0.5 秒，再启用手势。"
            if not self.enable.isEnabled()
            else "已准备好，点击“启用手势”。",
            "READY": "1 指前进，2 指左转，3 指右转，4 指后退。双腕举起停止。",
            "MOVING": "正在模拟运动，放下手臂可停车。",
            "MANUAL": "按住点动，松开立即停车。",
            "STOPPED": (
                "已立即停车；画面与网络恢复后会自动回到预览。"
                if s["reason"] in RECOVERABLE_STOPS
                else WHY.get(s["reason"], s["reason"]) + "  ·  点击人工复位，再伸出手势。"
            ),
        }[state]
        if s.get("focused", True) is False and state == "PREVIEW":
            hint = "窗口未聚焦。点击此窗口后，抬手做手势即可开始手部控制。"
        elif pose and pose.error and state != "STOPPED":
            hint = WHY.get(pose.error, pose.error) + "，请让肩、肘和手腕完整入镜。"
        if s["hands"] and pose and pose.error and not s["track_enabled"]:
            hint = "手部预览可用。若要启用手臂控制，请让一人的肩、肘和手腕完整入镜。"
        if immediate_hand:
            ready_now = next(
                (
                    h
                    for h in s["hands"]
                    if ready_finger_count(h) is not None
                ),
                None,
            )
            if s.get("one_shot"):
                hint = (
                    f"正在执行{ACTION.get(s['one_shot'], s['one_shot'])}… "
                    "机器狗会先完成这个动作；期间普通控制/急停可能无法即时响应，请等结束后再举手势。"
                )
            elif state == "STOPPED":
                hint = (
                    "已立即停车；画面与网络恢复后会自动回到预览，再次举手势即可。"
                    if s["reason"] in RECOVERABLE_STOPS
                    else WHY.get(s["reason"], s["reason"]) + "  ·  点击人工复位，再伸出手势。"
                )
            elif state == "MOVING":
                hint = "已识别手部手势，正在执行。保持单手 1–4 指；松开或停止手势会结束动作。"
            elif state == "READY":
                hint = "已识别手部手势，正在启动动作…"
            elif state == "MANUAL":
                hint = "按住点动，松开立即停车。"
            elif not s.get("focused", True):
                hint = "窗口未聚焦。点击此窗口后，举起单手 1–4 指即可开始手部控制。"
            elif ready_now is not None:
                ready_count = ready_finger_count(ready_now)
                hint = (
                    f"已识别 {ready_count} 指 · "
                    f"{ACTION.get({1: 'FORWARD', 2: 'LEFT', 3: 'RIGHT', 4: 'BACKWARD'}[ready_count], '—')}"
                    "，立即执行。"
                )
            else:
                hint = (
                    "举起单手：1–4 指立即前进/左转/右转/后退；握拳握手，拇指向上跳跃，拇指向下立即停止。"
                    "画面或网络超时会自动停车，恢复后回到预览；失焦后需要人工复位。"
                )
        if s["track_enabled"]:
            if self.hand_only:
                hint = (
                    f"追手：{s['track_status']}。只跟随平滑后的手部关键点，不启用肩颈或人体模型。"
                )
                if not self.openmv_live:
                    hint += "跟随角度仅为模拟。"
                elif s["gimbal_supported"] is False:
                    hint += "当前板端固件尚未报告云台接口，舵机命令未发送。"
                else:
                    hint += "多只手时可点击候选框选一只；舵机范围 30°–150°。"
            else:
                hint = s["track_status"] + "。点击候选框可选定目标。"
                if not self.openmv_live:
                    hint += "跟随角度仅为模拟。"
                elif s["gimbal_supported"] is False:
                    hint += "当前板端固件尚未报告云台接口，舵机命令未发送。"
                else:
                    hint += "头脸优先，其次手部、身体。舵机范围 30°–150°。"
        if not s["ready"]:
            hint = "正在加载本地模型或打开视频源…"
        if s["error"]:
            hint = s["error"][:90] + "  ·  请重新接入。"
        elif s.get("stream_notice") and s["ready"]:
            hint = s["stream_notice"]
        if (
            not s.get("robot_simulated", True)
            and not s.get("robot_online", False)
            and s["ready"]
            and not s["error"]
        ):
            hint = (
                "正在查找 WAVEGO 机器狗，请确认它已开机并连上同一个热点…"
                if s.get("robot_discovering", False)
                else "WAVEGO 机器狗离线，正在自动重试连接；重新上线后无需重启软件。"
            )
        self.hint.setText(hint)
        detail = (
            f"有效帧率   {s['rate']} FPS       画面龄   {s['age'] if s['age'] >= 0 else '—'} ms       "
            f"控制龄   {s['control_age_ms'] if s['control_age_ms'] >= 0 else '—'} ms       "
            f"覆盖帧   {s['drops']}       换源   {s['stream'] - 1}       链路重连   {s['reconnects']}       "
            f"虚拟往返   {'0 ms' if s['ack'] else '—'}       记录   {engine.journal.run_id[:8]}"
        )
        self.status.setText(
            (f"追手  {s['track_status']}  ·  " if s["track_enabled"] else "")
            + f"{s['log_error'] or detail}"
            if self.hand_only
            else f"相机跟随  {s['track_status']}  ·  "
            f"{('实物 30°–150°' if s['gimbal_supported'] else '舵机接口未就绪') if self.openmv_live else '仅模拟角度'}  |  {s['log_error'] or detail}"
        )


def launch(config, out, source, robot_endpoint=None):
    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    window = Window(config, out, source, robot_endpoint=robot_endpoint)
    window.show()
    window.raise_()
    window.activateWindow()
    QTimer.singleShot(250, window.activateWindow)
    return app.exec()
