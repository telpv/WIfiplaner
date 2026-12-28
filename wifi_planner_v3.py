import csv
import json
import math
import sqlite3
import sys
from pathlib import Path
import cv2
import numpy as np
import os
import site
from pathlib import Path

user_site = Path(site.getusersitepackages())
for folder in ("shiboken6", "PySide6"):
    dll_dir = user_site / folder
    if dll_dir.exists():
        os.add_dll_directory(str(dll_dir))
        os.environ["PATH"] = str(dll_dir) + os.pathsep + os.environ.get("PATH", "")

os.environ["QT_QPA_PLATFORM_PLUGIN_PATH"] = str(user_site / "PySide6" / "plugins" / "platforms")

from PySide6.QtCore import QPointF, QRectF, Qt, QThread, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QImage,
    QPainter,
    QPen,
    QPixmap,
    QPolygonF,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGraphicsEllipseItem,
    QGraphicsLineItem,
    QGraphicsPixmapItem,
    QGraphicsPolygonItem,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from wifi_tools import auto_place_access_points, export_bom, import_pricelist
from gost_pdf import GostStampDialog, export_gost_project_pdf, install_ru_clipboard_fix

os.environ["QT_PLUGIN_PATH"] = str(user_site / "PySide6" / "plugins")
os.environ["QT_QPA_PLATFORM_PLUGIN_PATH"] = str(user_site / "PySide6" / "plugins" / "platforms")


if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
else:
    APP_DIR = Path(__file__).resolve().parent

DB_NAME = str(APP_DIR / "hardware.db")


WALL_TYPES = {
    "Бетон (18 дБ)": {"color": QColor(220, 38, 38), "width": 5, "loss": 18},
    "Стеклопакет с напылением (12 дБ)": {
        "color": QColor(14, 165, 233),
        "width": 3,
        "loss": 12,
    },
    "Кирпич (8 дБ)": {"color": QColor(234, 88, 12), "width": 4, "loss": 8},
    "Гипсокартон (3 дБ)": {"color": QColor(59, 130, 246), "width": 2, "loss": 3},
}

ENV_PROFILES = {
    "Бизнес-центр / Офис (средний шум)": {"radius_m": 14.0, "noise_db": 4},
    "Торговый центр / Ритейл (высокий шум)": {"radius_m": 11.0, "noise_db": 8},
    "Склад / Производство (большие пролеты)": {"radius_m": 20.0, "noise_db": 5},
    "Отель / Апартаменты (плотные стены)": {"radius_m": 10.0, "noise_db": 3},
    "Коттедж / Частный дом (низкий шум)": {"radius_m": 18.0, "noise_db": 1},
}


def segments_intersect(ax1, ay1, ax2, ay2, bx1, by1, bx2, by2) -> bool:
    """Быстрая проверка пересечения двух отрезков (луч от ТД до точки и стена)."""
    d1x, d1y = ax2 - ax1, ay2 - ay1
    d2x, d2y = bx2 - bx1, by2 - by1
    denom = d1x * d2y - d1y * d2x
    if abs(denom) < 1e-9:
        return False
    t = ((bx1 - ax1) * d2y - (by1 - ay1) * d2x) / denom
    u = ((bx1 - ax1) * d1y - (by1 - ay1) * d1x) / denom
    return 0.0 <= t <= 1.0 and 0.0 <= u <= 1.0


