#!/usr/bin/env python3
"""PySide6 Desktop GUI Controller (BLE + HTTP + USB Serial) for XIAO ESP32S3 Plus."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
import webbrowser
from typing import Any

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPen, QWheelEvent
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from xiao_ble_cli import XiaoBleClient, XiaoHttpClient, scan_xiao_devices
from xiao_client import XiaoClient, find_xiao_port


class BleWorker(QObject):
    """Dedicated background thread running an asyncio loop for bleak BLE GATT."""

    scan_finished = Signal(list)
    conn_changed = Signal(bool, str, str)
    response_received = Signal(dict)
    log_message = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self._loop = asyncio.new_event_loop()
        self._client: XiaoBleClient | None = None
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def stop(self) -> None:
        if self._client is not None:
            fut = asyncio.run_coroutine_threadsafe(self._disconnect_async(), self._loop)
            try:
                fut.result(timeout=2.0)
            except Exception:
                pass
        self._loop.call_soon_threadsafe(self._loop.stop)

    def start_scan(self) -> None:
        asyncio.run_coroutine_threadsafe(self._scan_async(), self._loop)

    def connect_device(self, address: str) -> None:
        asyncio.run_coroutine_threadsafe(self._connect_async(address), self._loop)

    def disconnect_device(self) -> None:
        asyncio.run_coroutine_threadsafe(self._disconnect_async(), self._loop)

    def send_command(self, cmd: str, params: dict[str, Any]) -> None:
        asyncio.run_coroutine_threadsafe(self._request_async(cmd, params), self._loop)

    async def _scan_async(self) -> None:
        try:
            self.log_message.emit("开始 BLE 扫描 XIAO-HID 设备...")
            devs = await scan_xiao_devices(timeout=5.0)
            self.scan_finished.emit(devs)
            self.log_message.emit(f"BLE 扫描完成，发现 {len(devs)} 台设备")
        except Exception as exc:
            self.log_message.emit(f"BLE 扫描失败: {exc}")

    async def _connect_async(self, address: str) -> None:
        await self._disconnect_async(silent=True)
        try:
            self.log_message.emit(f"正在 BLE 连接 {address}...")
            client = XiaoBleClient(target=address)
            await client.connect()
            self._client = client
            self.conn_changed.emit(True, client.device_name, client.device_address)
            resp = await client.request("config_get")
            self.response_received.emit(resp)
        except Exception as exc:
            self._client = None
            self.conn_changed.emit(False, "", "")
            self.log_message.emit(f"BLE 连接失败: {exc}")

    async def _disconnect_async(self, silent: bool = False) -> None:
        if self._client is not None:
            await self._client.disconnect()
            self._client = None
        if not silent:
            self.conn_changed.emit(False, "", "")
            self.log_message.emit("BLE 已断开")

    async def _request_async(self, cmd: str, params: dict[str, Any]) -> None:
        if self._client is None or not self._client.is_connected:
            self.log_message.emit("BLE 未连接，无法发送指令")
            return
        try:
            resp = await self._client.request(cmd, **params)
            self.response_received.emit(resp)
        except Exception as exc:
            self.log_message.emit(f"BLE 指令 ({cmd}) 失败: {exc}")
            if self._client is not None and not self._client.is_connected:
                self._client = None
                self.conn_changed.emit(False, "", "")


class TouchpadWidget(QWidget):
    """Relative touchpad widget for live mouse move/click/wheel testing."""

    move_delta = Signal(int, int, int)
    tap_click = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(180)
        self._dragging = False
        self._moved = False
        self._last_pos = None
        self._acc_x = 0.0
        self._acc_y = 0.0
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._flush_move)

    def _flush_move(self) -> None:
        dx = round(self._acc_x)
        dy = round(self._acc_y)
        self._acc_x = 0.0
        self._acc_y = 0.0
        if dx != 0 or dy != 0:
            self.move_delta.emit(dx, dy, 0)

    def paintEvent(self, _event: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor("#0f172a"))
        pen = QPen(QColor("#475569"), 2, Qt.PenStyle.DashLine)
        p.setPen(pen)
        p.drawRoundedRect(self.rect().adjusted(2, 2, -2, -2), 10, 10)
        p.setPen(QColor("#94a3b8"))
        p.drawText(
            self.rect(),
            Qt.AlignmentFlag.AlignCenter,
            "PC 触控板：按住左键拖动移动指针 / 轻点发送左键 / 滚轮滚动",
        )

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._moved = False
            self._last_pos = event.position()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not self._dragging or self._last_pos is None:
            return
        cur = event.position()
        dx = (cur.x() - self._last_pos.x()) * 1.4
        dy = (cur.y() - self._last_pos.y()) * 1.4
        self._last_pos = cur
        if abs(dx) > 1.0 or abs(dy) > 1.0:
            self._moved = True
        self._acc_x += dx
        self._acc_y += dy
        if not self._timer.isActive():
            self._timer.start(45)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            if self._timer.isActive():
                self._timer.stop()
                self._flush_move()
            if not self._moved:
                self.tap_click.emit()

    def wheelEvent(self, event: QWheelEvent) -> None:
        delta = event.angleDelta().y()
        if delta != 0:
            step = 1 if delta > 0 else -1
            self.move_delta.emit(0, 0, step)


class MainWindow(QMainWindow):
    """Desktop GUI for XIAO ESP32S3 Plus configuration and HID verification."""

    http_or_serial_done = Signal(dict)
    async_error = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("XIAO ESP32S3 Plus 桌面控制台 (BLE / HTTP / USB)")
        self.resize(920, 740)

        self.ble_worker = BleWorker()
        self.ble_connected = False
        self.latest_ip = ""

        self.ble_worker.scan_finished.connect(self._on_ble_scan_done)
        self.ble_worker.conn_changed.connect(self._on_ble_conn_changed)
        self.ble_worker.response_received.connect(self._on_json_response)
        self.ble_worker.log_message.connect(self._append_log)
        self.http_or_serial_done.connect(self._on_json_response)
        self.async_error.connect(self._append_log)

        self._build_ui()
        self._apply_dark_theme()

    def closeEvent(self, event: Any) -> None:
        self.ble_worker.stop()
        super().closeEvent(event)

    def _apply_dark_theme(self) -> None:
        self.setStyleSheet("""
            QMainWindow, QWidget { background-color: #0f172a; color: #f8fafc; font-size: 13px; }
            QGroupBox { border: 1px solid #334155; border-radius: 8px; margin-top: 10px; padding: 10px; font-weight: bold; color: #38bdf8; }
            QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; }
            QPushButton { background-color: #2563eb; color: #ffffff; border: none; border-radius: 6px; padding: 7px 12px; font-weight: bold; }
            QPushButton:hover { background-color: #1d4ed8; }
            QPushButton:disabled { background-color: #334155; color: #94a3b8; }
            QLineEdit, QComboBox, QTextEdit, QTableWidget { background-color: #1e293b; color: #f8fafc; border: 1px solid #334155; border-radius: 6px; padding: 5px; }
            QHeaderView::section { background-color: #334155; color: #e2e8f0; padding: 5px; border: none; }
            QTabBar::tab { background: #1e293b; color: #94a3b8; padding: 8px 16px; border-top-left-radius: 6px; border-top-right-radius: 6px; margin-right: 2px; }
            QTabBar::tab:selected { background: #2563eb; color: #ffffff; }
        """)

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)

        # Top connection bar
        conn_box = QGroupBox("连接通道 (BLE 无线 / 局域网 HTTP / USB 串口)")
        conn_lay = QGridLayout(conn_box)

        self.cmb_channel = QComboBox()
        self.cmb_channel.addItems(["BLE 无线", "局域网 HTTP", "USB 串口"])
        conn_lay.addWidget(QLabel("控制通道:"), 0, 0)
        conn_lay.addWidget(self.cmb_channel, 0, 1)

        self.cmb_ble = QComboBox()
        self.cmb_ble.setMinimumWidth(250)
        self.btn_ble_scan = QPushButton("扫描 BLE")
        self.btn_ble_conn = QPushButton("连接 BLE")
        self.btn_ble_disc = QPushButton("断开 BLE")
        self.btn_ble_scan.clicked.connect(self.ble_worker.start_scan)
        self.btn_ble_conn.clicked.connect(self._connect_selected_ble)
        self.btn_ble_disc.clicked.connect(self.ble_worker.disconnect_device)
        conn_lay.addWidget(QLabel("BLE 设备:"), 0, 2)
        conn_lay.addWidget(self.cmb_ble, 0, 3)
        conn_lay.addWidget(self.btn_ble_scan, 0, 4)
        conn_lay.addWidget(self.btn_ble_conn, 0, 5)
        conn_lay.addWidget(self.btn_ble_disc, 0, 6)

        self.ed_http = QLineEdit()
        self.ed_http.setPlaceholderText("局域网 IP（配网后自动填入，如 192.168.1.50）")
        self.ed_serial = QLineEdit(find_xiao_port())
        self.ed_serial.setMaximumWidth(90)
        self.lbl_badge = QLabel("未连接")
        self.lbl_badge.setStyleSheet("color: #f59e0b; font-weight: bold;")
        self.btn_refresh = QPushButton("刷新状态")
        self.btn_refresh.clicked.connect(lambda: self.dispatch_cmd("config_get"))
        self.btn_open_web = QPushButton("打开 Web 控制台")
        self.btn_open_web.clicked.connect(self._open_web_ui)

        conn_lay.addWidget(QLabel("HTTP 地址:"), 1, 0)
        conn_lay.addWidget(self.ed_http, 1, 1, 1, 3)
        conn_lay.addWidget(QLabel("串口:"), 1, 4)
        conn_lay.addWidget(self.ed_serial, 1, 5)
        conn_lay.addWidget(self.btn_refresh, 1, 6)

        status_bar = QHBoxLayout()
        status_bar.addWidget(self.lbl_badge, 1)
        status_bar.addWidget(self.btn_open_web)
        conn_lay.addLayout(status_bar, 2, 0, 1, 7)
        root.addWidget(conn_box)

        # Tabs
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)
        self.tabs.addTab(self._build_tab_device(), "1. 设备状态与终端切换")
        self.tabs.addTab(self._build_tab_wifi(), "2. Wi-Fi 网络配置")
        self.tabs.addTab(self._build_tab_hid(), "3. 键鼠测试台")

        # Log area
        log_box = QGroupBox("实时通信日志")
        log_lay = QVBoxLayout(log_box)
        self.txt_log = QTextEdit()
        self.txt_log.setReadOnly(True)
        self.txt_log.setMaximumHeight(140)
        log_lay.addWidget(self.txt_log)
        root.addWidget(log_box)

    def _build_tab_device(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)

        self.lbl_summary = QLabel("请先连接设备后点击「刷新状态」...")
        self.lbl_summary.setStyleSheet("background: #1e293b; padding: 10px; border-radius: 8px;")
        self.lbl_summary.setWordWrap(True)
        lay.addWidget(self.lbl_summary)

        mode_row = QHBoxLayout()
        btn_led = QPushButton("闪灯定位 (GPIO21)")
        btn_clear_bonds = QPushButton("清除当前槽位蓝牙绑定")
        btn_led.clicked.connect(lambda: self.dispatch_cmd("led", state="blink", count=3))
        btn_clear_bonds.clicked.connect(lambda: self.dispatch_cmd("ble_clear_bonds"))
        mode_row.addWidget(btn_led)
        mode_row.addWidget(btn_clear_bonds)
        lay.addLayout(mode_row)

        slot_box = QGroupBox("多终端蓝牙槽位 (Slot 1 ~ 15)")
        slot_box_lay = QVBoxLayout(slot_box)
        slot_scroll = QScrollArea()
        slot_scroll.setWidgetResizable(True)
        slot_container = QWidget()
        slot_grid = QGridLayout(slot_container)
        self.slot_widgets: dict[int, tuple[QLabel, QLineEdit, QPushButton]] = {}
        for s in range(1, 16):
            lbl = QLabel(f"Slot {s}: -")
            ed = QLineEdit()
            ed.setPlaceholderText("终端备注")
            btn_ren = QPushButton("保存备注")
            btn_sw = QPushButton(f"切换到 Slot {s}")
            btn_ren.clicked.connect(lambda _=False, sl=s, e=ed: self.dispatch_cmd("rename_slot", slot=sl, name=e.text().strip()))
            btn_sw.clicked.connect(lambda _=False, sl=s, e=ed: self.dispatch_cmd("set_slot", slot=sl, name=e.text().strip()))
            row = s - 1
            slot_grid.addWidget(lbl, row, 0)
            slot_grid.addWidget(ed, row, 1)
            slot_grid.addWidget(btn_ren, row, 2)
            slot_grid.addWidget(btn_sw, row, 3)
            self.slot_widgets[s] = (lbl, ed, btn_sw)
        slot_scroll.setWidget(slot_container)
        slot_box_lay.addWidget(slot_scroll)
        lay.addWidget(slot_box, 1)
        return w

    def _build_tab_wifi(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)

        top_row = QHBoxLayout()
        btn_scan = QPushButton("搜索周边 Wi-Fi")
        btn_stat = QPushButton("查看当前 IP")
        btn_forget = QPushButton("忘记已保存 Wi-Fi")
        btn_copy_ip = QPushButton("复制局域网 IP")
        btn_scan.clicked.connect(lambda: self.dispatch_cmd("wifi_scan", max_results=15))
        btn_stat.clicked.connect(lambda: self.dispatch_cmd("wifi_status"))
        btn_forget.clicked.connect(lambda: self.dispatch_cmd("wifi_forget"))
        btn_copy_ip.clicked.connect(self._copy_ip)
        top_row.addWidget(btn_scan)
        top_row.addWidget(btn_stat)
        top_row.addWidget(btn_forget)
        top_row.addWidget(btn_copy_ip)
        lay.addLayout(top_row)

        self.lbl_wifi_info = QLabel("Wi-Fi 状态：未获取")
        self.lbl_wifi_info.setStyleSheet("background: #1e293b; padding: 8px; border-radius: 6px;")
        lay.addWidget(self.lbl_wifi_info)

        self.tbl_wifi = QTableWidget(0, 4)
        self.tbl_wifi.setHorizontalHeaderLabels(["SSID", "信号 (dBm)", "信道", "加密"])
        self.tbl_wifi.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tbl_wifi.cellClicked.connect(self._on_wifi_row_clicked)
        lay.addWidget(self.tbl_wifi, 1)

        form_row = QHBoxLayout()
        self.ed_ssid = QLineEdit()
        self.ed_ssid.setPlaceholderText("Wi-Fi SSID（可在上方表格点击自动填入）")
        self.ed_pass = QLineEdit()
        self.ed_pass.setEchoMode(QLineEdit.EchoMode.Password)
        self.ed_pass.setPlaceholderText("Wi-Fi 密码")
        btn_conn = QPushButton("连接并保存 Wi-Fi")
        btn_conn.clicked.connect(self._connect_wifi)
        form_row.addWidget(self.ed_ssid, 2)
        form_row.addWidget(self.ed_pass, 2)
        form_row.addWidget(btn_conn, 1)
        lay.addLayout(form_row)
        return w

    def _build_tab_hid(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)

        self.touchpad = TouchpadWidget()
        self.touchpad.move_delta.connect(
            lambda dx, dy, wh: self.dispatch_cmd("mouse_move", quiet=True, dx=dx, dy=dy, wheel=wh)
        )
        self.touchpad.tap_click.connect(lambda: self.dispatch_cmd("mouse_click", button="left"))
        lay.addWidget(self.touchpad)

        btn_row = QHBoxLayout()
        for label, cmd, kw in [
            ("左键", "mouse_click", {"button": "left"}),
            ("右键", "mouse_click", {"button": "right"}),
            ("上滑", "mouse_drag", {"dx": 0, "dy": -200, "steps": 12}),
            ("下滑", "mouse_drag", {"dx": 0, "dy": 200, "steps": 12}),
            ("左滑", "mouse_drag", {"dx": -200, "dy": 0, "steps": 12}),
            ("右滑", "mouse_drag", {"dx": 200, "dy": 0, "steps": 12}),
        ]:
            b = QPushButton(label)
            b.clicked.connect(lambda _=False, c=cmd, p=kw: self.dispatch_cmd(c, **p))
            btn_row.addWidget(b)
        lay.addLayout(btn_row)

        txt_row = QHBoxLayout()
        self.ed_hid_text = QLineEdit("Hello from XIAO Desktop!")
        btn_send_txt = QPushButton("发送文本")
        btn_send_txt.clicked.connect(lambda: self.dispatch_cmd("key_text", text=self.ed_hid_text.text()))
        txt_row.addWidget(self.ed_hid_text, 1)
        txt_row.addWidget(btn_send_txt)
        lay.addLayout(txt_row)

        key_row = QHBoxLayout()
        for label, key_name in [
            ("Enter", "ENTER"),
            ("退格", "BACKSPACE"),
            ("Esc", "ESC"),
            ("Home", "HOME"),
            ("↑", "UP"),
            ("↓", "DOWN"),
            ("←", "LEFT"),
            ("→", "RIGHT"),
        ]:
            b = QPushButton(label)
            b.clicked.connect(lambda _=False, k=key_name: self.dispatch_cmd("key_tap", key=k))
            key_row.addWidget(b)
        lay.addLayout(key_row)
        lay.addStretch(1)
        return w

    def _connect_selected_ble(self) -> None:
        addr = self.cmb_ble.currentData()
        if not addr:
            self._append_log("请先点击「扫描 BLE」并选择一个 XIAO-HID 设备")
            return
        self.ble_worker.connect_device(addr)

    def _connect_wifi(self) -> None:
        ssid = self.ed_ssid.text().strip()
        if not ssid:
            QMessageBox.information(self, "提示", "请先填写或点选 Wi-Fi SSID")
            return
        self.dispatch_cmd("wifi_connect", ssid=ssid, password=self.ed_pass.text(), wait_ms=9000)

    def _copy_ip(self) -> None:
        ip = self.latest_ip or self.ed_http.text().strip()
        if not ip:
            return
        QApplication.clipboard().setText(ip)
        self._append_log(f"已复制 IP: {ip}")

    def _open_web_ui(self) -> None:
        host = (self.latest_ip or self.ed_http.text().strip()).rstrip("/")
        if not host:
            QMessageBox.information(self, "提示", "请先配网或填写设备局域网 IP")
            return
        url = host if host.startswith(("http://", "https://")) else f"http://{host}/"
        webbrowser.open(url)

    def _on_wifi_row_clicked(self, row: int, _col: int) -> None:
        item = self.tbl_wifi.item(row, 0)
        if item:
            ssid = item.text()
            if ssid != "<隐藏网络>":
                self.ed_ssid.setText(ssid)

    def dispatch_cmd(self, cmd: str, quiet: bool = False, **params: Any) -> None:
        channel = self.cmb_channel.currentText()
        if not quiet:
            self._append_log(f"[{channel}] -> {cmd} {params if params else ''}")
        if channel == "BLE 无线":
            self.ble_worker.send_command(cmd, params)
            return
        if channel == "局域网 HTTP":
            host = self.ed_http.text().strip()
            if not host:
                self._append_log("请先填写 HTTP 地址 / IP")
                return
            threading.Thread(
                target=self._run_http, args=(host, cmd, params), daemon=True
            ).start()
            return
        port = self.ed_serial.text().strip() or None
        threading.Thread(
            target=self._run_serial, args=(port, cmd, params), daemon=True
        ).start()

    def _run_http(self, host: str, cmd: str, params: dict[str, Any]) -> None:
        try:
            res = XiaoHttpClient(host).request(cmd, **params)
            self.http_or_serial_done.emit(res)
        except Exception as exc:
            self.async_error.emit(f"HTTP 请求失败: {exc}")

    def _run_serial(self, port: str | None, cmd: str, params: dict[str, Any]) -> None:
        try:
            with XiaoClient(port=port) as cli:
                res = cli.request(cmd, **params)
            self.http_or_serial_done.emit(res)
        except Exception as exc:
            self.async_error.emit(f"串口请求失败: {exc}")

    def _on_ble_scan_done(self, devices: list[dict[str, Any]]) -> None:
        self.cmb_ble.clear()
        for d in devices:
            self.cmb_ble.addItem(f"{d['name']} ({d['address']}) {d['rssi']} dBm", d["address"])

    def _on_ble_conn_changed(self, connected: bool, name: str, addr: str) -> None:
        self.ble_connected = connected
        if connected:
            self.lbl_badge.setText(f"BLE 已连接: {name} ({addr})")
            self.lbl_badge.setStyleSheet("color: #22c55e; font-weight: bold;")
        else:
            self.lbl_badge.setText("BLE 未连接")
            self.lbl_badge.setStyleSheet("color: #f59e0b; font-weight: bold;")

    def _on_json_response(self, data: dict[str, Any]) -> None:
        cmd = data.get("cmd", "")
        if cmd != "mouse_move":
            self._append_log(f"<- {json.dumps(data, ensure_ascii=False)}")
        if cmd in ("info", "config_get"):
            self._render_config(data)
        elif cmd == "wifi_scan":
            self._render_wifi_scan(data.get("networks", []))
        elif cmd in ("wifi_connect", "wifi_status", "wifi_forget"):
            self._render_wifi_info(data)
        elif cmd == "rename_slot":
            self._render_slots(data.get("slots", []))
        elif cmd in ("set_mode", "set_slot") and data.get("rebooting"):
            self._append_log("芯片正在重启应用新模式/槽位，约 3~4 秒后可重新连接或刷新...")

    def _render_config(self, d: dict[str, Any]) -> None:
        self.lbl_summary.setText(
            f"模式: {str(d.get('out_mode', '-')).upper()} | "
            f"激活槽位: Slot {d.get('ble_slot', '-')} ({d.get('ble_name', '-')}) | "
            f"BLE 对端: {d.get('ble_peer') or '无'} (绑定数 {d.get('ble_bonds', 0)})\n"
            f"芯片: {d.get('chip_model', '-')} @ {d.get('cpu_mhz', '-')} MHz | "
            f"温度: {d.get('temp_c', '-')} °C | 可用 PSRAM: {d.get('psram_free', 0) // 1024} KB"
        )
        self._render_wifi_info(d)
        self._render_slots(d.get("slots", []))

    def _render_wifi_info(self, d: dict[str, Any]) -> None:
        conn = bool(d.get("wifi_connected"))
        ip = d.get("wifi_ip") or ""
        if ip:
            self.latest_ip = ip
            self.ed_http.setText(ip)
        reason_txt = d.get("wifi_last_reason_text") or ""
        reason_suffix = f" ({reason_txt})" if (not conn and reason_txt) else ""
        status = (
            f"已连路由器: {d.get('wifi_ssid', '')} ({d.get('wifi_rssi', 0)} dBm) | 局域网 IP: {ip}"
            if conn
            else f"路由器未连接{reason_suffix} | 兜底热点: {d.get('ap_ssid', 'XIAO-S3-Setup')} ({d.get('ap_ip', '192.168.144.1')})"
        )
        self.lbl_wifi_info.setText(f"{status} | mDNS: http://{d.get('mdns', 'xiao-hid')}.local")

    def _render_slots(self, slots: list[dict[str, Any]]) -> None:
        for s in slots:
            idx = int(s.get("slot", 0))
            if idx not in self.slot_widgets:
                continue
            lbl, ed, btn_sw = self.slot_widgets[idx]
            active = bool(s.get("active"))
            lbl.setText(
                f"Slot {idx}: {s.get('ble_name')} ({s.get('ble_addr')})"
                + (" [当前激活]" if active else "")
            )
            lbl.setStyleSheet("color: #4ade80; font-weight: bold;" if active else "color: #f8fafc;")
            if ed.text().strip() == "":
                ed.setText(s.get("name", ""))
            btn_sw.setEnabled(not active)
            btn_sw.setText("已激活" if active else f"切换到 Slot {idx}")

    def _render_wifi_scan(self, nets: list[dict[str, Any]]) -> None:
        self.tbl_wifi.setRowCount(len(nets))
        for r, n in enumerate(nets):
            ssid = n.get("ssid") or "<隐藏网络>"
            self.tbl_wifi.setItem(r, 0, QTableWidgetItem(ssid))
            self.tbl_wifi.setItem(r, 1, QTableWidgetItem(str(n.get("rssi", ""))))
            self.tbl_wifi.setItem(r, 2, QTableWidgetItem(str(n.get("ch", ""))))
            self.tbl_wifi.setItem(r, 3, QTableWidgetItem(str(n.get("enc", ""))))

    def _append_log(self, msg: str) -> None:
        ts = time.strftime("%H:%M:%S")
        self.txt_log.append(f"[{ts}] {msg}")


def main() -> int:
    app = QApplication(sys.argv)
    win = MainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
