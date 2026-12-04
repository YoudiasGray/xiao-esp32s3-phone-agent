#!/usr/bin/env python3
"""Read-only hardware, connectivity, and capability diagnostics for Seeed Studio XIAO ESP32S3 Plus.

Uses pyserial directly against the ESP32-S3 USB-Serial/JTAG interface and ROM Bootloader
SLIP protocol without modifying flash or eFuses.
"""

from __future__ import annotations

import json
import pathlib
import struct
import subprocess
import sys
import time
from typing import Any

import serial
import serial.tools.list_ports

BASE_DIR = pathlib.Path(__file__).resolve().parent.parent
RAW_DIR = BASE_DIR / "diagnostics" / "raw"
SUMMARY_PATH = RAW_DIR / "verification_summary.json"

# ESP32-S3 ROM bootloader SLIP / command constants
SLIP_END = 0xC0
SLIP_ESC = 0xDB
SLIP_ESC_END = 0xDC
SLIP_ESC_ESC = 0xDD

CMD_SYNC = 0x08
CMD_READ_REG = 0x0A
CMD_SPI_ATTACH = 0x0D
CMD_READ_FLASH_SLOW = 0x0E
CMD_GET_SECURITY_INFO = 0x14

# ESP32-S3 registers
CHIP_DETECT_MAGIC_REG = 0x40001000
ESP32S3_CHIP_MAGIC = 0x00000009

EFUSE_BASE = 0x60007000
EFUSE_RD_REPEAT_DATA = [EFUSE_BASE + 0x030 + i * 4 for i in range(5)]
EFUSE_RD_MAC_SPI_SYS = [EFUSE_BASE + 0x044 + i * 4 for i in range(6)]

SPI1_BASE = 0x60002000
SPI_MEM_CMD_REG = SPI1_BASE + 0x00
SPI_MEM_ADDR_REG = SPI1_BASE + 0x04
SPI_MEM_USER_REG = SPI1_BASE + 0x18
SPI_MEM_USER1_REG = SPI1_BASE + 0x1C
SPI_MEM_USER2_REG = SPI1_BASE + 0x20
SPI_MEM_MOSI_DLEN_REG = SPI1_BASE + 0x24
SPI_MEM_MISO_DLEN_REG = SPI1_BASE + 0x28
SPI_MEM_W0_REG = SPI1_BASE + 0x58

SPI_MEM_USR_BIT = 1 << 18
SPI_MEM_USR_COMMAND = 1 << 31
SPI_MEM_USR_ADDR = 1 << 30
SPI_MEM_USR_MISO = 1 << 28

FLASH_MANUFACTURERS = {
    0x20: "XMC / Micron",
    0x5E: "Zbit Semiconductor",
    0x68: "Boya Microelectronics",
    0x85: "Puya Semiconductor",
    0x9D: "ISSI",
    0xA1: "Fudan Microelectronics",
    0xC2: "Macronix (MXIC)",
    0xC8: "GigaDevice",
    0xEF: "Winbond",
}

PART_TYPES = {0x00: "app", 0x01: "data"}
PART_SUBTYPES = {
    (0x00, 0x00): "factory",
    (0x00, 0x10): "ota_0",
    (0x00, 0x11): "ota_1",
    (0x00, 0x20): "test",
    (0x01, 0x00): "ota",
    (0x01, 0x01): "phy",
    (0x01, 0x02): "nvs",
    (0x01, 0x03): "coredump",
    (0x01, 0x04): "nvs_keys",
    (0x01, 0x05): "efuse_em",
    (0x01, 0x80): "esphttpd",
    (0x01, 0x81): "fat",
    (0x01, 0x82): "spiffs",
    (0x01, 0x83): "littlefs",
}