def detect_walls_from_image(
    image_path: str, min_thickness: int = 3, min_length: int = 35
) -> list[tuple[float, float, float, float]]:
    """Распознавание капитальных тёмных стен на чертеже без внешних зависимостей (QImage + NumPy)."""
    img = QImage(image_path).convertToFormat(QImage.Format_Grayscale8)
    if img.isNull():
        return []

    w, h = img.width(), img.height()
    ptr = img.bits()
    arr = np.frombuffer(ptr, dtype=np.uint8).reshape((h, img.bytesPerLine()))[:, :w]

    # Выделяем тёмные пиксели (стены)
    dark = arr < 130
    k = max(2, min_thickness)

    # Быстрая морфологическая фильтрация (отсеиваем тонкий текст и мебель)
    # Проверяем плотность тёмных пикселей в окне k x k
    from numpy.lib.stride_tricks import sliding_window_view

    if h <= k or w <= k:
        return []
    windows = sliding_window_view(dark, (k, k))
    thick = windows.all(axis=(-2, -1))

    segments: list[tuple[float, float, float, float]] = []
    step = max(2, k // 2)

    # Поиск горизонтальных участков стен
    for y in range(0, thick.shape[0], step):
        row = thick[y]
        x = 0
        while x < row.shape[0]:
            if row[x]:
                start_x = x
                while x < row.shape[0] and row[x]:
                    x += 1
                if (x - start_x) >= min_length:
                    cy = float(y + k // 2)
                    segments.append((float(start_x), cy, float(x + k // 2), cy))
            else:
                x += 1

    # Поиск вертикальных участков стен
    for x in range(0, thick.shape[1], step):
        col = thick[:, x]
        y = 0
        while y < col.shape[0]:
            if col[y]:
                start_y = y
                while y < col.shape[0] and col[y]:
                    y += 1
                if (y - start_y) >= min_length:
                    cx = float(x + k // 2)
                    segments.append((cx, float(start_y), cx, float(y + k // 2)))
            else:
                y += 1

    return segments


class PriceImportThread(QThread):
    progress = Signal(int, str)
    finished_ok = Signal(int, int)
    failed = Signal(str)

    def __init__(self, db_path: str, file_path: str):
        super().__init__()
        self.db_path = db_path
        self.file_path = file_path

    def run(self):
        try:
            imp, skip = import_pricelist(
                self.db_path,
                self.file_path,
                progress_cb=lambda p, msg: self.progress.emit(p, msg),
            )
            self.finished_ok.emit(imp, skip)
        except Exception as e:
            self.failed.emit(str(e))


class ZoomableGraphicsView(QGraphicsView):
    """Поле чертежа с зумом колёсиком мыши и перетаскиванием средней/правой кнопкой."""

    def __init__(self, scene: QGraphicsScene):
        super().__init__(scene)
        self.setRenderHint(QPainter.Antialiasing)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.AnchorUnderMouse)
        self._panning = False
        self._pan_start = QPointF()

    def wheelEvent(self, event):
        factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
        self.scale(factor, factor)

    def mousePressEvent(self, event):
        if event.button() in (Qt.MiddleButton, Qt.RightButton):
            if self.scene().mode != "ZONE":
                self._panning = True
                self._pan_start = event.position()
                self.setCursor(Qt.ClosedHandCursor)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._panning:
            delta = event.position() - self._pan_start
            self._pan_start = event.position()
            self.horizontalScrollBar().setValue(
                int(self.horizontalScrollBar().value() - delta.x())
            )
            self.verticalScrollBar().setValue(
                int(self.verticalScrollBar().value() - delta.y())
            )
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._panning and event.button() in (Qt.MiddleButton, Qt.RightButton):
            self._panning = False
            self.setCursor(Qt.ArrowCursor)
            event.accept()
            return
        super().mouseReleaseEvent(event)
class APGraphicsItem(QGraphicsEllipseItem):
    def __init__(self, x: float, y: float, ap_data: dict, radius_px: float, on_move_cb):
        super().__init__(-8, -8, 16, 16)
        self.setPos(x, y)
        self.ap_data = ap_data
        self.radius_px = radius_px
        self.on_move_cb = on_move_cb

        self.setBrush(QBrush(QColor(16, 185, 129)))
        self.setPen(QPen(Qt.black, 1.5))
        self.setFlags(
            QGraphicsEllipseItem.ItemIsMovable
            | QGraphicsEllipseItem.ItemIsSelectable
            | QGraphicsEllipseItem.ItemSendsGeometryChanges
        )
        self.setZValue(10)
        self.setToolTip(
            f"{ap_data['vendor']} {ap_data['model']} ({ap_data['wifi_standard']})"
        )

        self.zone = QGraphicsEllipseItem(
            -radius_px, -radius_px, radius_px * 2, radius_px * 2, parent=self
        )
        self.zone.setBrush(QBrush(QColor(34, 197, 94, 32)))
        self.zone.setPen(QPen(QColor(22, 163, 74, 120), 1, Qt.DashLine))
        self.zone.setZValue(-1)

    def update_radius(self, radius_px: float, show_circle: bool = True):
        self.radius_px = radius_px
        self.zone.setRect(-radius_px, -radius_px, radius_px * 2, radius_px * 2)
        self.zone.setVisible(show_circle)

    def itemChange(self, change, value):
        if change == QGraphicsEllipseItem.ItemPositionHasChanged and self.on_move_cb:
            self.on_move_cb()
        return super().itemChange(change, value)


class FloorPlanScene(QGraphicsScene):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.mode = "AP"  # AP, WALL, ZONE, CALIBRATE
        self.current_wall_type = "Бетон (18 дБ)"
        self.current_ap_data = None
        self.pixels_per_meter = 20.0
        self.profile_radius_m = 14.0
        self.profile_noise_db = 4
        self.seamless = True
        self.show_heatmap = True

        self.start_point = None
        self.temp_line = None
        self.walls = []
        self.ap_items: list[APGraphicsItem] = []

        # Граница расчётной зоны (полигон)
        self.zone_points: list[QPointF] = []
        self.zone_poly_item: QGraphicsPolygonItem | None = None
        self.temp_zone_lines: list[QGraphicsLineItem] = []

        # Слой тепловой карты и фонового плана
        self.plan_pixmap_item: QGraphicsPixmapItem | None = None
        self.heatmap_item: QGraphicsPixmapItem | None = None
        self.plan_path = ""
        self.on_update_callback = None
        self.on_scale_changed = None

    def calc_radius_px(self, ap_data: dict) -> float:
        tx = float(ap_data.get("tx_power_dbm") or 20)
        gain = float(ap_data.get("antenna_gain_dbi") or 4.0)
        power_factor = 1.0 + ((tx + gain) - 24.0) * 0.03
        roam_factor = 0.82 if self.seamless else 1.0
        radius_m = max(4.0, self.profile_radius_m * power_factor * roam_factor)
        return radius_m * self.pixels_per_meter

    def mousePressEvent(self, event):
        pos = event.scenePos()
        if self.mode == "ZONE":
            if event.button() == Qt.LeftButton:
                self.zone_points.append(pos)
                if len(self.zone_points) > 1:
                    p_prev = self.zone_points[-2]
                    line = QGraphicsLineItem(p_prev.x(), p_prev.y(), pos.x(), pos.y())
                    line.setPen(QPen(QColor(168, 85, 247), 2, Qt.DashLine))
                    line.setZValue(8)
                    self.addItem(line)
                    self.temp_zone_lines.append(line)
                return
            elif event.button() == Qt.RightButton and len(self.zone_points) >= 3:
                self.finalize_zone_polygon()
                return

        if event.button() == Qt.LeftButton:
            if self.mode == "WALL":
                self.start_point = pos
                cfg = WALL_TYPES[self.current_wall_type]
                self.temp_line = QGraphicsLineItem(pos.x(), pos.y(), pos.x(), pos.y())
                self.temp_line.setPen(QPen(cfg["color"], cfg["width"]))
                self.temp_line.setFlag(QGraphicsLineItem.ItemIsSelectable, True)
                self.temp_line.setZValue(5)
                self.addItem(self.temp_line)
                return
            elif self.mode == "CALIBRATE":
                self.start_point = pos
                self.temp_line = QGraphicsLineItem(pos.x(), pos.y(), pos.x(), pos.y())
                self.temp_line.setPen(QPen(QColor(147, 51, 234), 2, Qt.DashDotLine))
                self.temp_line.setZValue(9)
                self.addItem(self.temp_line)
                return
            elif self.mode == "AP" and self.current_ap_data:
                clicked = [
                    it
                    for it in self.items(pos)
                    if isinstance(it, APGraphicsItem)
                ]
                if not clicked:
                    self.place_ap(pos.x(), pos.y(), self.current_ap_data)
                    return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if self.mode == "ZONE" and len(self.zone_points) >= 3:
            self.finalize_zone_polygon()
            return
        super().mouseDoubleClickEvent(event)

    def finalize_zone_polygon(self):
        for ln in self.temp_zone_lines:
            self.removeItem(ln)
        self.temp_zone_lines.clear()

        if self.zone_poly_item:
            self.removeItem(self.zone_poly_item)

        poly = QPolygonF(self.zone_points)
        self.zone_poly_item = QGraphicsPolygonItem(poly)
        self.zone_poly_item.setPen(QPen(QColor(147, 51, 234), 3, Qt.DashLine))
        self.zone_poly_item.setBrush(QBrush(QColor(147, 51, 234, 15)))
        self.zone_poly_item.setFlag(QGraphicsPolygonItem.ItemIsSelectable, True)
        self.zone_poly_item.setZValue(4)
        self.addItem(self.zone_poly_item)
        self.zone_points.clear()
        self.rebuild_heatmap()

    def clear_zone_polygon(self):
        for ln in self.temp_zone_lines:
            self.removeItem(ln)
        self.temp_zone_lines.clear()
        self.zone_points.clear()
        if self.zone_poly_item:
            self.removeItem(self.zone_poly_item)
            self.zone_poly_item = None
        self.rebuild_heatmap()

    def mouseMoveEvent(self, event):
        if self.start_point and self.temp_line:
            pos = event.scenePos()
            self.temp_line.setLine(
                self.start_point.x(), self.start_point.y(), pos.x(), pos.y()
            )
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.start_point and self.temp_line:
            p1 = self.start_point
            p2 = event.scenePos()
            if self.mode == "WALL":
                if math.hypot(p2.x() - p1.x(), p2.y() - p1.y()) > 4:
                    self.walls.append(
                        {
                            "item": self.temp_line,
                            "type": self.current_wall_type,
                            "x1": p1.x(),
                            "y1": p1.y(),
                            "x2": p2.x(),
                            "y2": p2.y(),
                        }
                    )
                    self.rebuild_heatmap()
                else:
                    self.removeItem(self.temp_line)
            elif self.mode == "CALIBRATE":
                dist_px = math.hypot(p2.x() - p1.x(), p2.y() - p1.y())
                self.removeItem(self.temp_line)
                if dist_px > 5:
                    meters, ok = QInputDialog.getDouble(
                        None,
                        "Калибровка масштаба",
                        "Длина отрезка в метрах:",
                        5.0,
                        0.2,
                        500.0,
                        2,
                    )
                    if ok and meters > 0:
                        self.pixels_per_meter = dist_px / meters
                        if self.on_scale_changed:
                            self.on_scale_changed(self.pixels_per_meter)
                        self.refresh_all_radii()
            self.start_point = None
            self.temp_line = None
            if self.on_update_callback:
                self.on_update_callback()
            return
        super().mouseReleaseEvent(event)

    def add_wall_segment(self, x1: float, y1: float, x2: float, y2: float, wall_type: str):
        cfg = WALL_TYPES.get(wall_type, WALL_TYPES["Бетон (18 дБ)"])
        line = QGraphicsLineItem(x1, y1, x2, y2)
        line.setPen(QPen(cfg["color"], cfg["width"]))
        line.setFlag(QGraphicsLineItem.ItemIsSelectable, True)
        line.setZValue(5)
        self.addItem(line)
        self.walls.append(
            {
                "item": line,
                "type": wall_type,
                "x1": x1,
                "y1": y1,
                "x2": x2,
                "y2": y2,
            }
        )

    def _on_ap_moved(self):
        self.rebuild_heatmap()
        if self.on_update_callback:
            self.on_update_callback()

    def place_ap(self, x: float, y: float, ap_data: dict):
        radius_px = self.calc_radius_px(ap_data)
        item = APGraphicsItem(x, y, ap_data, radius_px, self._on_ap_moved)
        item.update_radius(radius_px, show_circle=not self.show_heatmap)
        self.addItem(item)
        self.ap_items.append(item)
        self.rebuild_heatmap()
        if self.on_update_callback:
            self.on_update_callback()

    def refresh_all_radii(self):
        for item in self.ap_items:
            item.update_radius(
                self.calc_radius_px(item.ap_data), show_circle=not self.show_heatmap
            )
        self.rebuild_heatmap()

    def rebuild_heatmap(self):
        """Строит тепловую карту покрытия (RSSI) с учётом затухания на стенах и обрезкой по зоне."""
        if self.heatmap_item:
            self.removeItem(self.heatmap_item)
            self.heatmap_item = None

        if not self.show_heatmap or not self.ap_items:
            return

        if self.zone_poly_item:
            bounds = self.zone_poly_item.polygon().boundingRect()
        elif self.plan_pixmap_item:
            bounds = self.plan_pixmap_item.boundingRect()
        else:
            bounds = self.itemsBoundingRect().adjusted(-60, -60, 60, 60)

        if bounds.width() < 10 or bounds.height() < 10:
            return

        step = max(8, int(min(bounds.width(), bounds.height()) / 110))
        cols = int(bounds.width() // step)
        rows = int(bounds.height() // step)
        if cols <= 1 or rows <= 1:
            return

        ppm = max(self.pixels_per_meter, 1.0)
        roam_penalty = 4.0 if self.seamless else 0.0
        noise_penalty = float(self.profile_noise_db)

        walls_parsed = [
            (
                w["x1"],
                w["y1"],
                w["x2"],
                w["y2"],
                float(WALL_TYPES.get(w["type"], {"loss": 10})["loss"]),
            )
            for w in self.walls
        ]
        aps_parsed = [
            (
                it.pos().x(),
                it.pos().y(),
                float(it.ap_data.get("tx_power_dbm") or 20)
                + float(it.ap_data.get("antenna_gain_dbi") or 4.0),
            )
            for it in self.ap_items
        ]

        poly = self.zone_poly_item.polygon() if self.zone_poly_item else None
        grid = np.zeros((rows, cols, 4), dtype=np.uint8)

        for r in range(rows):
            py = bounds.top() + (r + 0.5) * step
            for c in range(cols):
                px = bounds.left() + (c + 0.5) * step
                if poly is not None and not poly.containsPoint(
                    QPointF(px, py), Qt.OddEvenFill
                ):
                    continue

                best_rssi = -120.0
                for ax, ay, eirp in aps_parsed:
                    dist_m = max(0.8, math.hypot(px - ax, py - ay) / ppm)
                    # Потери в свободном пространстве (5 ГГц) + поправка на среду
                    fspl = 46.5 + 24.0 * math.log10(dist_m) + noise_penalty + roam_penalty
                    wall_loss = 0.0
                    for wx1, wy1, wx2, wy2, loss in walls_parsed:
                        if segments_intersect(ax, ay, px, py, wx1, wy1, wx2, wy2):
                            wall_loss += loss
                    rssi = eirp - fspl - wall_loss
                    if rssi > best_rssi:
                        best_rssi = rssi

                if best_rssi >= -62.0:
                    grid[r, c] = (34, 197, 94, 95)    # Отличный сигнал (зелёный)
                elif best_rssi >= -70.0:
                    grid[r, c] = (163, 230, 53, 85)   # Уверенный приём (салатовый)
                elif best_rssi >= -78.0:
                    grid[r, c] = (250, 204, 21, 75)   # Пограничная зона (жёлтый)
                elif best_rssi >= -85.0:
                    grid[r, c] = (249, 115, 22, 55)   # Слабый сигнал (оранжевый)

        qimg = QImage(grid.data, cols, rows, cols * 4, QImage.Format_RGBA8888).copy()
        pix = QPixmap.fromImage(
            qimg.scaled(
                int(bounds.width()),
                int(bounds.height()),
                Qt.IgnoreAspectRatio,
                Qt.SmoothTransformation,
            )
        )
        self.heatmap_item = QGraphicsPixmapItem(pix)
        self.heatmap_item.setPos(bounds.topLeft())
        self.heatmap_item.setZValue(1)
        self.addItem(self.heatmap_item)

    def delete_selected(self):
        changed = False
        for item in list(self.selectedItems()):
            if isinstance(item, APGraphicsItem):
                self.ap_items.remove(item)
                self.removeItem(item)
                changed = True
            elif isinstance(item, QGraphicsLineItem):
                self.walls = [w for w in self.walls if w["item"] != item]
                self.removeItem(item)
                changed = True
            elif item == self.zone_poly_item:
                self.clear_zone_polygon()
                changed = True
        if changed:
            self.rebuild_heatmap()
            if self.on_update_callback:
                self.on_update_callback()

    def clear_aps(self):
        for item in list(self.ap_items):
            self.removeItem(item)
        self.ap_items.clear()
        self.rebuild_heatmap()

    def clear_walls(self):
        for w in list(self.walls):
            self.removeItem(w["item"])
        self.walls.clear()
        self.rebuild_heatmap()


class WiFiPlannerApp(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Wi-Fi Проектировщик v7 (Десктоп + Heatmap & CV)")
        self.resize(1420, 900)

        icon_path = Path(getattr(sys, "_MEIPASS", APP_DIR)) / "wifi_icon.ico"
        if icon_path.exists():
            from PySide6.QtGui import QIcon

            self.setWindowIcon(QIcon(str(icon_path)))

        self.ensure_db()
        self.ap_catalog = self.load_hardware()
        self.init_ui()

    def ensure_db(self):
        conn = sqlite3.connect(DB_NAME)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS access_points (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                vendor TEXT NOT NULL,
                model TEXT NOT NULL UNIQUE,
                wifi_standard TEXT,
                mimo TEXT,
                tx_power_dbm INTEGER,
                antenna_gain_dbi REAL,
                max_clients INTEGER,
                poe_standard TEXT,
                power_consumption_w REAL,
                price_rub REAL
            )
            """
        )
        cnt = conn.execute("SELECT COUNT(*) FROM access_points").fetchone()[0]
        if cnt == 0:
            seed = [
                ("Keenetic", "Voyager Pro (KN-3510)", "Wi-Fi 6", "2x2", 20, 4.0, 100, "802.3af", 12.0, 12900),
                ("TP-Link", "EAP650", "Wi-Fi 6", "2x2", 22, 4.0, 120, "802.3at", 13.5, 14500),
                ("TP-Link", "EAP670", "Wi-Fi 6", "4x4", 25, 5.0, 250, "802.3at", 18.0, 21900),
                ("MikroTik", "cAP ax", "Wi-Fi 6", "2x2", 23, 5.5, 120, "802.3af/at", 9.0, 13800),
                ("Huawei", "AirEngine 5761-11", "Wi-Fi 6", "2x2", 20, 4.0, 150, "802.3af", 11.2, 24500),
                ("Ubiquiti", "UniFi U6-Pro", "Wi-Fi 6", "4x4", 22, 5.0, 300, "802.3at", 13.0, 19800),
            ]
            conn.executemany(
                "INSERT OR IGNORE INTO access_points VALUES (NULL,?,?,?,?,?,?,?,?,?,?)",
                seed,
            )
        conn.commit()
        conn.close()

    def load_hardware(self) -> list[dict]:
        conn = sqlite3.connect(DB_NAME)
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT * FROM access_points ORDER BY vendor, model").fetchall()
        conn.close()
        return [dict(r) for r in rows]

    def init_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QHBoxLayout(central)

        sidebar = QVBoxLayout()
        sidebar.setAlignment(Qt.AlignTop)

        # Файл и план
        row_file = QHBoxLayout()
        btn_plan = QPushButton("План (файл)")
        btn_plan.clicked.connect(self.load_floor_plan)
        btn_paste = QPushButton("Из буфера")
        btn_paste.setToolTip("Вставить скриншот плана из буфера обмена (Ctrl+V)")
        btn_paste.clicked.connect(self.paste_floor_plan)
        btn_save = QPushButton("Сохранить")
        btn_save.clicked.connect(self.save_project)
        btn_open = QPushButton("Открыть")
        btn_open.clicked.connect(self.open_project)
        row_file.addWidget(btn_plan)
        row_file.addWidget(btn_paste)
        row_file.addWidget(btn_save)
        row_file.addWidget(btn_open)
        sidebar.addLayout(row_file)

        # Материал стен и автопоиск
        sidebar.addWidget(QLabel("<b>1. Стены и автопоиск (CV):</b>"))
        self.wall_combo = QComboBox()
        self.wall_combo.addItems(list(WALL_TYPES.keys()))
        self.wall_combo.currentTextChanged.connect(
            lambda t: setattr(self.scene, "current_wall_type", t)
        )
        sidebar.addWidget(self.wall_combo)

        row_cv = QHBoxLayout()
        self.cv_thick_spin = QSpinBox()
        self.cv_thick_spin.setRange(2, 12)
        self.cv_thick_spin.setValue(4)
        self.cv_thick_spin.setPrefix("Толщ: ")
        self.cv_thick_spin.setSuffix(" пикс")

        btn_detect_walls = QPushButton("Найти стены на плане")
        btn_detect_walls.clicked.connect(self.run_wall_detection)
        row_cv.addWidget(self.cv_thick_spin)
        row_cv.addWidget(btn_detect_walls)
        sidebar.addLayout(row_cv)

        # Радиообстановка и роуминг
        sidebar.addWidget(QLabel("<b>2. Радиообстановка и нагрузка:</b>"))
        self.env_combo = QComboBox()
        self.env_combo.addItems(list(ENV_PROFILES.keys()))
        self.env_combo.currentTextChanged.connect(self.on_env_change)
        sidebar.addWidget(self.env_combo)

        row_clients = QHBoxLayout()
        self.seamless_cb = QCheckBox("Роуминг (k/v/r)")
        self.seamless_cb.setChecked(True)
        self.seamless_cb.toggled.connect(self.on_seamless_toggle)
        row_clients.addWidget(self.seamless_cb)

        self.heatmap_cb = QCheckBox("Тепловая карта")
        self.heatmap_cb.setChecked(True)
        self.heatmap_cb.toggled.connect(self.on_heatmap_toggle)
        row_clients.addWidget(self.heatmap_cb)
        sidebar.addLayout(row_clients)

        row_sess = QHBoxLayout()
        row_sess.addWidget(QLabel("Целевых сессий:"))
        self.clients_spin = QSpinBox()
        self.clients_spin.setRange(1, 5000)
        self.clients_spin.setValue(60)
        self.clients_spin.valueChanged.connect(self.update_bom)
        row_sess.addWidget(self.clients_spin)
        sidebar.addLayout(row_sess)

        # Оборудование и управление базой
        sidebar.addWidget(QLabel("<b>3. Оборудование и авторасчёт:</b>"))
        self.ap_combo = QComboBox()
        self.refresh_ap_combo()
        self.ap_combo.currentIndexChanged.connect(
            lambda i: setattr(self.scene, "current_ap_data", self.ap_combo.itemData(i))
        )
        sidebar.addWidget(self.ap_combo)

        row_db_1 = QHBoxLayout()
        btn_add_ap = QPushButton("+ В базу")
        btn_add_ap.clicked.connect(lambda: self.open_ap_dialog(edit_data=None))
        btn_edit_ap = QPushButton("Редактировать")
        btn_edit_ap.clicked.connect(self.edit_selected_ap)
        btn_del_ap = QPushButton("Удалить")
        btn_del_ap.clicked.connect(self.delete_selected_ap)
        row_db_1.addWidget(btn_add_ap)
        row_db_1.addWidget(btn_edit_ap)
        row_db_1.addWidget(btn_del_ap)
        sidebar.addLayout(row_db_1)

        row_db_2 = QHBoxLayout()
        btn_import = QPushButton("Импорт прайса")
        btn_import.clicked.connect(self.import_price_dialog)
        btn_export_db = QPushButton("Экспорт базы")
        btn_export_db.clicked.connect(self.export_hardware_db)
        row_db_2.addWidget(btn_import)
        row_db_2.addWidget(btn_export_db)
        sidebar.addLayout(row_db_2)

        self.import_bar = QProgressBar()
        self.import_bar.setVisible(False)
        sidebar.addWidget(self.import_bar)

        btn_auto = QPushButton("Авторасстановка ТД (по зоне / плану)")
        btn_auto.setStyleSheet(
            "background-color: #2563eb; color: white; font-weight: bold; padding: 6px;"
        )
        btn_auto.clicked.connect(self.run_auto_placement)
        sidebar.addWidget(btn_auto)

        # Смета и экспорт
        sidebar.addWidget(QLabel("<b>4. Спецификация и бюджет:</b>"))
        self.status_lbl = QLabel("Емкость: 0 сессий | PoE: 0 Вт")
        sidebar.addWidget(self.status_lbl)

        self.bom_table = QTableWidget(0, 3)
        self.bom_table.setHorizontalHeaderLabels(["Позиция", "Кол-во", "Сумма, ₽"])
        sidebar.addWidget(self.bom_table)

        self.total_lbl = QLabel("<b>Итого (с материалами ~15%): 0 ₽</b>")
        sidebar.addWidget(self.total_lbl)

        row_exp = QHBoxLayout()
        btn_xlsx = QPushButton("Выгрузить смету")
        btn_xlsx.clicked.connect(self.export_bom_dialog)
        btn_pdf = QPushButton("Проект в PDF")
        btn_pdf.clicked.connect(self.export_pdf)
        row_exp.addWidget(btn_xlsx)
        row_exp.addWidget(btn_pdf)
        sidebar.addLayout(row_exp)

        # Правая часть: Верхняя панель инструментов + Вкладки
        right_panel = QVBoxLayout()
        self.scene = FloorPlanScene()
        self.scene.on_update_callback = self.update_bom
        self.scene.on_scale_changed = lambda ppm: self.scale_lbl.setText(
            f"Масштаб: 1 м = {ppm:.1f} пикс."
        )
        if self.ap_catalog:
            self.scene.current_ap_data = self.ap_catalog[0]

        self.view = ZoomableGraphicsView(self.scene)
        right_panel.addLayout(self.build_plan_toolbar())

        self.tabs = QTabWidget()
        self.tabs.addTab(self.view, "Графический план")
        self.init_room_table_tab()
        right_panel.addWidget(self.tabs)

        root.addLayout(sidebar, 1)
        root.addLayout(right_panel, 3)

    def build_plan_toolbar(self) -> QHBoxLayout:
        bar = QHBoxLayout()
        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)

        modes = [
            ("Установка ТД", "AP"),
            ("Рисовать стены", "WALL"),
            ("Граница зоны (Полигон)", "ZONE"),
            ("Масштаб (линейка)", "CALIBRATE"),
        ]
        for idx, (label, mode_code) in enumerate(modes):
            btn = QPushButton(label)
            btn.setCheckable(True)
            if idx == 0:
                btn.setChecked(True)
            btn.clicked.connect(lambda _, m=mode_code: self.set_scene_mode(m))
            self.mode_group.addButton(btn, idx)
            bar.addWidget(btn)

        btn_clear_zone = QPushButton("Сброс зоны")
        btn_clear_zone.clicked.connect(self.scene.clear_zone_polygon)
        bar.addWidget(btn_clear_zone)

        btn_clear_walls = QPushButton("Очистить стены")
        btn_clear_walls.clicked.connect(self.scene.clear_walls)
        bar.addWidget(btn_clear_walls)

        btn_zoom_in = QPushButton("Зум +")
        btn_zoom_in.clicked.connect(lambda: self.view.scale(1.2, 1.2))
        btn_zoom_out = QPushButton("Зум -")
        btn_zoom_out.clicked.connect(lambda: self.view.scale(1 / 1.2, 1 / 1.2))
        bar.addWidget(btn_zoom_in)
        bar.addWidget(btn_zoom_out)

        self.scale_lbl = QLabel("Масштаб: 1 м = 20.0 пикс.")
        bar.addWidget(self.scale_lbl)
        return bar

    def set_scene_mode(self, mode_code: str):
        self.scene.mode = mode_code
        if mode_code == "ZONE":
            QMessageBox.information(
                self,
                "Граница расчётной зоны",
                "Кликайте левой кнопкой мыши по углам нужной области.\n"
                "Для замыкания контура нажмите правую кнопку мыши или сделайте двойной клик.",
            )

    def run_wall_detection(self):
        if not self.scene.plan_path or not Path(self.scene.plan_path).exists():
            QMessageBox.warning(
                self, "Автопоиск стен", "Сначала загрузите изображение плана (PNG/JPG)."
            )
            return

        segs = detect_walls_from_image(
            self.scene.plan_path,
            min_thickness=self.cv_thick_spin.value(),
            min_length=35,
        )
        if not segs:
            QMessageBox.information(
                self,
                "Автопоиск стен",
                "Капитальные стены не найдены. Попробуйте уменьшить параметр толщины.",
            )
            return

        poly = (
            self.scene.zone_poly_item.polygon() if self.scene.zone_poly_item else None
        )
        added = 0
        w_type = self.wall_combo.currentText()
        for x1, y1, x2, y2 in segs:
            if poly is not None:
                mid = QPointF((x1 + x2) / 2.0, (y1 + y2) / 2.0)
                if not poly.containsPoint(mid, Qt.OddEvenFill):
                    continue
            self.scene.add_wall_segment(x1, y1, x2, y2, w_type)
            added += 1

        self.scene.rebuild_heatmap()
        QMessageBox.information(
            self,
            "Автопоиск завершён",
            f"Распознано отрезков стен: {added}.\nЛишние линии можно выделить мышкой и удалить (Delete).",
        )

    def init_room_table_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)

        self.room_table = QTableWidget(0, 4)
        self.room_table.setHorizontalHeaderLabels(
            ["Помещение", "Площадь, м²", "Стены", "Клиентов"]
        )
        layout.addWidget(self.room_table)

        btns = QHBoxLayout()
        btn_add_row = QPushButton("+ Добавить помещение")
        btn_add_row.clicked.connect(self.add_room_row)
        btn_calc_rooms = QPushButton("Рассчитать ТД по таблице")
        btn_calc_rooms.clicked.connect(self.calc_from_room_table)
        btns.addWidget(btn_add_row)
        btns.addWidget(btn_calc_rooms)
        layout.addLayout(btns)

        self.tabs.addTab(tab, "Табличный ввод (Экспликация)")

    def add_room_row(self):
        r = self.room_table.rowCount()
        self.room_table.insertRow(r)
        self.room_table.setItem(r, 0, QTableWidgetItem(f"Помещение {r + 1}"))
        self.room_table.setItem(r, 1, QTableWidgetItem("60"))
        self.room_table.setItem(r, 2, QTableWidgetItem("Гипсокартон"))
        self.room_table.setItem(r, 3, QTableWidgetItem("15"))

    def calc_from_room_table(self):
        if not self.scene.current_ap_data:
            return
        total_area = 0.0
        total_users = 0
        for r in range(self.room_table.rowCount()):
            try:
                total_area += float(
                    self.room_table.item(r, 1).text().replace(",", ".")
                )
                total_users += int(self.room_table.item(r, 3).text())
            except Exception:
                continue
        if total_area <= 0:
            QMessageBox.warning(
                self, "Таблица", "Добавьте хотя бы одно помещение с площадью > 0."
            )
            return

        self.clients_spin.setValue(max(1, total_users))
        self.scene.clear_aps()
        pts = auto_place_access_points(
            walls=[],
            ap_spec=self.scene.current_ap_data,
            pixels_per_meter=self.scene.pixels_per_meter,
            profile_radius_m=self.scene.profile_radius_m,
            seamless_roaming=self.scene.seamless,
            fallback_area_m2=total_area,
        )
        for x, y, _ in pts:
            self.scene.place_ap(x, y, self.scene.current_ap_data)
        self.tabs.setCurrentIndex(0)
        QMessageBox.information(
            self,
            "Расчёт по таблице",
            f"Для общей площади {total_area:.0f} м² и {total_users} клиентов размещено ТД: {len(pts)} шт.",
        )

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            self.scene.delete_selected()
        elif (event.modifiers() & Qt.ControlModifier) and (
            event.key() == Qt.Key_V or event.text() in ("v", "V", "м", "М")
        ):
            self.paste_floor_plan()
            return
        super().keyPressEvent(event)

    def on_env_change(self, text: str):
        self.scene.profile_radius_m = ENV_PROFILES[text]["radius_m"]
        self.scene.profile_noise_db = ENV_PROFILES[text]["noise_db"]
        self.scene.refresh_all_radii()

    def on_seamless_toggle(self, checked: bool):
        self.scene.seamless = checked
        self.scene.refresh_all_radii()

    def on_heatmap_toggle(self, checked: bool):
        self.scene.show_heatmap = checked
        self.scene.refresh_all_radii()

    def refresh_ap_combo(self):
        self.ap_combo.clear()
        for ap in self.ap_catalog:
            self.ap_combo.addItem(
                f"{ap['vendor']} {ap['model']} ({ap['wifi_standard']}, {ap['price_rub']:,.0f} ₽)",
                ap,
            )
        if not self.ap_catalog:
            self.scene.current_ap_data = None
    def _set_plan_image(self, pix: QPixmap, path: str):
        self.scene.clear()
        self.scene.walls.clear()
        self.scene.ap_items.clear()
        self.scene.zone_points.clear()
        self.scene.temp_zone_lines.clear()
        self.scene.zone_poly_item = None
        self.scene.heatmap_item = None
        self.scene.plan_path = path
        self.scene.plan_pixmap_item = self.scene.addPixmap(pix)
        self.scene.plan_pixmap_item.setZValue(0)
        self.scene.setSceneRect(0, 0, pix.width(), pix.height())
        self.view.fitInView(self.scene.plan_pixmap_item, Qt.KeepAspectRatio)
        self.update_bom()

    def load_floor_plan(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Выберите план этажа", "", "Images (*.png *.jpg *.jpeg *.bmp *.webp)"
        )
        if not path:
            return

        data = np.fromfile(path, dtype=np.uint8)
        img_bgr = cv2.imdecode(data, cv2.IMREAD_COLOR)
        if img_bgr is None:
            QMessageBox.critical(self, "Ошибка загрузки", f"Не удалось прочитать файл:\n{path}")
            return

        img_rgb = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
        h, w, ch = img_rgb.shape
        qimg = QImage(img_rgb.data, w, h, ch * w, QImage.Format_RGB888).copy()
        self._set_plan_image(QPixmap.fromImage(qimg), path)

    def paste_floor_plan(self):
        clipboard = QApplication.clipboard()
        qimg = clipboard.image()
        if qimg.isNull():
            QMessageBox.warning(
                self,
                "Буфер обмена пуст",
                "В буфере обмена нет изображения.\nСделайте скриншот (Win+Shift+S) или скопируйте картинку.",
            )
            return

        temp_path = str(Path("clipboard_plan.png").resolve())
        qimg.save(temp_path, "PNG")
        self._set_plan_image(QPixmap.fromImage(qimg), temp_path)

    def run_auto_placement(self):
        if not self.scene.current_ap_data:
            return
        if self.scene.ap_items:
            ans = QMessageBox.question(
                self,
                "Авторасстановка",
                "Заменить уже расставленные точки доступа на схеме?",
            )
            if ans != QMessageBox.Yes:
                return
            self.scene.clear_aps()

        poly = (
            self.scene.zone_poly_item.polygon() if self.scene.zone_poly_item else None
        )
        if poly is not None:
            rect = poly.boundingRect()
            pseudo_walls = [
                {
                    "x1": rect.left(),
                    "y1": rect.top(),
                    "x2": rect.right(),
                    "y2": rect.bottom(),
                }
            ]
        else:
            pseudo_walls = [
                {"x1": w["x1"], "y1": w["y1"], "x2": w["x2"], "y2": w["y2"]}
                for w in self.scene.walls
            ]

        pts = auto_place_access_points(
            walls=pseudo_walls,
            ap_spec=self.scene.current_ap_data,
            pixels_per_meter=self.scene.pixels_per_meter,
            profile_radius_m=self.scene.profile_radius_m,
            seamless_roaming=self.scene.seamless,
            fallback_area_m2=300.0,
        )
        placed = 0
        for x, y, _ in pts:
            if poly is not None and not poly.containsPoint(
                QPointF(x, y), Qt.OddEvenFill
            ):
                continue
            self.scene.place_ap(x, y, self.scene.current_ap_data)
            placed += 1

        if placed == 0 and poly is not None:
            center = poly.boundingRect().center()
            self.scene.place_ap(center.x(), center.y(), self.scene.current_ap_data)
            placed = 1

        if pts and pts[0][2] == "average" and poly is None:
            QMessageBox.information(
                self,
                "Средний расчёт",
                "Стены и граница зоны не заданы — выполнен средний расчёт для типового объекта (300 м²).\n"
                f"Рекомендуемое количество ТД: {placed} шт.",
            )

    def delete_selected_ap(self):
        ap_data = self.ap_combo.currentData()
        if not ap_data:
            QMessageBox.warning(self, "Удаление", "Нет выбранной модели для удаления.")
            return

        name = f"{ap_data['vendor']} {ap_data['model']}"
        ans = QMessageBox.question(
            self,
            "Подтверждение удаления",
            f"Удалить модель «{name}» из базы оборудования?\n"
            "(Точки доступа, уже размещённые на текущем плане, сохранятся.)",
            QMessageBox.Yes | QMessageBox.No,
        )
        if ans != QMessageBox.Yes:
            return

        conn = sqlite3.connect(DB_NAME)
        conn.execute("DELETE FROM access_points WHERE id = ?", (ap_data["id"],))
        conn.commit()
        conn.close()

        self.ap_catalog = self.load_hardware()
        self.refresh_ap_combo()

    def export_hardware_db(self):
        if not self.ap_catalog:
            QMessageBox.warning(self, "Экспорт базы", "База оборудования пуста.")
            return

        path, _ = QFileDialog.getSaveFileName(
            self,
            "Экспортировать справочник оборудования",
            "hardware_catalog.xlsx",
            "Excel (*.xlsx);;CSV (*.csv)",
        )
        if not path:
            return

        headers = [
            "vendor",
            "model",
            "wifi_standard",
            "mimo",
            "tx_power_dbm",
            "antenna_gain_dbi",
            "max_clients",
            "poe_standard",
            "power_consumption_w",
            "price_rub",
        ]
        out_path = Path(path)

        if out_path.suffix.lower() == ".xlsx":
            try:
                import openpyxl

                wb = openpyxl.Workbook()
                ws = wb.active
                ws.title = "Оборудование Wi-Fi"
                ws.append(headers)
                for ap in self.ap_catalog:
                    ws.append([ap.get(h) for h in headers])
                wb.save(out_path)
                QMessageBox.information(
                    self, "Экспорт завершён", f"Справочник сохранён в:\n{out_path}"
                )
                return
            except ImportError:
                out_path = out_path.with_suffix(".csv")

        with out_path.open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f, delimiter=";")
            writer.writerow(headers)
            for ap in self.ap_catalog:
                writer.writerow([ap.get(h) for h in headers])

        QMessageBox.information(
            self, "Экспорт завершён", f"Справочник сохранён в CSV:\n{out_path}"
        )
    def edit_selected_ap(self):
        ap_data = self.ap_combo.currentData()
        if not ap_data:
            QMessageBox.warning(
                self,
                "Редактирование",
                "Сначала выберите модель оборудования из списка.",
            )
            return
        self.open_ap_dialog(edit_data=ap_data)

    def open_ap_dialog(self, edit_data: dict | None = None):
        is_edit = edit_data is not None
        dlg = QDialog(self)
        dlg.setWindowTitle(
            "Редактировать модель" if is_edit else "Добавить оборудование в базу"
        )
        dlg.setMinimumWidth(340)
        form = QFormLayout(dlg)

        vendor = QLineEdit(edit_data["vendor"] if is_edit else "Keenetic")
        model = QLineEdit(edit_data["model"] if is_edit else "")
        model.setPlaceholderText("Например: Voyager Pro (KN-3510)")

        std = QComboBox()
        std.setEditable(True)
        std.addItems(["Wi-Fi 6", "Wi-Fi 7", "Wi-Fi 6E", "Wi-Fi 5", "Wi-Fi 4"])
        if is_edit and edit_data.get("wifi_standard"):
            std.setCurrentText(str(edit_data["wifi_standard"]))

        mimo = QComboBox()
        mimo.setEditable(True)
        mimo.addItems(["2x2", "4x4", "3x3", "8x8", "1x1"])
        if is_edit and edit_data.get("mimo"):
            mimo.setCurrentText(str(edit_data["mimo"]))

        tx_power = QSpinBox()
        tx_power.setRange(1, 36)
        tx_power.setValue(
            int(edit_data["tx_power_dbm"])
            if is_edit and edit_data.get("tx_power_dbm")
            else 20
        )
        tx_power.setSuffix(" дБм")

        antenna_gain = QDoubleSpinBox()
        antenna_gain.setRange(0.0, 30.0)
        antenna_gain.setSingleStep(0.5)
        antenna_gain.setValue(
            float(edit_data["antenna_gain_dbi"])
            if is_edit and edit_data.get("antenna_gain_dbi")
            else 4.0
        )
        antenna_gain.setSuffix(" дБи")

        clients = QSpinBox()
        clients.setRange(10, 2000)
        clients.setValue(
            int(edit_data["max_clients"])
            if is_edit and edit_data.get("max_clients")
            else 120
        )

        poe = QComboBox()
        poe.setEditable(True)
        poe.addItems(
            ["802.3at", "802.3af", "802.3af/at", "802.3bt", "Passive PoE 24V", "DC 12V"]
        )
        if is_edit and edit_data.get("poe_standard"):
            poe.setCurrentText(str(edit_data["poe_standard"]))

        watts = QDoubleSpinBox()
        watts.setRange(1.0, 150.0)
        watts.setSingleStep(0.5)
        watts.setValue(
            float(edit_data["power_consumption_w"])
            if is_edit and edit_data.get("power_consumption_w")
            else 13.0
        )
        watts.setSuffix(" Вт")

        price = QDoubleSpinBox()
        price.setRange(0.0, 10000000.0)
        price.setSingleStep(500.0)
        price.setValue(
            float(edit_data["price_rub"])
            if is_edit and edit_data.get("price_rub") is not None
            else 15000.0
        )
        price.setSuffix(" ₽")

        form.addRow("Производитель:", vendor)
        form.addRow("Модель:", model)
        form.addRow("Стандарт Wi-Fi:", std)
        form.addRow("MIMO:", mimo)
        form.addRow("Мощность TX:", tx_power)
        form.addRow("Усиление антенны:", antenna_gain)
        form.addRow("Макс. клиентов:", clients)
        form.addRow("Питание / PoE:", poe)
        form.addRow("Потребление:", watts)
        form.addRow("Цена:", price)

        btn_ok = QPushButton("Сохранить изменения" if is_edit else "Сохранить в базу")
        btn_ok.setStyleSheet(
            "background-color: #16a34a; color: white; font-weight: bold; padding: 6px;"
        )
        btn_ok.clicked.connect(dlg.accept)
        form.addRow(btn_ok)

        if dlg.exec() == QDialog.Accepted:
            v_text = vendor.text().strip()
            m_text = model.text().strip()
            if not v_text or not m_text:
                QMessageBox.warning(
                    self, "Ошибка ввода", "Укажите производителя и название модели."
                )
                return

            params = (
                v_text,
                m_text,
                std.currentText().strip(),
                mimo.currentText().strip(),
                tx_power.value(),
                antenna_gain.value(),
                clients.value(),
                poe.currentText().strip(),
                watts.value(),
                price.value(),
            )

            conn = sqlite3.connect(DB_NAME)
            try:
                if is_edit:
                    conn.execute(
                        """
                        UPDATE access_points SET
                            vendor = ?, model = ?, wifi_standard = ?, mimo = ?,
                            tx_power_dbm = ?, antenna_gain_dbi = ?, max_clients = ?,
                            poe_standard = ?, power_consumption_w = ?, price_rub = ?
                        WHERE id = ?
                        """,
                        (*params, edit_data["id"]),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO access_points
                        (vendor, model, wifi_standard, mimo, tx_power_dbm, antenna_gain_dbi, max_clients, poe_standard, power_consumption_w, price_rub)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(model) DO UPDATE SET
                            vendor = excluded.vendor,
                            wifi_standard = excluded.wifi_standard,
                            mimo = excluded.mimo,
                            tx_power_dbm = excluded.tx_power_dbm,
                            antenna_gain_dbi = excluded.antenna_gain_dbi,
                            max_clients = excluded.max_clients,
                            poe_standard = excluded.poe_standard,
                            power_consumption_w = excluded.power_consumption_w,
                            price_rub = excluded.price_rub
                        """,
                        params,
                    )
                conn.commit()
            except sqlite3.IntegrityError:
                QMessageBox.warning(
                    self, "Дубликат", f"Модель «{m_text}» уже существует в базе."
                )
                return
            finally:
                conn.close()

            self.ap_catalog = self.load_hardware()
            self.refresh_ap_combo()

            idx = self.ap_combo.findText(f"{v_text} {m_text}", Qt.MatchStartsWith)
            if idx >= 0:
                self.ap_combo.setCurrentIndex(idx)

            if is_edit:
                updated_ap = next(
                    (ap for ap in self.ap_catalog if ap["id"] == edit_data["id"]), None
                )
                if updated_ap:
                    for item in self.scene.ap_items:
                        if item.ap_data.get("id") == edit_data["id"]:
                            item.ap_data = updated_ap
                            item.setToolTip(
                                f"{updated_ap['vendor']} {updated_ap['model']} ({updated_ap['wifi_standard']})"
                            )
                    self.scene.refresh_all_radii()
                    self.update_bom()
    def import_price_dialog(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Импорт прайса", "", "Таблицы (*.csv *.xlsx)"
        )
        if not path:
            return
        self.import_bar.setVisible(True)
        self.import_bar.setValue(0)
        self.worker = PriceImportThread(DB_NAME, path)
        self.worker.progress.connect(lambda p, _: self.import_bar.setValue(p))
        self.worker.finished_ok.connect(self.on_import_done)
        self.worker.failed.connect(
            lambda err: (
                self.import_bar.setVisible(False),
                QMessageBox.critical(self, "Ошибка", err),
            )
        )
        self.worker.start()

    def on_import_done(self, imported: int, skipped: int):
        self.import_bar.setVisible(False)
        self.ap_catalog = self.load_hardware()
        self.refresh_ap_combo()
        QMessageBox.information(
            self,
            "Импорт завершён",
            f"Загружено/обновлено: {imported}\nПропущено: {skipped}",
        )

    def collect_bom_rows(self) -> tuple[list[dict], float]:
        summary: dict[str, dict] = {}
        total_watts = 0.0
        total_ap_count = len(self.scene.ap_items)

        for item in self.scene.ap_items:
            ap = item.ap_data
            name = f"{ap['vendor']} {ap['model']}"
            if name not in summary:
                summary[name] = {
                    "name": name,
                    "count": 0,
                    "price": float(ap["price_rub"] or 0),
                    "total": 0.0,
                }
            summary[name]["count"] += 1
            summary[name]["total"] = summary[name]["count"] * summary[name]["price"]
            total_watts += float(ap.get("power_consumption_w") or 12.0)

        rows = list(summary.values())
        if total_ap_count > 0:
            ports = (
                8
                if total_ap_count <= 8
                else (16 if total_ap_count <= 16 else (24 if total_ap_count <= 24 else 48))
            )
            sw_price = {8: 11500.0, 16: 21000.0, 24: 32000.0, 48: 58000.0}[ports]
            rows.append(
                {
                    "name": f"Коммутатор PoE {ports} портов (бюджет {total_watts * 1.15:.0f} Вт)",
                    "count": 1,
                    "price": sw_price,
                    "total": sw_price,
                }
            )

        raw_sum = sum(r["total"] for r in rows)
        return rows, raw_sum * 1.15

    def update_bom(self):
        rows, total_margin = self.collect_bom_rows()
        self.bom_table.setRowCount(len(rows))
        for i, r in enumerate(rows):
            self.bom_table.setItem(i, 0, QTableWidgetItem(r["name"]))
            self.bom_table.setItem(i, 1, QTableWidgetItem(str(r["count"])))
            self.bom_table.setItem(i, 2, QTableWidgetItem(f"{r['total']:,.0f}"))

        real_cap = sum(
            int((it.ap_data.get("max_clients") or 100) * 0.65)
            for it in self.scene.ap_items
        )
        poe_w = sum(
            float(it.ap_data.get("power_consumption_w") or 12.0)
            for it in self.scene.ap_items
        )
        target = self.clients_spin.value()
        cap_color = "#16a34a" if real_cap >= target else "#dc2626"
        self.status_lbl.setText(
            f"Емкость: <b style='color:{cap_color}'>{real_cap} / {target}</b> сессий | PoE: <b>{poe_w:.1f} Вт</b>"
        )
        self.total_lbl.setText(
            f"<b>Итого (с материалами ~15%): {total_margin:,.0f} ₽</b>"
        )

    def save_project(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить проект", "project.json", "JSON (*.json)"
        )
        if not path:
            return
        zone_pts = []
        if self.scene.zone_poly_item:
            poly = self.scene.zone_poly_item.polygon()
            zone_pts = [[poly.at(i).x(), poly.at(i).y()] for i in range(poly.count())]

        data = {
            "plan_path": self.scene.plan_path,
            "ppm": self.scene.pixels_per_meter,
            "env": self.env_combo.currentText(),
            "seamless": self.seamless_cb.isChecked(),
            "clients": self.clients_spin.value(),
            "zone": zone_pts,
            "walls": [
                {
                    "type": w["type"],
                    "x1": w["x1"],
                    "y1": w["y1"],
                    "x2": w["x2"],
                    "y2": w["y2"],
                }
                for w in self.scene.walls
            ],
            "aps": [
                {"x": it.pos().x(), "y": it.pos().y(), "ap_data": it.ap_data}
                for it in self.scene.ap_items
            ],
        }
        Path(path).write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def open_project(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Открыть проект", "", "JSON (*.json)"
        )
        if not path:
            return
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        self.scene.clear()
        self.scene.walls.clear()
        self.scene.ap_items.clear()
        self.scene.zone_points.clear()
        self.scene.temp_zone_lines.clear()
        self.scene.zone_poly_item = None
        self.scene.heatmap_item = None

        if data.get("plan_path") and Path(data["plan_path"]).exists():
            self.scene.plan_path = data["plan_path"]
            self.scene.plan_pixmap_item = self.scene.addPixmap(QPixmap(data["plan_path"]))
            self.scene.plan_pixmap_item.setZValue(0)
        self.scene.pixels_per_meter = data.get("ppm", 20.0)
        self.scale_lbl.setText(f"Масштаб: 1 м = {self.scene.pixels_per_meter:.1f} пикс.")
        default_env = list(ENV_PROFILES.keys())[0]
        self.env_combo.setCurrentText(data.get("env", default_env))
        self.seamless_cb.setChecked(data.get("seamless", True))
        self.clients_spin.setValue(data.get("clients", 60))

        if data.get("zone"):
            self.scene.zone_points = [QPointF(pt[0], pt[1]) for pt in data["zone"]]
            self.scene.finalize_zone_polygon()

        for w in data.get("walls", []):
            self.scene.add_wall_segment(w["x1"], w["y1"], w["x2"], w["y2"], w["type"])

        for ap in data.get("aps", []):
            self.scene.place_ap(ap["x"], ap["y"], ap["ap_data"])
        self.update_bom()

    def export_bom_dialog(self):
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Выгрузить смету",
            "smeta_wifi.xlsx",
            "Excel (*.xlsx);;CSV (*.csv)",
        )
        if path:
            rows, total_margin = self.collect_bom_rows()
            saved = export_bom(path, rows, total_margin)
            QMessageBox.information(self, "Смета сохранена", f"Файл создан:\n{saved}")

    def export_pdf(self):
        dlg = GostStampDialog(self, default_city="Нижний Новгород")
        if dlg.exec() != QDialog.Accepted:
            return
        meta = dlg.get_meta()

        path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить проект по ГОСТ (PDF)", f"{meta['cipher']}.pdf", "PDF (*.pdf)"
        )
        if not path:
            return

        rect = self.scene.itemsBoundingRect().adjusted(-20, -20, 20, 20)
        if rect.isEmpty():
            rect = self.scene.sceneRect()
        img = QImage(rect.size().toSize(), QImage.Format_ARGB32)
        img.fill(Qt.white)
        painter = QPainter(img)
        self.scene.render(painter, target=img.rect(), source=rect)
        painter.end()
        temp_img = "temp_plan_gost.png"
        img.save(temp_img)

        rows, total_margin = self.collect_bom_rows()
        real_cap = sum(
            int((it.ap_data.get("max_clients") or 100) * 0.65)
            for it in self.scene.ap_items
        )
        poe_w = sum(
            float(it.ap_data.get("power_consumption_w") or 12.0)
            for it in self.scene.ap_items
        )
        project_info = {
            "env_name": self.env_combo.currentText(),
            "target_clients": self.clients_spin.value(),
            "real_capacity": real_cap,
            "seamless": self.seamless_cb.isChecked(),
            "ppm": self.scene.pixels_per_meter,
            "ap_count": len(self.scene.ap_items),
            "total_poe_w": poe_w,
        }

        export_gost_project_pdf(
            pdf_path=path,
            plan_image_path=temp_img,
            meta=meta,
            project_info=project_info,
            bom_rows=rows,
            total_with_margin=total_margin,
        )
        Path(temp_img).unlink(missing_ok=True)
        QMessageBox.information(self, "Готово", f"Проект по ГОСТ сохранён:\n{path}")


if __name__ == "__main__":
    app = QApplication(sys.argv)
    _ru_clip_fix = install_ru_clipboard_fix(app)
    win = WiFiPlannerApp()
    win.show()
    sys.exit(app.exec())
