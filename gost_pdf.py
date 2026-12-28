import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QTextEdit,
)
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas


class RussianClipboardFilter(QObject):
    """Исправляет работу Ctrl+C, Ctrl+V, Ctrl+X, Ctrl+A, Ctrl+Z при активной русской раскладке."""

    RU_KEY_MAP = {
        "С": "C",
        "с": "c",
        "М": "V",
        "м": "v",
        "Ч": "X",
        "ч": "x",
        "Ф": "A",
        "ф": "a",
        "Я": "Z",
        "я": "z",
    }

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.KeyPress and (event.modifiers() & Qt.ControlModifier):
            lat = self.RU_KEY_MAP.get(event.text())
            if lat and isinstance(obj, (QLineEdit, QTextEdit)):
                if lat in ("V", "v"):
                    obj.paste()
                    return True
                elif lat in ("C", "c"):
                    obj.copy()
                    return True
                elif lat in ("X", "x"):
                    obj.cut()
                    return True
                elif lat in ("A", "a"):
                    obj.selectAll()
                    return True
                elif lat in ("Z", "z"):
                    obj.undo()
                    return True
        return super().eventFilter(obj, event)


def install_ru_clipboard_fix(app: QApplication):
    """Подключает глобальный перехватчик буфера обмена для всего приложения."""
    flt = RussianClipboardFilter(app)
    app.installEventFilter(flt)
    return flt


class GostStampDialog(QDialog):
    """Диалог ввода реквизитов основной надписи (штампа СПДС) с поддержкой вставки при любой раскладке."""

    def __init__(self, parent=None, default_city: str = "Нижний Новгород"):
        super().__init__(parent)
        self.setWindowTitle("Реквизиты проекта по ГОСТ Р 21.101-2020")
        self.setMinimumWidth(460)

        form = QFormLayout(self)

        self.org_edit = QLineEdit("ООО «Проектно-монтажная компания»")
        self.cipher_edit = QLineEdit(f"ПМ-{datetime.date.today().year}-СС.ВЛС")
        self.object_edit = QLineEdit("Офисно-административное здание")
        self.address_edit = QLineEdit(f"г. {default_city}")
        self.stage_edit = QLineEdit("Р")
        self.dev_edit = QLineEdit("Иванов И.И.")
        self.chk_edit = QLineEdit("Петров П.П.")
        self.gip_edit = QLineEdit("Сидоров С.С.")

        for field in (
            self.org_edit,
            self.cipher_edit,
            self.object_edit,
            self.address_edit,
            self.stage_edit,
            self.dev_edit,
            self.chk_edit,
            self.gip_edit,
        ):
            field.setClearButtonEnabled(True)

        form.addRow("Организация:", self.org_edit)
        form.addRow("Шифр проекта:", self.cipher_edit)
        form.addRow("Наименование объекта:", self.object_edit)
        form.addRow("Адрес / город:", self.address_edit)
        form.addRow("Стадия (П / Р):", self.stage_edit)
        form.addRow("Разработал:", self.dev_edit)
        form.addRow("Проверил:", self.chk_edit)
        form.addRow("ГИП / Н.контр.:", self.gip_edit)

        btns = QHBoxLayout()
        btn_paste_obj = QPushButton("Вставить объект из буфера")
        btn_paste_obj.clicked.connect(
            lambda: self.object_edit.setText(QApplication.clipboard().text().strip())
        )
        btn_ok = QPushButton("Сформировать PDF по ГОСТ")
        btn_ok.setStyleSheet(
            "background-color: #16a34a; color: white; font-weight: bold; padding: 6px 12px;"
        )
        btn_ok.clicked.connect(self.accept)

        btns.addWidget(btn_paste_obj)
        btns.addWidget(btn_ok)
        form.addRow(btns)

    def get_meta(self) -> dict[str, str]:
        return {
            "org": self.org_edit.text().strip() or "Проектная организация",
            "cipher": self.cipher_edit.text().strip() or "001-СС",
            "object": self.object_edit.text().strip() or "Объект строительства",
            "address": self.address_edit.text().strip() or "г. Нижний Новгород",
            "stage": self.stage_edit.text().strip() or "Р",
            "dev": self.dev_edit.text().strip(),
            "chk": self.chk_edit.text().strip(),
            "gip": self.gip_edit.text().strip(),
            "year": str(datetime.date.today().year),
        }
