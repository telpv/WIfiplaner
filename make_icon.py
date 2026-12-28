import sys
from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

app = QApplication(sys.argv)

src_path = None
for name in ("logo.png", "logo.jpg", "logo.jpeg", "logo.webp"):
    if Path(name).exists():
        src_path = name
        break

if not src_path:
    raise FileNotFoundError("Не найден файл logo.png или logo.jpg в корне репозитория!")

src_img = QImage(src_path)
if src_img.isNull():
    raise RuntimeError(f"Не удалось прочитать изображение: {src_path}")

# Вписываем в квадрат 256x256 с сохранением пропорций
canvas = QImage(256, 256, QImage.Format_ARGB32)
canvas.fill(Qt.transparent)

scaled = src_img.scaled(256, 256, Qt.KeepAspectRatio, Qt.SmoothTransformation)
p = QPainter(canvas)
p.setRenderHint(QPainter.SmoothPixmapTransform)
x = (256 - scaled.width()) // 2
y = (256 - scaled.height()) // 2
p.drawImage(x, y, scaled)
p.end()

canvas.save("wifi_icon.ico", "ICO")
print(f"Иконка wifi_icon.ico успешно создана из {src_path}")
