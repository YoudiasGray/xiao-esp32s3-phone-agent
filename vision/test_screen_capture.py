"""Unit and live-window tests for vision.screen_capture."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import time
import unittest

from PIL import Image, ImageDraw

try:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QPainter
    from PySide6.QtWidgets import QApplication, QWidget

    HAS_PYSIDE6 = True
except ImportError:
    Qt = None  # type: ignore[assignment]
    QColor = None  # type: ignore[assignment]
    QPainter = None  # type: ignore[assignment]
    QApplication = None  # type: ignore[assignment]
    QWidget = object  # type: ignore[assignment,misc]
    HAS_PYSIDE6 = False

from vision.screen_capture import (
    capture_window,
    crop_black_borders,
    find_adb,
    list_android_devices,
)


class _SelfTestWindow(QWidget):
    """Fixed-size black window with a centered bright rectangle for capture testing."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("XIAO-Vision-SelfTest")
        self.setFixedSize(480, 360)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.fillRect(0, 0, self.width(), self.height(), Qt.GlobalColor.black)
        painter.fillRect(120, 30, 240, 300, QColor(40, 220, 120))
        painter.end()


class ScreenCaptureTests(unittest.TestCase):
    def test_crop_black_borders_letterbox(self) -> None:
        img = Image.new("RGB", (1280, 720), (0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.rectangle([475, 10, 804, 709], fill=(220, 80, 40))

        cropped, crop_box = crop_black_borders(img)
        self.assertEqual(cropped.size, (330, 700))
        self.assertEqual(crop_box, [475, 10, 330, 700])

    def test_crop_black_borders_all_black_safe(self) -> None:
        img = Image.new("RGB", (640, 480), (0, 0, 0))
        cropped, crop_box = crop_black_borders(img)
        self.assertEqual(cropped.size, (640, 480))
        self.assertEqual(crop_box, [0, 0, 640, 480])

    def test_adb_discovery_and_list(self) -> None:
        adb_path = find_adb()
        self.assertTrue(adb_path is None or isinstance(adb_path, str))
        devices = list_android_devices()
        self.assertIsInstance(devices, list)

    @unittest.skipUnless(sys.platform == "win32" and HAS_PYSIDE6, "Requires Windows desktop and PySide6")
    def test_live_win32_window_capture_and_autocrop(self) -> None:
        app = QApplication.instance() or QApplication([])
        widget = _SelfTestWindow()
        with tempfile.TemporaryDirectory() as tmpdir:
            temp_png = Path(tmpdir) / "selftest.png"
            try:
                widget.show()
                widget.raise_()
                widget.repaint()
                for _ in range(10):
                    app.processEvents()
                    time.sleep(0.05)

                result = capture_window(
                    title_pattern="XIAO-Vision-SelfTest",
                    auto_crop=True,
                    out_path=str(temp_png),
                )
            finally:
                widget.close()
                app.processEvents()

            self.assertTrue(result.ok, msg=f"capture_window failed: {result.error}")
            self.assertTrue(temp_png.exists())
            self.assertLessEqual(abs(result.width - 240), 6)
            self.assertLessEqual(abs(result.height - 300), 6)


if __name__ == "__main__":
    unittest.main()