def _register_cyrillic_font() -> str:
    candidates = [
        ("GostArial", "C:/Windows/Fonts/arial.ttf"),
        ("GostTimes", "C:/Windows/Fonts/times.ttf"),
        ("GostDejaVu", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    ]
    for name, path in candidates:
        if Path(path).exists():
            try:
                pdfmetrics.getFont(name)
            except KeyError:
                pdfmetrics.registerFont(TTFont(name, path))
            return name
    return "Helvetica"


def _draw_gost_frame_and_stamp(
    c: canvas.Canvas,
    font_name: str,
    meta: dict[str, str],
    sheet_title: str,
    sheet_num: int,
    total_sheets: int,
):
    """Рисует рамку листа А4 (20 мм слева, 5 мм по краям) и основную надпись по ГОСТ Р 21.101-2020 (Форма 3)."""
    w, h = A4
    left = 20 * mm
    right = w - 5 * mm
    bottom = 5 * mm
    top = h - 5 * mm

    c.setStrokeColor(colors.black)
    c.setLineWidth(1.2)
    c.rect(left, bottom, right - left, top - bottom)

    # Основная надпись (Форма 3: ширина 185 мм, высота 55 мм)
    stamp_w = 185 * mm
    stamp_h = 55 * mm
    sx = right - stamp_w
    sy = bottom

    c.rect(sx, sy, stamp_w, stamp_h)
    c.setLineWidth(0.6)

    # Вертикальные деления левой части (65 мм)
    col_x = [
        sx,
        sx + 10 * mm,
        sx + 20 * mm,
        sx + 30 * mm,
        sx + 40 * mm,
        sx + 55 * mm,
        sx + 65 * mm,
    ]
    for x in col_x[1:]:
        c.line(x, sy, x, sy + stamp_h)

    # Горизонтальные строки левой части (шаг 5 мм)
    for i in range(1, 11):
        y = sy + i * 5 * mm
        c.line(sx, y, sx + 65 * mm, y)

    c.setFont(font_name, 7)
    headers_left = ["Изм.", "Кол.уч", "Лист", "№ док.", "Подп.", "Дата"]
    for idx, h_txt in enumerate(headers_left):
        c.drawCentredString((col_x[idx] + col_x[idx + 1]) / 2, sy + 26.2 * mm, h_txt)

    roles = ["Разраб.", "Пров.", "Т.контр.", "", "Н.контр.", "ГИП"]
    names = [meta["dev"], meta["chk"], "", "", meta["gip"], meta["gip"]]
    for r_idx, (role, person) in enumerate(zip(roles, names)):
        row_y = sy + (21.2 - r_idx * 5) * mm
        if role:
            c.drawString(sx + 1.5 * mm, row_y, role)
        if person:
            c.drawString(sx + 21 * mm, row_y, person[:16])

    # Правая часть штампа (ширина 120 мм)
    rx = sx + 65 * mm
    c.line(rx, sy + 45 * mm, right, sy + 45 * mm)
    c.line(rx, sy + 35 * mm, right, sy + 35 * mm)
    c.line(rx, sy + 15 * mm, right, sy + 15 * mm)

    # Блок Стадия / Лист / Листов (ширина 50 мм справа)
    bx = right - 50 * mm
    c.line(bx, sy, bx, sy + 35 * mm)
    c.line(bx, sy + 30 * mm, right, sy + 30 * mm)
    c.line(bx, sy + 20 * mm, right, sy + 20 * mm)

    c.line(bx + 15 * mm, sy + 20 * mm, bx + 15 * mm, sy + 35 * mm)
    c.line(bx + 32 * mm, sy + 20 * mm, bx + 32 * mm, sy + 35 * mm)

    c.setFont(font_name, 7)
    c.drawCentredString(bx + 7.5 * mm, sy + 31.2 * mm, "Стадия")
    c.drawCentredString(bx + 23.5 * mm, sy + 31.2 * mm, "Лист")
    c.drawCentredString(bx + 41 * mm, sy + 31.2 * mm, "Листов")

    c.setFont(font_name, 9)
    c.drawCentredString(bx + 7.5 * mm, sy + 23.5 * mm, meta["stage"])
    c.drawCentredString(bx + 23.5 * mm, sy + 23.5 * mm, str(sheet_num))
    c.drawCentredString(bx + 41 * mm, sy + 23.5 * mm, str(total_sheets))

    # Заполнение текстовых полей штампа
    c.setFont(font_name, 9)
    c.drawCentredString((rx + right) / 2, sy + 48.5 * mm, meta["cipher"])
    c.setFont(font_name, 8)
    c.drawString(rx + 2 * mm, sy + 38.5 * mm, meta["object"][:58])
    c.drawString(rx + 2 * mm, sy + 24 * mm, sheet_title[:36])
    c.setFont(font_name, 8)
    c.drawCentredString((bx + right) / 2, sy + 6 * mm, meta["org"][:28])


def export_gost_project_pdf(
    pdf_path: str,
    plan_image_path: str,
    meta: dict[str, str],
    project_info: dict[str, Any],
    bom_rows: list[dict[str, Any]],
    total_with_margin: float,
):
    """Формирует 4-страничный проект по ГОСТ Р 21.101-2020 и ГОСТ 21.110-2013."""
    font_name = _register_cyrillic_font()
    c = canvas.Canvas(pdf_path, pagesize=A4)
    w, h = A4
    total_sheets = 4

    # === ЛИСТ 1: ТИТУЛЬНЫЙ ЛИСТ ===
    _draw_gost_frame_and_stamp(
        c, font_name, meta, "Титульный лист", sheet_num=1, total_sheets=total_sheets
    )
    cx = (20 * mm + (w - 5 * mm)) / 2
    c.setFont(font_name, 12)
    c.drawCentredString(cx, h - 35 * mm, meta["org"].upper())
    c.setFont(font_name, 10)
    c.drawCentredString(cx, h - 55 * mm, "РАБОЧАЯ ДОКУМЕНТАЦИЯ")
    c.setFont(font_name, 15)
    c.drawCentredString(cx, h - 75 * mm, "СИСТЕМА БЕСПРОВОДНОГО ДОСТУПА WI-FI")
    c.setFont(font_name, 11)
    c.drawCentredString(cx, h - 85 * mm, "(Марка СС — Сети связи)")

    c.setFont(font_name, 11)
    c.drawCentredString(cx, h - 110 * mm, f"Объект: {meta['object']}")
    c.setFont(font_name, 10)
    c.drawCentredString(cx, h - 118 * mm, f"Адрес: {meta['address']}")
    c.drawCentredString(cx, h - 132 * mm, f"Шифр: {meta['cipher']}")

    c.setFont(font_name, 10)
    c.drawString(
        35 * mm, 95 * mm, f"Главный инженер проекта: ________________ / {meta['gip']} /"
    )
    c.drawString(
        35 * mm, 82 * mm, f"Разработал: ____________________________ / {meta['dev']} /"
    )
    c.drawCentredString(cx, 66 * mm, f"{meta['address']}, {meta['year']} г.")
    c.showPage()
    # === ЛИСТ 2: ПОЯСНИТЕЛЬНАЯ ЗАПИСКА И РАСЧЁТЫ ===
    _draw_gost_frame_and_stamp(
        c,
        font_name,
        meta,
        "Пояснительная записка. Расчёты",
        sheet_num=2,
        total_sheets=total_sheets,
    )
    y = h - 18 * mm
    x0 = 25 * mm

    c.setFont(font_name, 12)
    c.drawString(x0, y, "1. Общие положения и исходные данные")
    y -= 8 * mm
    c.setFont(font_name, 9.5)

    roam_str = "Предусмотрен" if project_info.get("seamless") else "Не предусмотрен"
    lines_pz = [
        f"• Профиль радиообстановки объекта: {project_info.get('env_name', 'Офис')}.",
        f"• Требуемое количество одновременных клиентских сессий: {project_info.get('target_clients', 0)} шт.",
        f"• Расчётная эффективная ёмкость сети (коэффициент 0,65): {project_info.get('real_capacity', 0)} сессий.",
        f"• Бесшовный роуминг (стандарты IEEE 802.11k/v/r): {roam_str}.",
        f"• Масштаб графической схемы: 1 м = {project_info.get('ppm', 20.0):.1f} пикс.",
        f"• Количество проектируемых точек доступа: {project_info.get('ap_count', 0)} шт.",
    ]
    for line in lines_pz:
        c.drawString(x0, y, line)
        y -= 6 * mm

    y -= 6 * mm
    c.setFont(font_name, 12)
    c.drawString(x0, y, "2. Расчёт бюджета электропитания PoE (IEEE 802.3af/at)")
    y -= 8 * mm
    c.setFont(font_name, 9.5)

    nom_w = float(project_info.get("total_poe_w", 0.0))
    res_w = nom_w * 1.15
    poe_lines = [
        f"• Суммарная номинальная мощность подключаемых точек доступа: {nom_w:.1f} Вт.",
        f"• Расчётный бюджет мощности PoE с учётом 15% технологического запаса: {res_w:.1f} Вт.",
        "• Электропитание точек доступа осуществляется по кабелю UTP Cat.6 от PoE-коммутатора.",
        "• Расчёт затухания радиосигнала выполнен с учётом потерь в свободном пространстве (FSPL)",
        "  и ослабления при прохождении через строительные конструкции (бетон 18 дБ, кирпич 8 дБ,",
        "  стеклопакеты с напылением 12 дБ, перегородки ГКЛ 3 дБ).",
    ]
    for line in poe_lines:
        c.drawString(x0, y, line)
        y -= 6 * mm

    y -= 6 * mm
    c.setFont(font_name, 12)
    c.drawString(x0, y, "3. Сводные показатели сметной стоимости")
    y -= 8 * mm
    c.setFont(font_name, 9.5)
    c.drawString(
        x0,
        y,
        f"• Ориентировочная стоимость оборудования и монтажных материалов (~15%): {total_with_margin:,.2f} руб.",
    )
    c.showPage()

    # === ЛИСТ 3: ПЛАН РАСПОЛОЖЕНИЯ ОБОРУДОВАНИЯ И ТЕПЛОВАЯ КАРТА ===
    _draw_gost_frame_and_stamp(
        c,
        font_name,
        meta,
        "План расположения оборудования Wi-Fi",
        sheet_num=3,
        total_sheets=total_sheets,
    )
    if Path(plan_image_path).exists():
        c.drawImage(
            plan_image_path,
            24 * mm,
            105 * mm,
            width=176 * mm,
            height=175 * mm,
            preserveAspectRatio=True,
            anchor="c",
        )

    ly = 98 * mm
    c.setFont(font_name, 10)
    c.drawString(25 * mm, ly, "Условные обозначения:")
    ly -= 5 * mm
    c.setFont(font_name, 8)

    legend_items = [
        (colors.Color(0.06, 0.72, 0.5), "Точка доступа Wi-Fi (потолочный / настенный монтаж)"),
        (colors.Color(0.86, 0.15, 0.15), "Капитальная стена: Бетон (затухание 18 дБ)"),
        (colors.Color(0.91, 0.34, 0.05), "Стена: Кирпич (затухание 8 дБ)"),
        (colors.Color(0.05, 0.65, 0.91), "Остекление: Стеклопакет с напылением (затухание 12 дБ)"),
        (colors.Color(0.23, 0.51, 0.96), "Перегородка: Гипсокартон (затухание 3 дБ)"),
        (colors.Color(0.13, 0.77, 0.37), "Зона уверенного приёма RSSI >= -62 дБм (высокая скорость)"),
        (colors.Color(0.98, 0.80, 0.08), "Пограничная зона приёма RSSI -70...-78 дБм"),
    ]
    for clr, desc in legend_items:
        c.setFillColor(clr)
        c.rect(25 * mm, ly - 1 * mm, 6 * mm, 3 * mm, fill=1, stroke=1)
        c.setFillColor(colors.black)
        c.drawString(33 * mm, ly - 0.5 * mm, desc)
        ly -= 4.8 * mm
    c.showPage()

    # === ЛИСТ 4: СПЕЦИФИКАЦИЯ ОБОРУДОВАНИЯ (ГОСТ 21.110-2013, ФОРМА 1) ===
    _draw_gost_frame_and_stamp(
        c,
        font_name,
        meta,
        "Спецификация оборудования и материалов",
        sheet_num=4,
        total_sheets=total_sheets,
    )
    sy_top = h - 14 * mm
    sx_left = 20 * mm

    widths = [12 * mm, 63 * mm, 28 * mm, 16 * mm, 22 * mm, 10 * mm, 12 * mm, 10 * mm, 12 * mm]
    headers_spec = [
        "Поз.",
        "Наименование и техническая характеристика",
        "Тип, марка",
        "Код",
        "Поставщик",
        "Ед.",
        "Кол.",
        "Масса",
        "Прим.",
    ]

    c.setLineWidth(0.7)
    row_h = 10 * mm
    cur_x = sx_left
    c.setFont(font_name, 7.5)
    for col_w, h_text in zip(widths, headers_spec):
        c.rect(cur_x, sy_top - row_h, col_w, row_h)
        c.drawCentredString(cur_x + col_w / 2, sy_top - 6.5 * mm, h_text)
        cur_x += col_w

    spec_entries = list()
    for idx, r in enumerate(bom_rows, start=1):
        spec_entries.append(
            (str(idx), r["name"], "По каталогу", "", "", "шт.", str(r["count"]), "0.6", f"{r['total']:,.0f} р.")
        )

    ap_cnt = int(project_info.get("ap_count", 0))
    if ap_cnt > 0:
        spec_entries.append(
            (
                str(len(spec_entries) + 1),
                "Кабель витая пара UTP 4x2x0.52 Cat.6 LSZH",
                "UTP Cat.6",
                "",
                "",
                "м",
                str(ap_cnt * 35),
                "0.04",
                "Вкл. в 15%",
            )
        )
        spec_entries.append(
            (
                str(len(spec_entries) + 1),
                "Комплект монтажный (патч-корд, коннекторы RJ-45, крепёж)",
                "КМ-WiFi",
                "",
                "",
                "компл.",
                str(ap_cnt),
                "0.3",
                "Вкл. в 15%",
            )
        )

    cur_y = sy_top - row_h
    c.setFont(font_name, 7.5)
    for row_vals in spec_entries:
        rh = 8 * mm
        cx_i = sx_left
        for col_idx, (col_w, val) in enumerate(zip(widths, row_vals)):
            c.rect(cx_i, cur_y - rh, col_w, rh)
            if col_idx == 1:
                c.drawString(cx_i + 1.5 * mm, cur_y - 5.2 * mm, val[:42])
            else:
                c.drawCentredString(cx_i + col_w / 2, cur_y - 5.2 * mm, val[:16])
            cx_i += col_w
        cur_y -= rh

    c.save()