def slip_encode(payload: bytes) -> bytes:
    """Encode a frame using SLIP framing."""
    out = bytearray([SLIP_END])
    for b in payload:
        if b == SLIP_END:
            out.extend((SLIP_ESC, SLIP_ESC_END))
        elif b == SLIP_ESC:
            out.extend((SLIP_ESC, SLIP_ESC_ESC))
        else:
            out.append(b)
    out.append(SLIP_END)
    return bytes(out)


def read_slip_frame(ser: serial.Serial, timeout: float = 1.0) -> bytes:
    """Read one SLIP-encoded frame from serial."""
    deadline = time.monotonic() + timeout
    buf = bytearray()
    in_frame = False
    escaping = False
    while time.monotonic() < deadline:
        chunk = ser.read(ser.in_waiting or 1)
        if not chunk:
            continue
        for b in chunk:
            if not in_frame:
                if b == SLIP_END:
                    in_frame = True
                    buf.clear()
                    escaping = False
                continue
            if b == SLIP_END:
                if len(buf) > 0:
                    return bytes(buf)
                # Empty frame (back-to-back 0xC0): stay ready for start of next frame
                continue
            if escaping:
                escaping = False
                if b == SLIP_ESC_END:
                    buf.append(SLIP_END)
                elif b == SLIP_ESC_ESC:
                    buf.append(SLIP_ESC)
                else:
                    buf.append(b)
            elif b == SLIP_ESC:
                escaping = True
            else:
                buf.append(b)
    raise TimeoutError("Timed out waiting for SLIP frame from ESP32-S3 ROM")


def rom_command(
    ser: serial.Serial,
    op: int,
    data: bytes = b"",
    checksum: int = 0,
    timeout: float = 1.5,
) -> tuple[int, bytes, bytes]:
    """Send a ROM bootloader command and return (value, payload, status_bytes)."""
    pkt = struct.pack("<BBHI", 0x00, op, len(data), checksum) + data
    ser.write(slip_encode(pkt))
    ser.flush()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        rem = max(0.05, deadline - time.monotonic())
        frame = read_slip_frame(ser, timeout=rem)
        if len(frame) < 8:
            continue
        direction, resp_op, size, value = struct.unpack("<BBHI", frame[:8])
        if direction != 0x01 or resp_op != op:
            continue
        payload = frame[8 : 8 + size]
        status = payload[-2:] if len(payload) >= 2 else b""
        body = payload[:-2] if len(payload) >= 2 else payload
        if len(status) == 2 and status[0] != 0:
            raise RuntimeError(
                f"ROM command 0x{op:02X} returned error status: 0x{status[0]:02X} 0x{status[1]:02X}"
            )
        return value, body, status
    raise TimeoutError(f"Timed out waiting for response to ROM command 0x{op:02X}")


def read_reg(ser: serial.Serial, addr: int) -> int:
    """Read a 32-bit register via ROM READ_REG."""
    val, _, _ = rom_command(ser, CMD_READ_REG, struct.pack("<I", addr))
    return val


def write_reg(ser: serial.Serial, addr: int, value: int, mask: int = 0xFFFFFFFF, delay_us: int = 0) -> None:
    """Write a 32-bit register via ROM WRITE_REG (used only to restore/trigger SPI1 read registers)."""
    rom_command(ser, 0x09, struct.pack("<IIII", addr, value, mask, delay_us))


def detect_port(preferred: str = "COM7") -> tuple[str, dict[str, Any]]:
    """Find Espressif VID 0x303A port or fall back to preferred port."""
    ports = list(serial.tools.list_ports.comports())
    chosen = None
    for p in ports:
        if p.vid == 0x303A:
            chosen = p
            break
    if chosen is None:
        for p in ports:
            if p.device.upper() == preferred.upper():
                chosen = p
                break
    if chosen is None:
        return preferred, {"device": preferred, "detected_by": "fallback"}
    return chosen.device, {
        "device": chosen.device,
        "name": chosen.name,
        "description": chosen.description,
        "hwid": chosen.hwid,
        "vid": f"0x{chosen.vid:04X}" if chosen.vid is not None else None,
        "pid": f"0x{chosen.pid:04X}" if chosen.pid is not None else None,
        "serial_number": chosen.serial_number,
        "location": chosen.location,
        "manufacturer": chosen.manufacturer,
        "product": chosen.product,
        "interface": chosen.interface,
    }


