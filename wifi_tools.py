import csv
import math
import sqlite3
from pathlib import Path
from typing import Any, Callable


def auto_place_access_points(
    walls: list[dict[str, float]],
    ap_spec: dict[str, Any],
    pixels_per_meter: float = 20.0,
    profile_radius_m: float = 14.0,
    seamless_roaming: bool = True,
    fallback_area_m2: float = 300.0,
) -> list[tuple[float, float, str]]:
    """
    Возвращает список точек (x, y, режим):
    - по границам нарисованных стен, если стены заданы;
    - средний расчёт для типового помещения, если план пуст.
    """
    ppm = max(pixels_per_meter, 1.0)
    radius_m = max(profile_radius_m * (0.82 if seamless_roaming else 1.0), 4.0)
    step_px = max(radius_m * 1.35 * ppm, 60.0)

    if not walls:
        side_m = math.sqrt(max(fallback_area_m2, 50.0))
        width_px = side_m * ppm
        height_px = (fallback_area_m2 / side_m) * ppm
        cols = max(1, math.ceil(width_px / step_px))
        rows = max(1, math.ceil(height_px / step_px))

        points: list[tuple[float, float, str]] = []
        for r in range(rows):
            for c in range(cols):
                x = (c + 0.5) * (width_px / cols)
                y = (r + 0.5) * (height_px / rows)
                points.append((x, y, "average"))
        return points

    xs = [w["x1"] for w in walls] + [w["x2"] for w in walls]
    ys = [w["y1"] for w in walls] + [w["y2"] for w in walls]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)

    margin = min(step_px * 0.35, 40.0)
    start_x = min_x + margin
    end_x = max_x - margin if max_x - min_x > margin * 2 else max_x
    start_y = min_y + margin
    end_y = max_y - margin if max_y - min_y > margin * 2 else max_y

    # Небольшая поправка шага под плотность клиентских сессий выбранной ТД
    max_clients = int(ap_spec.get("max_clients", 100) or 100)
    if max_clients < 80:
        step_px *= 0.85

    x_coords = [start_x] if end_x <= start_x else _axis_positions(start_x, end_x, step_px)
    y_coords = [start_y] if end_y <= start_y else _axis_positions(start_y, end_y, step_px)

    return [(x, y, "contour") for y in y_coords for x in x_coords]


def _axis_positions(start: float, end: float, step: float) -> list[float]:
    span = end - start
    count = max(1, math.ceil(span / step))
    if count == 1:
        return [(start + end) / 2.0]
    actual_step = span / count
    return [start + i * actual_step for i in range(count + 1)]


def import_pricelist(
    db_path: str,
    file_path: str,
    progress_cb: Callable[[int, str], None] | None = None,
) -> tuple[int, int]:
    """
    Импортирует прайс из .csv или .xlsx в SQLite-таблицу access_points.
    Возвращает (добавлено_или_обновлено, пропущено).
    """
    path = Path(file_path)
    rows = _read_price_rows(path)

    conn = sqlite3.connect(db_path)
    imported = 0
    skipped = 0

    try:
        total = max(len(rows), 1)
        for idx, raw in enumerate(rows, start=1):
            vendor = str(raw.get("vendor") or raw.get("производитель") or "").strip()
            model = str(raw.get("model") or raw.get("модель") or "").strip()
            if not vendor or not model:
                skipped += 1
                continue

            wifi_std = str(raw.get("wifi_standard") or raw.get("стандарт") or "Wi-Fi 6").strip()
            mimo = str(raw.get("mimo") or "2x2").strip()
            tx_power = int(_to_float(raw.get("tx_power_dbm") or raw.get("tx"), 20))
            gain = _to_float(raw.get("antenna_gain_dbi") or raw.get("gain"), 4.0)
            max_clients = int(_to_float(raw.get("max_clients") or raw.get("клиенты"), 100))
            poe = str(raw.get("poe_standard") or raw.get("poe") or "802.3at").strip()
            watts = _to_float(raw.get("power_consumption_w") or raw.get("вт"), 12.5)
            price = _to_float(raw.get("price_rub") or raw.get("цена") or raw.get("price"), 0.0)

            conn.execute(
                """
                INSERT INTO access_points (
                    vendor, model, wifi_standard, mimo, tx_power_dbm,
                    antenna_gain_dbi, max_clients, poe_standard, power_consumption_w, price_rub
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                (vendor, model, wifi_std, mimo, tx_power, gain, max_clients, poe, watts, price),
            )
            imported += 1
            if progress_cb:
                progress_cb(int(idx * 100 / total), f"Импорт: {vendor} {model}")

        conn.commit()
    finally:
        conn.close()

    return imported, skipped


def export_bom(file_path: str, rows: list[dict[str, Any]], total_with_margin: float) -> str:
    """Выгружает спецификацию в .xlsx (если есть openpyxl) или .csv."""
    path = Path(file_path)
    if path.suffix.lower() == ".xlsx":
        try:
            import openpyxl

            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "Спецификация Wi-Fi"
            ws.append(["Позиция", "Кол-во", "Цена за шт., ₽", "Сумма, ₽"])
            for r in rows:
                ws.append([r["name"], r["count"], r["price"], r["total"]])
            ws.append([])
            ws.append(["Итого (с кабелем и монтажом ~15%)", "", "", round(total_with_margin, 2)])
            wb.save(path)
            return str(path)
        except ImportError:
            path = path.with_suffix(".csv")

    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow(["Позиция", "Кол-во", "Цена за шт., ₽", "Сумма, ₽"])
        for r in rows:
            writer.writerow([r["name"], r["count"], r["price"], r["total"]])
        writer.writerow([])
        writer.writerow(["Итого (с кабелем и монтажом ~15%)", "", "", f"{total_with_margin:.2f}"])
    return str(path)


def _read_price_rows(path: Path) -> list[dict[str, Any]]:
    suffix = path.suffix.lower()
    if suffix == ".xlsx":
        import openpyxl

        wb = openpyxl.load_workbook(path, data_only=True)
        ws = wb.active
        headers = [str(c or "").strip().lower() for c in next(ws.iter_rows(min_row=1, max_row=1, values_only=True))]
        result = []
        for row in ws.iter_rows(min_row=2, values_only=True):
            if not any(row):
                continue
            result.append({headers[i]: row[i] for i in range(min(len(headers), len(row)))})
        return result

    with path.open("r", encoding="utf-8-sig", newline="") as f:
        sample = f.read(2048)
        f.seek(0)
        delimiter = ";" if sample.count(";") > sample.count(",") else ","
        reader = csv.DictReader(f, delimiter=delimiter)
        return [{(k or "").strip().lower(): v for k, v in row.items()} for row in reader]


def _to_float(value: Any, default: float) -> float:
    if value is None or value == "":
        return default
    try:
        return float(str(value).replace(" ", "").replace(",", "."))
    except ValueError:
        return default