def query_pnp_usb_devices() -> list[dict[str, Any]]:
    """Query Windows PnP devices for Espressif VID_303A."""
    ps_cmd = (
        "Get-PnpDevice | Where-Object { $_.InstanceId -like '*VID_303A*' } | "
        "Select-Object Class, Status, FriendlyName, InstanceId, Manufacturer | ConvertTo-Json -Compress"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps_cmd],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return [{"error": proc.stderr.strip() or "No VID_303A PnP devices returned"}]
    parsed = json.loads(proc.stdout)
    return parsed if isinstance(parsed, list) else [parsed]


def wait_for_port(port: str, timeout: float = 6.0) -> bool:
    """Wait until serial port appears in list_ports."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        names = {p.device.upper() for p in serial.tools.list_ports.comports()}
        if port.upper() in names:
            return True
        time.sleep(0.2)
    return False


def listen_serial(port: str, duration: float = 2.5, baud: int = 115200) -> dict[str, Any]:
    """Open serial without toggling reset and capture any output."""
    if not wait_for_port(port, timeout=4.0):
        return {"port_available": False, "byte_count": 0, "text": "", "hex_preview": ""}
    buf = bytearray()
    ser = serial.Serial()
    ser.port = port
    ser.baudrate = baud
    ser.timeout = 0.1
    ser.dtr = False
    ser.rts = False
    try:
        ser.open()
        ser.dtr = False
        ser.rts = False
        end = time.monotonic() + duration
        while time.monotonic() < end:
            data = ser.read(ser.in_waiting or 1)
            if data:
                buf.extend(data)
    except serial.SerialException as exc:
        return {"port_available": True, "error": str(exc), "byte_count": len(buf)}
    finally:
        if ser.is_open:
            ser.close()
    text = buf.decode("utf-8", errors="replace")
    return {
        "port_available": True,
        "byte_count": len(buf),
        "text": text,
        "hex_preview": buf[:128].hex(),
    }


def open_and_sync_bootloader(port: str) -> serial.Serial:
    """Trigger ESP32-S3 USB-Serial/JTAG download reset and SYNC with ROM bootloader."""
    ser = serial.Serial()
    ser.port = port
    ser.baudrate = 115200
    ser.timeout = 0.25
    ser.write_timeout = 1.0
    ser.open()

    try:
        # Espressif USB-Serial/JTAG download mode sequence
        ser.rts = False
        ser.dtr = False
        time.sleep(0.1)
        ser.dtr = True
        ser.rts = False
        time.sleep(0.1)
        ser.rts = True
        ser.dtr = False
        ser.rts = True
        time.sleep(0.1)
        ser.dtr = False
        ser.rts = False
    except serial.SerialException:
        try:
            ser.close()
        except Exception:
            pass
        if not wait_for_port(port, timeout=6.0):
            raise RuntimeError(f"Port {port} did not re-enumerate after download reset")
        time.sleep(0.4)
        ser.open()

    time.sleep(0.25)
    ser.reset_input_buffer()

    sync_payload = b"\x07\x07\x12\x20" + (b"\x55" * 32)
    last_err: Exception | None = None
    for _ in range(10):
        try:
            rom_command(ser, CMD_SYNC, sync_payload, timeout=0.4)
            # Drain any duplicate SYNC responses emitted by ROM
            time.sleep(0.08)
            while ser.in_waiting:
                ser.read(ser.in_waiting)
                time.sleep(0.03)
            return ser
        except Exception as exc:
            last_err = exc
            time.sleep(0.15)
    ser.close()
    raise RuntimeError(f"Failed to SYNC with ESP32-S3 ROM bootloader on {port}: {last_err}")


def spi1_command_read(
    ser: serial.Serial,
    cmd_val: int,
    read_bytes: int,
    addr: int | None = None,
    addr_bits: int = 24,
) -> bytes:
    """Execute a read-only SPI1 command via ESP32-S3 SPI_MEM registers and return read bytes."""
    if read_bytes > 64:
        raise ValueError("spi1_command_read supports at most 64 bytes per transaction")

    saved_user = read_reg(ser, SPI_MEM_USER_REG)
    saved_user1 = read_reg(ser, SPI_MEM_USER1_REG)
    saved_user2 = read_reg(ser, SPI_MEM_USER2_REG)
    saved_addr = read_reg(ser, SPI_MEM_ADDR_REG)
    saved_miso_dlen = read_reg(ser, SPI_MEM_MISO_DLEN_REG)
    saved_mosi_dlen = read_reg(ser, SPI_MEM_MOSI_DLEN_REG)

    try:
        user_val = SPI_MEM_USR_COMMAND
        if addr is not None:
            user_val |= SPI_MEM_USR_ADDR
            # ESP32-S3 SPI_MEM_ADDR_REG takes address in lower bits when USR_ADDR_BITLEN is set,
            # wait: verify whether 0x0 or non-zero addr is shifted on S3.
            write_reg(ser, SPI_MEM_ADDR_REG, addr)
            user1_val = (saved_user1 & ~(0x3F << 26)) | ((addr_bits - 1) << 26)
            write_reg(ser, SPI_MEM_USER1_REG, user1_val)
        if read_bytes > 0:
            user_val |= SPI_MEM_USR_MISO
            write_reg(ser, SPI_MEM_MISO_DLEN_REG, read_bytes * 8 - 1)
        write_reg(ser, SPI_MEM_MOSI_DLEN_REG, 0)
        write_reg(ser, SPI_MEM_USER_REG, user_val)
        write_reg(ser, SPI_MEM_USER2_REG, (7 << 28) | (cmd_val & 0xFFFF))

        # Clear W0..W(n-1)
        words_needed = (read_bytes + 3) // 4
        for idx in range(words_needed):
            write_reg(ser, SPI_MEM_W0_REG + idx * 4, 0)

        # Trigger SPI1 user transaction
        write_reg(ser, SPI_MEM_CMD_REG, SPI_MEM_USR_BIT)
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            if (read_reg(ser, SPI_MEM_CMD_REG) & SPI_MEM_USR_BIT) == 0:
                break
        else:
            raise TimeoutError(f"SPI1 command 0x{cmd_val:02X} timed out")

        raw = bytearray()
        for idx in range(words_needed):
            w = read_reg(ser, SPI_MEM_W0_REG + idx * 4)
            raw.extend(struct.pack("<I", w))
        return bytes(raw[:read_bytes])
    finally:
        write_reg(ser, SPI_MEM_USER_REG, saved_user)
        write_reg(ser, SPI_MEM_USER1_REG, saved_user1)
        write_reg(ser, SPI_MEM_USER2_REG, saved_user2)
        write_reg(ser, SPI_MEM_ADDR_REG, saved_addr)
        write_reg(ser, SPI_MEM_MISO_DLEN_REG, saved_miso_dlen)
        write_reg(ser, SPI_MEM_MOSI_DLEN_REG, saved_mosi_dlen)


def read_flash_slow_rom(ser: serial.Serial, offset: int, size: int) -> bytes:
    """Read flash via ROM CMD_READ_FLASH_SLOW (0x0E)."""
    _, body, _ = rom_command(ser, CMD_READ_FLASH_SLOW, struct.pack("<II", offset, size), timeout=3.0)
    return body


def read_flash_spi1(ser: serial.Serial, offset: int, size: int) -> bytes:
    """Fallback read-only flash read via SPI1 READ (0x03) in <=64B chunks."""
    out = bytearray()
    pos = offset
    remaining = size
    while remaining > 0:
        chunk = min(64, remaining)
        out.extend(spi1_command_read(ser, 0x03, chunk, addr=pos, addr_bits=24))
        pos += chunk
        remaining -= chunk
    return bytes(out)


def read_flash_bytes(ser: serial.Serial, offset: int, size: int) -> tuple[bytes, str]:
    """Read flash bytes using ROM READ_FLASH_SLOW with SPI1 0x03 fallback."""
    try:
        data = read_flash_slow_rom(ser, offset, size)
        if len(data) == size:
            return data, "rom_read_flash_slow"
    except Exception:
        pass
    return read_flash_spi1(ser, offset, size), "spi1_0x03_fallback"


def decode_efuse_specs(ser: serial.Serial) -> dict[str, Any]:
    """Read and decode ESP32-S3 eFuse capability & hardware spec registers."""
    sys_words = [read_reg(ser, addr) for addr in EFUSE_RD_MAC_SPI_SYS]
    repeat_words = [read_reg(ser, addr) for addr in EFUSE_RD_REPEAT_DATA]

    w0, w1, w2, w3, w4, w5 = sys_words
    mac_bytes = bytes([
        (w1 >> 8) & 0xFF,
        w1 & 0xFF,
        (w0 >> 24) & 0xFF,
        (w0 >> 16) & 0xFF,
        (w0 >> 8) & 0xFF,
        w0 & 0xFF,
    ])
    mac_str = ":".join(f"{b:02X}" for b in mac_bytes)

    pkg_version = (w3 >> 21) & 0x7
    major_rev = (w3 >> 24) & 0x3
    minor_rev = (((w5 >> 23) & 0x1) << 3) | ((w3 >> 18) & 0x7)
    embedded_flash_cap = (w3 >> 27) & 0x7
    embedded_psram_cap = ((w4 >> 3) & 0x3) | (((w5 >> 19) & 0x1) << 2)
    psram_vendor = (w4 >> 7) & 0x3
    flash_vendor = (w4 >> 0) & 0x7
    disable_wafer_version_major = (w4 >> 18) & 0x1

    pkg_names = {
        0: "QFN56 (ESP32-S3)",
        1: "LGA56 (ESP32-S3-PICO-1)",
    }
    emb_flash_names = {
        0: "None (External SPI Flash)",
        1: "8MB Embedded Flash",
        2: "4MB Embedded Flash",
    }
    emb_psram_names = {
        0: "None",
        1: "8MB OPI PSRAM (3.3V)",
        2: "2MB Quad PSRAM (3.3V)",
        3: "4MB PSRAM",
        4: "8MB PSRAM (1.8V)",
    }
    psram_vendor_names = {0: "None", 1: "AP_3v3", 2: "AP_1v8", 3: "Reserved"}

    # Decode key security / interface flags from EFUSE_RD_REPEAT_DATA0 (repeat_words[0])
    r0 = repeat_words[0]
    r1 = repeat_words[1]
    dis_icache = bool((r0 >> 8) & 0x1)
    dis_dcache = bool((r0 >> 9) & 0x1)
    dis_usb_otg = bool((r0 >> 14) & 0x1)
    dis_usb_jtag = bool((r0 >> 15) & 0x1)
    dis_download_icache = bool((r0 >> 16) & 0x1)
    dis_download_dcache = bool((r0 >> 17) & 0x1)
    dis_force_download = bool((r0 >> 20) & 0x1)
    dis_usb_serial_jtag = bool((r0 >> 22) & 0x1)
    dis_usb_otg_download_mode = bool((r0 >> 23) & 0x1)
    soft_dis_jtag = (r0 >> 28) & 0x7
    dis_pad_jtag = bool((r0 >> 31) & 0x1)
    spi_boot_crypt_cnt = (r1 >> 18) & 0x7

    return {
        "factory_mac": mac_str,
        "wafer_revision": f"v{major_rev}.{minor_rev}",
        "major_revision": major_rev,
        "minor_revision": minor_rev,
        "pkg_version": pkg_version,
        "package_name": pkg_names.get(pkg_version, f"Unknown ({pkg_version})"),
        "embedded_flash_cap_code": embedded_flash_cap,
        "embedded_flash": emb_flash_names.get(embedded_flash_cap, f"Code {embedded_flash_cap}"),
        "embedded_psram_cap_code": embedded_psram_cap,
        "embedded_psram": emb_psram_names.get(embedded_psram_cap, f"Code {embedded_psram_cap}"),
        "psram_vendor_code": psram_vendor,
        "psram_vendor": psram_vendor_names.get(psram_vendor, f"Code {psram_vendor}"),
        "flash_vendor_efuse_code": flash_vendor,
        "disable_wafer_version_major": bool(disable_wafer_version_major),
        "efuse_interface_flags": {
            "dis_icache": dis_icache,
            "dis_dcache": dis_dcache,
            "dis_usb_otg": dis_usb_otg,
            "dis_usb_jtag": dis_usb_jtag,
            "dis_usb_serial_jtag": dis_usb_serial_jtag,
            "dis_usb_otg_download_mode": dis_usb_otg_download_mode,
            "dis_pad_jtag": dis_pad_jtag,
            "soft_dis_jtag": soft_dis_jtag,
            "dis_force_download": dis_force_download,
            "dis_download_icache": dis_download_icache,
            "dis_download_dcache": dis_download_dcache,
            "spi_boot_crypt_cnt": spi_boot_crypt_cnt,
        },
        "raw_mac_spi_sys": [f"0x{w:08X}" for w in sys_words],
        "raw_repeat_data": [f"0x{w:08X}" for w in repeat_words],
    }


def decode_security_info(ser: serial.Serial) -> dict[str, Any]:
    """Call ROM GET_SECURITY_INFO (0x14) and decode flags."""
    _, body, _ = rom_command(ser, CMD_GET_SECURITY_INFO, b"")
    if len(body) < 20:
        return {"raw_hex": body.hex(), "note": f"Unexpected length {len(body)}"}
    flags, flash_crypt_cnt = struct.unpack("<IB", body[:5])
    key_purposes = list(body[5:12])
    chip_id, api_version = struct.unpack("<II", body[12:20])
    return {
        "flags_hex": f"0x{flags:08X}",
        "secure_boot_en": bool(flags & (1 << 0)),
        "secure_boot_aggressive_revoke": bool(flags & (1 << 1)),
        "secure_download_enable": bool(flags & (1 << 2)),
        "secure_boot_key_revoke_0": bool(flags & (1 << 3)),
        "secure_boot_key_revoke_1": bool(flags & (1 << 4)),
        "secure_boot_key_revoke_2": bool(flags & (1 << 5)),
        "jtag_disable": bool(flags & (1 << 6)),
        "uart_download_disable": bool(flags & (1 << 7)),
        "flash_crypt_cnt": flash_crypt_cnt,
        "flash_encryption_enabled": bin(flash_crypt_cnt & 0x7).count("1") % 2 == 1,
        "key_purposes": key_purposes,
        "security_chip_id": chip_id,
        "rom_api_version": api_version,
    }


def parse_bootloader_header(data: bytes) -> dict[str, Any]:
    """Inspect ESP32-S3 bootloader image header at flash offset 0x0."""
    if len(data) < 24:
        return {"present": False, "reason": "Insufficient bytes"}
    if data == b"\xFF" * len(data):
        return {"present": False, "blank": True}
    magic = data[0]
    spi_modes = {0: "QIO", 1: "QOUT", 2: "DIO", 3: "DOUT", 4: "FAST_READ", 5: "SLOW_READ"}
    spi_sizes = {0: "1MB", 1: "2MB", 2: "4MB", 3: "8MB", 4: "16MB", 5: "32MB", 6: "64MB", 7: "128MB"}
    spi_freqs = {0: "40MHz", 1: "26MHz", 2: "20MHz", 0xF: "80MHz"}
    seg_count = data[1]
    spi_mode = data[2]
    spi_size_freq = data[3]
    entry_addr = struct.unpack("<I", data[4:8])[0]
    return {
        "present": magic == 0xE9,
        "magic": f"0x{magic:02X}",
        "segment_count": seg_count,
        "spi_mode": spi_modes.get(spi_mode, f"0x{spi_mode:02X}"),
        "configured_flash_size": spi_sizes.get((spi_size_freq >> 4) & 0xF, "unknown"),
        "configured_spi_freq": spi_freqs.get(spi_size_freq & 0xF, "unknown"),
        "entry_addr": f"0x{entry_addr:08X}",
        "wp_pin": f"0x{data[8]:02X}",
        "chip_id_header": struct.unpack("<H", data[12:14])[0],
        "min_chip_rev_full": struct.unpack("<H", data[18:20])[0],
        "hash_appended": bool(data[23]),
        "first_32_bytes_hex": data[:32].hex(),
    }


def parse_partition_table(data: bytes) -> dict[str, Any]:
    """Parse ESP-IDF partition table at flash offset 0x8000."""
    if data[:2] != b"\xAA\x50":
        return {
            "found": False,
            "first_16_bytes_hex": data[:16].hex(),
            "all_ff": data == b"\xFF" * len(data),
            "entries": [],
        }
    entries = []
    for off in range(0, len(data), 32):
        rec = data[off : off + 32]
        if len(rec) < 32 or rec[:2] != b"\xAA\x50":
            break
        ptype, psubtype, p_offset, p_size = struct.unpack("<BBII", rec[2:12])
        raw_label = rec[12:28]
        label = raw_label.split(b"\x00", 1)[0].decode("utf-8", errors="replace")
        flags = struct.unpack("<I", rec[28:32])[0]
        entries.append({
            "label": label,
            "type": PART_TYPES.get(ptype, f"0x{ptype:02X}"),
            "subtype": PART_SUBTYPES.get((ptype, psubtype), f"0x{psubtype:02X}"),
            "offset": f"0x{p_offset:X}",
            "size_bytes": p_size,
            "size_human": f"{p_size // 1024} KB" if p_size < 1048576 else f"{p_size / 1048576:.2f} MB",
            "flags": f"0x{flags:08X}",
        })
    return {"found": True, "entries": entries}


def hard_reset_chip(ser: serial.Serial) -> None:
    """Reset ESP32-S3 back into normal execution mode."""
    ser.dtr = False
    ser.rts = True
    time.sleep(0.1)
    ser.rts = False
    ser.close()


def main() -> int:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    port, port_info = detect_port("COM7")

    result: dict[str, Any] = {
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S %z"),
        "port_info": port_info,
        "pnp_usb_devices": query_pnp_usb_devices(),
    }

    print(f"[1/5] Listening on {port} (pre-reset, 2.5s)...")
    result["pre_reset_serial"] = listen_serial(port, duration=2.5, baud=115200)

    print(f"[2/5] Entering ROM bootloader & SYNC on {port}...")
    ser = open_and_sync_bootloader(port)
    try:
        # Measure 10 consecutive READ_REG round-trips for link stability & latency
        t0 = time.perf_counter()
        magics = [read_reg(ser, CHIP_DETECT_MAGIC_REG) for _ in range(10)]
        dt_ms = (time.perf_counter() - t0) * 1000.0
        chip_magic = magics[0]
        result["rom_sync"] = {
            "success": True,
            "chip_magic": f"0x{chip_magic:08X}",
            "is_esp32s3": chip_magic == ESP32S3_CHIP_MAGIC,
            "ten_read_reg_all_identical": len(set(magics)) == 1,
            "avg_read_reg_latency_ms": round(dt_ms / 10.0, 2),
        }

        print("[3/5] Reading eFuse hardware specs & security info...")
        result["efuse_specs"] = decode_efuse_specs(ser)
        result["security_info"] = decode_security_info(ser)

        print("[4/5] Attaching SPI flash & reading JEDEC ID / status / headers...")
        rom_command(ser, CMD_SPI_ATTACH, struct.pack("<II", 0, 0))
        jedec = spi1_command_read(ser, 0x9F, 3)
        rdsr1 = spi1_command_read(ser, 0x05, 1)[0]
        rdsr2 = spi1_command_read(ser, 0x35, 1)[0]
        mfg_id, mem_type, cap_id = jedec[0], jedec[1], jedec[2]
        flash_size_bytes = (1 << cap_id) if 16 <= cap_id <= 28 else None

        # Read 0x0 bootloader header (256B), 0x8000 partition table (1024B), and timed 4KB read
        hdr_bytes, hdr_method = read_flash_bytes(ser, 0x0, 256)
        part_bytes, part_method = read_flash_bytes(ser, 0x8000, 1024)
        t_read0 = time.perf_counter()
        block4k, block_method = read_flash_bytes(ser, 0x0, 4096)
        t_read_elapsed = time.perf_counter() - t_read0
        kb_per_s = round((len(block4k) / 1024.0) / max(t_read_elapsed, 1e-6), 2)

        result["spi_flash"] = {
            "jedec_id_hex": jedec.hex().upper(),
            "manufacturer_id": f"0x{mfg_id:02X}",
            "manufacturer_name": FLASH_MANUFACTURERS.get(mfg_id, "Unknown"),
            "memory_type": f"0x{mem_type:02X}",
            "capacity_id": f"0x{cap_id:02X}",
            "detected_size_bytes": flash_size_bytes,
            "detected_size_mb": (flash_size_bytes // (1024 * 1024)) if flash_size_bytes else None,
            "status_reg_1": f"0x{rdsr1:02X}",
            "status_reg_2": f"0x{rdsr2:02X}",
            "quad_enable_bit": bool(rdsr2 & 0x02),
            "block_protect_bits": (rdsr1 >> 2) & 0x07,
            "read_4kb_method": block_method,
            "read_4kb_elapsed_s": round(t_read_elapsed, 3),
            "read_4kb_speed_kbps": kb_per_s,
        }
        result["flash_contents"] = {
            "bootloader_read_method": hdr_method,
            "bootloader_header": parse_bootloader_header(hdr_bytes),
            "partition_read_method": part_method,
            "partition_table": parse_partition_table(part_bytes),
        }

        print("[5/5] Resetting device to normal mode & capturing boot log...")
        hard_reset_chip(ser)
    except Exception:
        if ser.is_open:
            ser.close()
        raise

    time.sleep(0.8)
    re_enumerated = wait_for_port(port, timeout=6.0)
    post_boot = listen_serial(port, duration=3.5, baud=115200) if re_enumerated else {"port_available": False}
    result["post_reset_recovery"] = {
        "port_re_enumerated": re_enumerated,
        "post_reset_serial": post_boot,
    }

    SUMMARY_PATH.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Saved diagnostic summary to: {SUMMARY_PATH}")
    print(
        f"Chip ESP32-S3={result['rom_sync']['is_esp32s3']} "
        f"Rev={result['efuse_specs']['wafer_revision']} "
        f"MAC={result['efuse_specs']['factory_mac']} "
        f"Flash={result['spi_flash']['detected_size_mb']}MB ({result['spi_flash']['manufacturer_name']}) "
        f"PSRAM={result['efuse_specs']['embedded_psram']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
