#include <Arduino.h>
#include <ArduinoJson.h>
#include <ESPmDNS.h>
#include <NimBLEDevice.h>
#include <NimBLEHIDDevice.h>
#include <Preferences.h>
#include <WebServer.h>
#include <WiFi.h>
#include <cmath>
#include <esp_chip_info.h>
#include <esp_mac.h>
#include <esp_system.h>
#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>
#include <vector>

#include "web_ui.h"

#ifndef LED_BUILTIN
#define LED_BUILTIN 21
#endif

#ifndef BOOT_BUTTON_PIN
#define BOOT_BUTTON_PIN 0
#endif

#ifndef FW_VERSION
#define FW_VERSION "1.0.0"
#endif

#ifndef BOARD_VARIANT
#define BOARD_VARIANT "xiao-esp32s3-plus"
#endif

static const char* FW_NAME = "xiao-s3-plus-ble-web";
static const char* MDNS_HOST = "xiao-hid";
static const char* AP_SSID = "XIAO-S3-Setup";
static const char* AP_PASS = "12345678";

// Custom BLE Provisioning & Control GATT Service (Nordic UART-style UUIDs)
static const char* CFG_SVC_UUID = "6e400001-b5a3-f393-e0a9-e50e24dcca9e";
static const char* CFG_RX_UUID  = "6e400002-b5a3-f393-e0a9-e50e24dcca9e";
static const char* CFG_TX_UUID  = "6e400003-b5a3-f393-e0a9-e50e24dcca9e";

// Composite HID Report Map (adapted from ESP32 iPhone Agent by Henry Yuan,
// https://github.com/onehumanbeing/esp32-iphone-agent, MIT License):
//   Report ID 1: Standard 8-byte Boot Keyboard + 1-byte LED Output
//   Report ID 2: 6-byte Absolute Mouse (3 buttons, X/Y 0..32767, Relative Wheel)
static const uint8_t HID_REPORT_MAP[] = {
    0x05, 0x01, 0x09, 0x06, 0xA1, 0x01, 0x85, 0x01,
    0x05, 0x07, 0x19, 0xE0, 0x29, 0xE7, 0x15, 0x00,
    0x25, 0x01, 0x75, 0x01, 0x95, 0x08, 0x81, 0x02,
    0x95, 0x01, 0x75, 0x08, 0x81, 0x01,
    0x95, 0x05, 0x75, 0x01, 0x05, 0x08, 0x19, 0x01,
    0x29, 0x05, 0x91, 0x02, 0x95, 0x01, 0x75, 0x03, 0x91, 0x01,
    0x95, 0x06, 0x75, 0x08, 0x15, 0x00, 0x25, 0x65,
    0x05, 0x07, 0x19, 0x00, 0x29, 0x65, 0x81, 0x00,
    0xC0,

    0x05, 0x01, 0x09, 0x02, 0xA1, 0x01, 0x85, 0x02,
    0x09, 0x01, 0xA1, 0x00,
    0x05, 0x09, 0x19, 0x01, 0x29, 0x03, 0x15, 0x00,
    0x25, 0x01, 0x75, 0x01, 0x95, 0x03, 0x81, 0x02,
    0x95, 0x05, 0x81, 0x03,
    0x05, 0x01, 0x09, 0x30, 0x09, 0x31, 0x15, 0x00,
    0x26, 0xFF, 0x7F, 0x35, 0x00, 0x46, 0xFF, 0x7F,
    0x75, 0x10, 0x95, 0x02, 0x81, 0x02,
    0x09, 0x38, 0x15, 0x81, 0x25, 0x7F, 0x35, 0x00,
    0x45, 0x00, 0x75, 0x08, 0x95, 0x01, 0x81, 0x06,
    0xC0, 0xC0
};

// Persistent settings
static constexpr uint8_t MAX_BLE_SLOTS = 15;
static Preferences prefs;
static uint8_t cfgBleSlot = 1;  // 1..MAX_BLE_SLOTS
static String cfgSlotNames[MAX_BLE_SLOTS + 1];
static String cfgWifiSsid = "";
static String cfgWifiPass = "";
static String cfgApiToken = "";
static String cfgMonitorUrl = "";
static bool cfgTapWakeNudge = true;
static uint16_t cfgTapPreDelayMs = 80;
static uint16_t cfgTapHoldMs = 55;
static uint16_t cfgSwipeHoldEndMs = 120;

// Keep-Awake state (persisted in NVS xiao_cfg; defaults to enabled, key_ctrl, 8s, ttl_sec=0)
enum KeepAwakeMode : uint8_t {
    KA_MODE_KEY_CTRL = 0, // Left Ctrl tap 20ms (no typing/IME side-effect, resets iOS auto-lock)
    KA_MODE_KEY_F15  = 1, // F15 (0x6A) tap 20ms (non-printing HID key)
    KA_MODE_MOUSE    = 2, // Absolute pointer micro-nudge (+/- jitter)
    KA_MODE_BOTH     = 3, // Left Ctrl tap + absolute mouse nudge
};
static bool keepAwakeEnabled = true;
static uint8_t keepAwakeMode = KA_MODE_KEY_CTRL;
static uint16_t keepAwakeIntervalSec = 8;
static uint32_t keepAwakeTtlSec = 0;
static uint16_t keepAwakeJitter = 48;
static uint32_t keepAwakeStartMs = 0;
static uint32_t keepAwakePulseCount = 0;
static bool keepAwakePulseDir = false;
static uint32_t lastHidActivityMs = 0;

static const char* keepAwakeModeToStr(uint8_t mode) {
    switch (mode) {
        case KA_MODE_KEY_CTRL: return "key_ctrl";
        case KA_MODE_KEY_F15:  return "key_f15";
        case KA_MODE_MOUSE:    return "mouse";
        case KA_MODE_BOTH:     return "both";
        default:               return "key_ctrl";
    }
}

static bool parseKeepAwakeMode(const char* raw, uint8_t& outMode) {
    if (!raw || !raw[0]) return false;
    String s = raw;
    s.trim();
    s.toLowerCase();
    if (s == "key_ctrl" || s == "ctrl") { outMode = KA_MODE_KEY_CTRL; return true; }
    if (s == "key_f15" || s == "f15")   { outMode = KA_MODE_KEY_F15;  return true; }
    if (s == "mouse")                   { outMode = KA_MODE_MOUSE;    return true; }
    if (s == "both")                    { outMode = KA_MODE_BOTH;     return true; }
    return false;
}

// Runtime state
static bool bootLastSample = false;
static bool bootStablePressed = false;
static uint32_t bootDebounceMs = 0;
static uint32_t bootPressStartMs = 0;
static bool bootLongHandled = false;
static bool bootPendingActive = false;
static uint8_t bootPendingSlot = 1;
static uint32_t bootLastTapMs = 0;
static constexpr int32_t ABS_MAX = 32767;
static constexpr int32_t REL_TO_ABS_SCALE = 50;
static int32_t currentAbsX = 16384;
static int32_t currentAbsY = 16384;
static bool ledState = false;
static uint8_t currentMouseButtons = 0;
static bool mdnsStarted = false;
static bool apActive = false;
static bool staConnecting = false;
static uint32_t staConnectStartMs = 0;
static uint32_t staAttemptDisconnects = 0;
static uint32_t lastWifiRetryMs = 0;
static uint8_t lastWifiReason = 0;
static uint32_t wifiDisconnectCount = 0;
static uint32_t lastBleWatchdogMs = 0;
static bool pendingRestart = false;
static uint32_t restartAtMs = 0;

// NimBLE handles
static NimBLEServer* pServer = nullptr;
static NimBLEHIDDevice* pHid = nullptr;
static NimBLECharacteristic* inputKbd = nullptr;
static NimBLECharacteristic* outputKbd = nullptr;
static NimBLECharacteristic* inputMouse = nullptr;
static NimBLECharacteristic* cfgRxChr = nullptr;
static NimBLECharacteristic* cfgTxChr = nullptr;

static volatile bool bleConnected = false;
static volatile bool bleEncrypted = false;
static volatile uint16_t bleMtu = 23;
static String blePeerAddr = "";
static String activeBleName = "XIAO-HID-S1";
static uint8_t baseEfuseMac[6] = {0};

// Thread-safe BLE RX queue
static SemaphoreHandle_t bleRxMutex = nullptr;
static String bleRxAccum;
static std::vector<String> bleCmdQueue;

// HTTP Server
static WebServer httpServer(80);

static void setLed(bool on) {
    ledState = on;
    digitalWrite(LED_BUILTIN, on ? LOW : HIGH);
}

// Blink current slot using base-5 encoding: long blinks = slot/5, short blinks = slot%5.
static void blinkSlotCode(uint8_t slot) {
    uint8_t longs = slot / 5;
    uint8_t shorts = slot % 5;
    for (uint8_t i = 0; i < longs; ++i) {
        setLed(true);
        delay(260);
        setLed(false);
        delay(140);
    }
    if (longs > 0 && shorts > 0) delay(160);
    for (uint8_t i = 0; i < shorts; ++i) {
        setLed(true);
        delay(80);
        setLed(false);
        delay(110);
    }
}

static void formatMac(const uint8_t* mac, char* out, size_t len) {
    snprintf(out, len, "%02X:%02X:%02X:%02X:%02X:%02X",
             mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);
}

// Compute static random BLE address for slot 1..MAX_BLE_SLOTS.
// NimBLE expects little-endian bytes for setOwnAddr(); MSB byte[5] must have bits [7:6] = 11.
static void computeSlotBleAddr(uint8_t slot, uint8_t outAddrLE[6], String& outStrBE) {
    uint8_t be[6];
    memcpy(be, baseEfuseMac, 6);
    be[5] ^= static_cast<uint8_t>((slot * 0x17) + 0x05);
    be[4] ^= static_cast<uint8_t>(slot * 0x09);
    be[0] |= 0xC0;
    for (int i = 0; i < 6; ++i) {
        outAddrLE[i] = be[5 - i];
    }
    char buf[20];
    formatMac(be, buf, sizeof(buf));
    outStrBE = String(buf);
}

static String slotBleNameFor(uint8_t slot) {
    return String("XIAO-HID-S") + String(slot);
}

static const char* wifiReasonToText(uint8_t reason) {
    switch (reason) {
        case 0: return "";
        case 2: return "认证过期";
        case 15: return "握手超时/密码错误";
        case 201: return "未找到热点";
        case 202: return "认证失败/密码错误";
        case 203: return "关联失败";
        case 204: return "四次握手超时";
        case 205: return "连接失败";
        default: return "连接断开";
    }
}

static void loadConfig() {
    prefs.begin("xiao_cfg", false);
    cfgBleSlot = static_cast<uint8_t>(constrain(prefs.getUChar("ble_slot", 1), 1, MAX_BLE_SLOTS));
    for (uint8_t s = 1; s <= MAX_BLE_SLOTS; ++s) {
        String key = String("slot") + String(s) + "_name";
        String defName;
        if (s == 1) defName = "Android/Phone 1";
        else if (s == 2) defName = "iPhone/Tablet 2";
        else if (s == 3) defName = "PC/Other 3";
        else defName = String("Device ") + String(s);
        cfgSlotNames[s] = prefs.getString(key.c_str(), defName);
    }
    cfgWifiSsid = prefs.getString("wifi_ssid", "");
    cfgWifiPass = prefs.getString("wifi_pass", "");
    cfgApiToken = prefs.getString("api_token", "");
    cfgMonitorUrl = prefs.getString("mon_url", "");
    keepAwakeEnabled = prefs.getBool("ka_en", true);
    keepAwakeMode = prefs.getUChar("ka_mode", KA_MODE_KEY_CTRL);
    if (keepAwakeMode > KA_MODE_BOTH) keepAwakeMode = KA_MODE_KEY_CTRL;
    keepAwakeIntervalSec = static_cast<uint16_t>(constrain(prefs.getUShort("ka_int", 8), 5, 300));
    keepAwakeTtlSec = static_cast<uint32_t>(constrain(prefs.getUInt("ka_ttl", 0), 0, 86400));
    keepAwakeJitter = static_cast<uint16_t>(constrain(prefs.getUShort("ka_jit", 48), 1, 256));
    keepAwakeStartMs = keepAwakeEnabled ? millis() : 0;
    cfgTapWakeNudge = prefs.getBool("hid_nudge", true);
    cfgTapPreDelayMs = static_cast<uint16_t>(constrain(prefs.getUShort("hid_pre", 80), 10, 500));
    cfgTapHoldMs = static_cast<uint16_t>(constrain(prefs.getUShort("hid_hold", 55), 15, 500));
    cfgSwipeHoldEndMs = static_cast<uint16_t>(constrain(prefs.getUShort("hid_swend", 120), 0, 1000));
    prefs.end();
}

static bool sanitizeMonitorUrl(const String& raw, String& outClean) {
    String s = raw;
    s.trim();
    if (s.length() == 0) {
        outClean = "";
        return true;
    }
    if (s.length() > 192) return false;
    for (size_t i = 0; i < s.length(); ++i) {
        char c = s.charAt(i);
        if (c == '\r' || c == '\n' || c == ' ' || c == '\t') {
            return false;
        }
    }
    if (!s.startsWith("http://") && !s.startsWith("https://")) {
        return false;
    }
    while (s.endsWith("/")) {
        s.remove(s.length() - 1);
    }
    if (s.length() <= 8) return false;
    outClean = s;
    return true;
}

static void saveKeepAwakePrefs() {
    prefs.begin("xiao_cfg", false);
    if (!prefs.isKey("ka_en") || prefs.getBool("ka_en", true) != keepAwakeEnabled) {
        prefs.putBool("ka_en", keepAwakeEnabled);
    }
    if (!prefs.isKey("ka_mode") || prefs.getUChar("ka_mode", KA_MODE_KEY_CTRL) != keepAwakeMode) {
        prefs.putUChar("ka_mode", keepAwakeMode);
    }
    if (!prefs.isKey("ka_int") || prefs.getUShort("ka_int", 8) != keepAwakeIntervalSec) {
        prefs.putUShort("ka_int", keepAwakeIntervalSec);
    }
    if (!prefs.isKey("ka_ttl") || prefs.getUInt("ka_ttl", 0) != keepAwakeTtlSec) {
        prefs.putUInt("ka_ttl", keepAwakeTtlSec);
    }
    if (!prefs.isKey("ka_jit") || prefs.getUShort("ka_jit", 48) != keepAwakeJitter) {
        prefs.putUShort("ka_jit", keepAwakeJitter);
    }
    prefs.end();
}

static void saveHidDefaultPrefs() {
    prefs.begin("xiao_cfg", false);
    prefs.putBool("hid_nudge", cfgTapWakeNudge);
    prefs.putUShort("hid_pre", cfgTapPreDelayMs);
    prefs.putUShort("hid_hold", cfgTapHoldMs);
    prefs.putUShort("hid_swend", cfgSwipeHoldEndMs);
    prefs.end();
}

static void saveStringPref(const char* key, const String& val) {
    prefs.begin("xiao_cfg", false);
    prefs.putString(key, val);
    prefs.end();
}

static void saveUCharPref(const char* key, uint8_t val) {
    prefs.begin("xiao_cfg", false);
    prefs.putUChar(key, val);
    prefs.end();
}

class HidServerCallbacks : public NimBLEServerCallbacks {
    void onConnect(NimBLEServer* server, NimBLEConnInfo& connInfo) override {
        bleConnected = true;
        bleEncrypted = connInfo.isEncrypted();
        blePeerAddr = String(connInfo.getAddress().toString().c_str());
        server->updateConnParams(connInfo.getConnHandle(), 6, 12, 0, 200);
    }

    void onDisconnect(NimBLEServer* server, NimBLEConnInfo& connInfo, int reason) override {
        (void)server;
        (void)connInfo;
        (void)reason;
        bleConnected = false;
        bleEncrypted = false;
        bleMtu = 23;
        blePeerAddr = "";
        currentMouseButtons = 0;
        NimBLEDevice::startAdvertising();
    }

    void onMTUChange(uint16_t mtu, NimBLEConnInfo& connInfo) override {
        (void)connInfo;
        bleMtu = mtu;
    }

    void onAuthenticationComplete(NimBLEConnInfo& connInfo) override {
        bleEncrypted = connInfo.isEncrypted();
        blePeerAddr = String(connInfo.getAddress().toString().c_str());
    }
};

class CfgRxCallbacks : public NimBLECharacteristicCallbacks {
    void onWrite(NimBLECharacteristic* pCharacteristic, NimBLEConnInfo& connInfo) override {
        (void)connInfo;
        std::string val = pCharacteristic->getValue();
        if (val.empty()) return;
        if (xSemaphoreTake(bleRxMutex, pdMS_TO_TICKS(50)) == pdTRUE) {
            for (char c : val) {
                if (c == '\r') continue;
                if (c == '\n') {
                    bleRxAccum.trim();
                    if (bleRxAccum.length() > 0) {
                        bleCmdQueue.push_back(bleRxAccum);
                        bleRxAccum = "";
                    }
                } else if (bleRxAccum.length() < 2048) {
                    bleRxAccum += c;
                }
            }
            String trimmed = bleRxAccum;
            trimmed.trim();
            if (trimmed.startsWith("{") && trimmed.endsWith("}")) {
                bleCmdQueue.push_back(trimmed);
                bleRxAccum = "";
            }
            xSemaphoreGive(bleRxMutex);
        }
    }
};

static HidServerCallbacks serverCallbacks;
static CfgRxCallbacks cfgRxCallbacks;

static void initBleStack() {
    activeBleName = slotBleNameFor(cfgBleSlot);
    uint8_t slotAddrLE[6];
    String slotAddrStr;
    computeSlotBleAddr(cfgBleSlot, slotAddrLE, slotAddrStr);

    NimBLEDevice::init(activeBleName.c_str());
    NimBLEDevice::setOwnAddr(slotAddrLE);
    NimBLEDevice::setOwnAddrType(BLE_OWN_ADDR_RANDOM);
    NimBLEDevice::setMTU(247);
    NimBLEDevice::setSecurityAuth(true, false, true);
    NimBLEDevice::setSecurityIOCap(BLE_HS_IO_NO_INPUT_OUTPUT);

    pServer = NimBLEDevice::createServer();
    pServer->setCallbacks(&serverCallbacks);

    // HID Service (0x1812)
    pHid = new NimBLEHIDDevice(pServer);
    inputKbd = pHid->getInputReport(1);
    outputKbd = pHid->getOutputReport(1);
    inputMouse = pHid->getInputReport(2);
    pHid->setManufacturer("Seeed Studio");
    pHid->setPnp(0x02, 0x2886, 0x0056, 0x0301);
    pHid->setHidInfo(0x00, 0x02);
    pHid->setReportMap(const_cast<uint8_t*>(HID_REPORT_MAP), sizeof(HID_REPORT_MAP));
    pHid->setBatteryLevel(100);

    // Custom Config & Provisioning Service
    NimBLEService* cfgSvc = pServer->createService(CFG_SVC_UUID);
    cfgRxChr = cfgSvc->createCharacteristic(
        CFG_RX_UUID, NIMBLE_PROPERTY::WRITE | NIMBLE_PROPERTY::WRITE_NR);
    cfgRxChr->setCallbacks(&cfgRxCallbacks);
    cfgTxChr = cfgSvc->createCharacteristic(
        CFG_TX_UUID, NIMBLE_PROPERTY::READ | NIMBLE_PROPERTY::NOTIFY);
    cfgTxChr->setValue("{\"ready\":true}");

    pServer->start();

    NimBLEAdvertising* adv = NimBLEDevice::getAdvertising();
    adv->setAppearance(GENERIC_HID);
    adv->addServiceUUID(pHid->getHidService()->getUUID());
    adv->setName(activeBleName.c_str());

    NimBLEAdvertisementData scanResp;
    scanResp.setName(activeBleName.c_str());
    scanResp.addServiceUUID(NimBLEUUID(CFG_SVC_UUID));
    adv->setScanResponseData(scanResp);
    adv->enableScanResponse(true);
    adv->start();
}

static void sendBleNotifyJson(const String& jsonStr) {
    if (!bleConnected || !cfgTxChr) return;
    String line = jsonStr + "\n";
    size_t maxChunk = (bleMtu >= 30) ? min<size_t>(bleMtu - 3, 180) : 20;
    const char* raw = line.c_str();
    size_t total = line.length();
    size_t off = 0;
    while (off < total) {
        size_t len = min(maxChunk, total - off);
        cfgTxChr->setValue(reinterpret_cast<const uint8_t*>(raw + off), len);
        cfgTxChr->notify();
        off += len;
        if (off < total) delay(12);
    }
}

static int32_t normToAbs(double v) {
    if (v < 0.0) v = 0.0;
    if (v > 1.0) v = 1.0;
    return static_cast<int32_t>(lround(v * ABS_MAX));
}

static void sendAbsMouseReport(uint8_t buttons, int32_t x, int32_t y, int8_t wheel) {
    int32_t cx = constrain(x, 0, ABS_MAX);
    int32_t cy = constrain(y, 0, ABS_MAX);
    currentAbsX = cx;
    currentAbsY = cy;
    uint16_t ux = static_cast<uint16_t>(cx);
    uint16_t uy = static_cast<uint16_t>(cy);
    uint8_t report[6] = {
        static_cast<uint8_t>(buttons & 0x07),
        static_cast<uint8_t>(ux & 0xFF),
        static_cast<uint8_t>((ux >> 8) & 0xFF),
        static_cast<uint8_t>(uy & 0xFF),
        static_cast<uint8_t>((uy >> 8) & 0xFF),
        static_cast<uint8_t>(wheel),
    };
    inputMouse->setValue(report, sizeof(report));
    inputMouse->notify();
}

static void moveMouseChunked(uint8_t buttons, int32_t dx, int32_t dy, int32_t wheel) {
    int32_t tx = constrain(currentAbsX + dx * REL_TO_ABS_SCALE, 0, ABS_MAX);
    int32_t ty = constrain(currentAbsY + dy * REL_TO_ABS_SCALE, 0, ABS_MAX);
    if (wheel == 0) {
        sendAbsMouseReport(buttons, tx, ty, 0);
        return;
    }
    sendAbsMouseReport(buttons, tx, ty, static_cast<int8_t>(constrain(wheel, -127, 127)));
    wheel -= constrain(wheel, -127, 127);
    while (wheel != 0) {
        delay(8);
        int8_t sw = static_cast<int8_t>(constrain(wheel, -127, 127));
        sendAbsMouseReport(buttons, tx, ty, sw);
        wheel -= sw;
    }
}

static void glideAbsPointerProfiled(
    uint8_t buttons,
    int32_t x1,
    int32_t y1,
    int32_t x2,
    int32_t y2,
    int32_t durationMs,
    const char* profile
) {
    int steps;
    int stepDelay;
    const bool isEaseOut = (profile && strcmp(profile, "ease_out") == 0);
    const bool isFling = (profile && strcmp(profile, "fling") == 0);
    if (isEaseOut) {
        steps = constrain(durationMs / 16, 6, 120);
        stepDelay = max<int>(durationMs / steps, 14);
    } else if (isFling) {
        steps = constrain(durationMs / 12, 5, 80);
        stepDelay = max<int>(durationMs / steps, 10);
    } else {
        steps = constrain(durationMs / 10, 8, 120);
        stepDelay = max<int>(durationMs / steps, 6);
    }
    for (int s = 1; s <= steps; ++s) {
        double u = static_cast<double>(s) / static_cast<double>(steps);
        double t;
        if (isEaseOut) {
            double inv = 1.0 - u;
            t = 1.0 - inv * inv * inv;
        } else if (isFling) {
            t = u * u;
        } else {
            t = u;
        }
        int32_t cx = x1 + static_cast<int32_t>(lround(static_cast<double>(x2 - x1) * t));
        int32_t cy = y1 + static_cast<int32_t>(lround(static_cast<double>(y2 - y1) * t));
        sendAbsMouseReport(buttons, cx, cy, 0);
        delay(stepDelay);
    }
}

static void glideAbsPointer(uint8_t buttons, int32_t x1, int32_t y1, int32_t x2, int32_t y2, int32_t durationMs) {
    glideAbsPointerProfiled(buttons, x1, y1, x2, y2, durationMs, "linear");
}

static void activeBrakeAbsPointer(
    uint8_t heldButtons,
    int32_t ax1,
    int32_t ay1,
    int32_t ax2,
    int32_t ay2,
    int32_t brakeMs
) {
    if (brakeMs <= 0) return;
    int32_t toggleX = 0;
    int32_t toggleY = 0;
    if (abs(ay2 - ay1) >= abs(ax2 - ax1)) {
        toggleY = (ay2 > 0) ? -1 : 1;
    } else {
        toggleX = (ax2 > 0) ? -1 : 1;
    }
    const int brakeStepMs = 28;
    int ticks = constrain(brakeMs / brakeStepMs, 2, 18);
    for (int b = 0; b < ticks; ++b) {
        delay(brakeStepMs);
        bool nudge = (b % 2 == 0) && (b < ticks - 1);
        sendAbsMouseReport(heldButtons, nudge ? (ax2 + toggleX) : ax2, nudge ? (ay2 + toggleY) : ay2, 0);
    }
}

static uint8_t parseMouseButton(const char* name) {
    if (!name) return 0x01;
    if (strcasecmp(name, "right") == 0) return 0x02;
    if (strcasecmp(name, "middle") == 0) return 0x04;
    return 0x01;
}

static void sendKeyboardReport(uint8_t mods, uint8_t keycode) {
    uint8_t report[8] = {mods, 0x00, keycode, 0x00, 0x00, 0x00, 0x00, 0x00};
    inputKbd->setValue(report, sizeof(report));
    inputKbd->notify();
}

static bool asciiToHid(char c, uint8_t& keycode, bool& shift) {
    shift = false;
    if (c >= 'a' && c <= 'z') { keycode = 0x04 + (c - 'a'); return true; }
    if (c >= 'A' && c <= 'Z') { keycode = 0x04 + (c - 'A'); shift = true; return true; }
    if (c >= '1' && c <= '9') { keycode = 0x1E + (c - '1'); return true; }
    switch (c) {
        case '0': keycode = 0x27; return true;
        case '\n':
        case '\r': keycode = 0x28; return true;
        case '\t': keycode = 0x2B; return true;
        case ' ': keycode = 0x2C; return true;
        case '-': keycode = 0x2D; return true;
        case '_': keycode = 0x2D; shift = true; return true;
        case '=': keycode = 0x2E; return true;
        case '+': keycode = 0x2E; shift = true; return true;
        case '[': keycode = 0x2F; return true;
        case '{': keycode = 0x2F; shift = true; return true;
        case ']': keycode = 0x30; return true;
        case '}': keycode = 0x30; shift = true; return true;
        case '\\': keycode = 0x31; return true;
        case '|': keycode = 0x31; shift = true; return true;
        case ';': keycode = 0x33; return true;
        case ':': keycode = 0x33; shift = true; return true;
        case '\'': keycode = 0x34; return true;
        case '"': keycode = 0x34; shift = true; return true;
        case '`': keycode = 0x35; return true;
        case '~': keycode = 0x35; shift = true; return true;
        case ',': keycode = 0x36; return true;
        case '<': keycode = 0x36; shift = true; return true;
        case '.': keycode = 0x37; return true;
        case '>': keycode = 0x37; shift = true; return true;
        case '/': keycode = 0x38; return true;
        case '?': keycode = 0x38; shift = true; return true;
        case '!': keycode = 0x1E; shift = true; return true;
        case '@': keycode = 0x1F; shift = true; return true;
        case '#': keycode = 0x20; shift = true; return true;
        case '$': keycode = 0x21; shift = true; return true;
        case '%': keycode = 0x22; shift = true; return true;
        case '^': keycode = 0x23; shift = true; return true;
        case '&': keycode = 0x24; shift = true; return true;
        case '*': keycode = 0x25; shift = true; return true;
        case '(': keycode = 0x26; shift = true; return true;
        case ')': keycode = 0x27; shift = true; return true;
        default: return false;
    }
}

static bool namedKeyToHid(const char* name, uint8_t& keycode, uint8_t& implicitMod) {
    implicitMod = 0;
    if (!name || !name[0]) return false;
    if (strlen(name) == 1) {
        bool shift = false;
        if (asciiToHid(name[0], keycode, shift)) {
            if (shift) implicitMod = 0x02;
            return true;
        }
        return false;
    }
    if (strcasecmp(name, "ENTER") == 0 || strcasecmp(name, "RETURN") == 0) { keycode = 0x28; return true; }
    if (strcasecmp(name, "ESC") == 0 || strcasecmp(name, "ESCAPE") == 0) { keycode = 0x29; return true; }
    if (strcasecmp(name, "BACKSPACE") == 0 || strcasecmp(name, "BS") == 0) { keycode = 0x2A; return true; }
    if (strcasecmp(name, "TAB") == 0) { keycode = 0x2B; return true; }
    if (strcasecmp(name, "SPACE") == 0) { keycode = 0x2C; return true; }
    if (strcasecmp(name, "CAPSLOCK") == 0) { keycode = 0x39; return true; }
    if (strcasecmp(name, "F1") == 0) { keycode = 0x3A; return true; }
    if (strcasecmp(name, "F2") == 0) { keycode = 0x3B; return true; }
    if (strcasecmp(name, "F3") == 0) { keycode = 0x3C; return true; }
    if (strcasecmp(name, "F4") == 0) { keycode = 0x3D; return true; }
    if (strcasecmp(name, "F5") == 0) { keycode = 0x3E; return true; }
    if (strcasecmp(name, "F6") == 0) { keycode = 0x3F; return true; }
    if (strcasecmp(name, "F7") == 0) { keycode = 0x40; return true; }
    if (strcasecmp(name, "F8") == 0) { keycode = 0x41; return true; }
    if (strcasecmp(name, "F9") == 0) { keycode = 0x42; return true; }
    if (strcasecmp(name, "F10") == 0) { keycode = 0x43; return true; }
    if (strcasecmp(name, "F11") == 0) { keycode = 0x44; return true; }
    if (strcasecmp(name, "F12") == 0) { keycode = 0x45; return true; }
    if (strcasecmp(name, "HOME") == 0) { keycode = 0x4A; return true; }
    if (strcasecmp(name, "PGUP") == 0 || strcasecmp(name, "PAGEUP") == 0) { keycode = 0x4B; return true; }
    if (strcasecmp(name, "DELETE") == 0 || strcasecmp(name, "DEL") == 0) { keycode = 0x4C; return true; }
    if (strcasecmp(name, "END") == 0) { keycode = 0x4D; return true; }
    if (strcasecmp(name, "PGDN") == 0 || strcasecmp(name, "PAGEDOWN") == 0) { keycode = 0x4E; return true; }
    if (strcasecmp(name, "RIGHT") == 0) { keycode = 0x4F; return true; }
    if (strcasecmp(name, "LEFT") == 0) { keycode = 0x50; return true; }
    if (strcasecmp(name, "DOWN") == 0) { keycode = 0x51; return true; }
    if (strcasecmp(name, "UP") == 0) { keycode = 0x52; return true; }
    if (strcasecmp(name, "GUI") == 0 || strcasecmp(name, "WIN") == 0 || strcasecmp(name, "CMD") == 0) {
        keycode = 0x00;
        implicitMod = 0x08;
        return true;
    }
    return false;
}

static void onWifiEvent(WiFiEvent_t event, WiFiEventInfo_t info) {
    if (event == ARDUINO_EVENT_WIFI_STA_DISCONNECTED) {
        lastWifiReason = info.wifi_sta_disconnected.reason;
        ++wifiDisconnectCount;
        ++staAttemptDisconnects;
    } else if (event == ARDUINO_EVENT_WIFI_STA_GOT_IP) {
        lastWifiReason = 0;
        staAttemptDisconnects = 0;
    }
}

static void startFallbackAp() {
    if (apActive) return;
    WiFi.mode(cfgWifiSsid.length() > 0 ? WIFI_AP_STA : WIFI_AP);
    WiFi.softAPConfig(IPAddress(192, 168, 144, 1), IPAddress(192, 168, 144, 1), IPAddress(255, 255, 255, 0));
    WiFi.softAP(AP_SSID, AP_PASS);
    apActive = true;
}

static void stopFallbackAp() {
    if (!apActive) return;
    WiFi.softAPdisconnect(true);
    WiFi.mode(WIFI_STA);
    apActive = false;
}

static void beginStaAttempt() {
    stopFallbackAp();
    WiFi.disconnect(false);
    delay(40);
    WiFi.mode(WIFI_STA);
    WiFi.setAutoReconnect(false);
    WiFi.setHostname(MDNS_HOST);
    staAttemptDisconnects = 0;
    staConnecting = true;
    staConnectStartMs = millis();
    lastWifiRetryMs = millis();
    WiFi.begin(cfgWifiSsid.c_str(), cfgWifiPass.c_str());
}

static void startWifiOnBoot() {
    WiFi.onEvent(onWifiEvent);
    if (cfgWifiSsid.length() > 0) {
        beginStaAttempt();
    } else {
        startFallbackAp();
    }
}

static void serviceWifiAndMdns() {
    if (WiFi.status() == WL_CONNECTED) {
        if (staConnecting) {
            staConnecting = false;
            if (apActive) stopFallbackAp();
        }
        if (!mdnsStarted) {
            if (MDNS.begin(MDNS_HOST)) {
                MDNS.addService("http", "tcp", 80);
                mdnsStarted = true;
            }
        }
        return;
    }

    if (staConnecting) {
        bool timedOut = (millis() - staConnectStartMs > 12000);
        bool tooManyFails = (staAttemptDisconnects >= 3);
        if (timedOut || tooManyFails) {
            staConnecting = false;
            WiFi.disconnect(false);
            lastWifiRetryMs = millis();
            if (!apActive) startFallbackAp();
        }
    } else if (cfgWifiSsid.length() > 0 && (millis() - lastWifiRetryMs > 60000)) {
        // Gentle background retry every 60s without hammering the radio
        lastWifiRetryMs = millis();
        WiFi.mode(WIFI_AP_STA);
        WiFi.setAutoReconnect(false);
        WiFi.setHostname(MDNS_HOST);
        staAttemptDisconnects = 0;
        staConnecting = true;
        staConnectStartMs = millis();
        WiFi.begin(cfgWifiSsid.c_str(), cfgWifiPass.c_str());
    }
}

static void populateWifiStatus(JsonDocument& resp) {
    bool connected = (WiFi.status() == WL_CONNECTED);
    resp["wifi_configured"] = cfgWifiSsid.length() > 0;
    resp["wifi_ssid"] = cfgWifiSsid;
    resp["wifi_connected"] = connected;
    resp["wifi_status_code"] = static_cast<int>(WiFi.status());
    resp["wifi_last_reason"] = lastWifiReason;
    resp["wifi_last_reason_text"] = connected ? "" : wifiReasonToText(lastWifiReason);
    resp["wifi_disconnects"] = wifiDisconnectCount;
    resp["wifi_ip"] = connected ? WiFi.localIP().toString() : "";
    resp["wifi_rssi"] = connected ? WiFi.RSSI() : 0;
    resp["ap_active"] = apActive;
    resp["ap_ssid"] = apActive ? AP_SSID : "";
    resp["ap_ip"] = apActive ? WiFi.softAPIP().toString() : "";
    resp["mdns"] = MDNS_HOST;
    char macBuf[20];
    formatMac(baseEfuseMac, macBuf, sizeof(macBuf));
    resp["mac"] = macBuf;
}

static void populateBleStatus(JsonDocument& resp) {
    bool bleInit = NimBLEDevice::isInitialized();
    resp["ble_initialized"] = bleInit;
    resp["ble_slot"] = cfgBleSlot;
    resp["ble_max_slots"] = MAX_BLE_SLOTS;
#ifdef MYNEWT_VAL_BLE_STORE_MAX_BONDS
    resp["ble_max_bonds"] = MYNEWT_VAL_BLE_STORE_MAX_BONDS;
#endif
#ifdef MYNEWT_VAL_BLE_STORE_MAX_CCCDS
    resp["ble_max_cccds"] = MYNEWT_VAL_BLE_STORE_MAX_CCCDS;
#endif
    resp["boot_button_gpio"] = BOOT_BUTTON_PIN;
    resp["ble_name"] = activeBleName;
    resp["ble_advertising"] = bleInit ? NimBLEDevice::getAdvertising()->isAdvertising() : false;
    resp["ble_connected"] = bleConnected;
    resp["ble_encrypted"] = bleEncrypted;
    resp["ble_bonds"] = bleInit ? NimBLEDevice::getNumBonds() : 0;
    resp["ble_peer"] = blePeerAddr;
    resp["hid_pointer_mode"] = "absolute";
    resp["abs_x"] = roundf((static_cast<float>(currentAbsX) / ABS_MAX) * 10000.0f) / 10000.0f;
    resp["abs_y"] = roundf((static_cast<float>(currentAbsY) / ABS_MAX) * 10000.0f) / 10000.0f;
    resp["keep_awake_enabled"] = keepAwakeEnabled;
    resp["keep_awake_mode"] = keepAwakeModeToStr(keepAwakeMode);
    resp["keep_awake_interval_sec"] = keepAwakeIntervalSec;
    resp["keep_awake_ttl_sec"] = keepAwakeTtlSec;
    resp["keep_awake_jitter"] = keepAwakeJitter;
    resp["keep_awake_pulses"] = keepAwakePulseCount;
    uint32_t kaRemaining = 0;
    if (keepAwakeEnabled && keepAwakeTtlSec > 0) {
        uint32_t elapsedSec = (millis() - keepAwakeStartMs) / 1000UL;
        kaRemaining = (elapsedSec < keepAwakeTtlSec) ? (keepAwakeTtlSec - elapsedSec) : 0;
    }
    resp["keep_awake_remaining_sec"] = kaRemaining;
    resp["hid_tap_wake_nudge"] = cfgTapWakeNudge;
    resp["hid_tap_pre_delay_ms"] = cfgTapPreDelayMs;
    resp["hid_tap_hold_ms"] = cfgTapHoldMs;
    resp["hid_swipe_hold_end_ms"] = cfgSwipeHoldEndMs;
}

static void populateSlots(JsonDocument& resp) {
    JsonArray arr = resp["slots"].to<JsonArray>();
    for (uint8_t s = 1; s <= MAX_BLE_SLOTS; ++s) {
        uint8_t addrLE[6];
        String addrStr;
        computeSlotBleAddr(s, addrLE, addrStr);
        JsonObject item = arr.add<JsonObject>();
        item["slot"] = s;
        item["name"] = cfgSlotNames[s];
        item["ble_name"] = slotBleNameFor(s);
        item["ble_addr"] = addrStr;
        item["active"] = (s == cfgBleSlot);
    }
}

static void populateFullStatus(JsonDocument& resp) {
    esp_chip_info_t chipInfo;
    esp_chip_info(&chipInfo);
    resp["ok"] = true;
    resp["fw"] = FW_NAME;
    resp["fw_version"] = FW_VERSION;
    resp["board_variant"] = BOARD_VARIANT;
    resp["chip_model"] = ESP.getChipModel();
    resp["chip_rev"] = ESP.getChipRevision();
    resp["chip_cores"] = chipInfo.cores;
    resp["cpu_mhz"] = ESP.getCpuFreqMHz();
    resp["flash_size"] = ESP.getFlashChipSize();
    resp["psram_found"] = psramFound();
    resp["psram_size"] = ESP.getPsramSize();
    resp["psram_free"] = ESP.getFreePsram();
    resp["heap_free"] = ESP.getFreeHeap();
    resp["temp_c"] = roundf(temperatureRead() * 100.0f) / 100.0f;
    resp["led_on"] = ledState;
    resp["out_mode"] = "ble";
    resp["token_required"] = cfgApiToken.length() > 0;
    resp["monitor_url"] = cfgMonitorUrl;
    populateWifiStatus(resp);
    populateBleStatus(resp);
    populateSlots(resp);
}

static void scheduleRestart() {
    pendingRestart = true;
    restartAtMs = millis() + 350;
}

static void fireKeepAwakePulse() {
    bool didSend = false;
    if ((keepAwakeMode == KA_MODE_KEY_CTRL || keepAwakeMode == KA_MODE_BOTH) && inputKbd) {
        sendKeyboardReport(0x01, 0x00);
        delay(20);
        sendKeyboardReport(0x00, 0x00);
        didSend = true;
    } else if (keepAwakeMode == KA_MODE_KEY_F15 && inputKbd) {
        sendKeyboardReport(0x00, 0x6A);
        delay(20);
        sendKeyboardReport(0x00, 0x00);
        didSend = true;
    }
    if ((keepAwakeMode == KA_MODE_MOUSE || keepAwakeMode == KA_MODE_BOTH) && inputMouse) {
        int32_t step = keepAwakePulseDir
            ? static_cast<int32_t>(keepAwakeJitter)
            : -static_cast<int32_t>(keepAwakeJitter);
        int32_t nx = currentAbsX + step;
        if (nx > ABS_MAX || nx < 0) {
            nx = constrain(currentAbsX - step, 0, ABS_MAX);
        }
        keepAwakePulseDir = !keepAwakePulseDir;
        sendAbsMouseReport(currentMouseButtons, nx, currentAbsY, 0);
        didSend = true;
    }
    if (didSend) {
        lastHidActivityMs = millis();
        ++keepAwakePulseCount;
    }
}

static void tickKeepAwake() {
    if (!keepAwakeEnabled || !bleConnected || !bleEncrypted || currentMouseButtons != 0) {
        return;
    }
    bool needKbd = (keepAwakeMode == KA_MODE_KEY_CTRL || keepAwakeMode == KA_MODE_KEY_F15);
    bool needMouse = (keepAwakeMode == KA_MODE_MOUSE);
    if ((needKbd && !inputKbd) || (needMouse && !inputMouse) || (!inputKbd && !inputMouse)) {
        return;
    }
    uint32_t now = millis();
    if (keepAwakeTtlSec > 0 && (now - keepAwakeStartMs) >= (keepAwakeTtlSec * 1000UL)) {
        keepAwakeEnabled = false;
        keepAwakeStartMs = 0;
        return;
    }
    if ((now - lastHidActivityMs) >= (static_cast<uint32_t>(keepAwakeIntervalSec) * 1000UL)) {
        fireKeepAwakePulse();
    }
}

static bool executeHidSingleImpl(JsonVariantConst req, JsonObject resp) {
    const char* cmd = req["cmd"] | "";
    if (strcmp(cmd, "mouse_goto") == 0 || strcmp(cmd, "tap") == 0 || strcmp(cmd, "long_press") == 0) {
        if (!req["x"].is<double>() || !req["y"].is<double>()) {
            resp["ok"] = false;
            resp["error"] = "missing_xy";
            return false;
        }
    } else if (strcmp(cmd, "swipe") == 0) {
        if (!req["x1"].is<double>() || !req["y1"].is<double>() ||
            !req["x2"].is<double>() || !req["y2"].is<double>()) {
            resp["ok"] = false;
            resp["error"] = "missing_xy";
            return false;
        }
    }
    if (!bleConnected || !inputMouse || !inputKbd) {
        resp["ok"] = false;
        resp["error"] = "ble_not_connected";
        return false;
    }
    if (strcmp(cmd, "mouse_goto") == 0) {
        double x = req["x"].as<double>();
        double y = req["y"].as<double>();
        int32_t tx = normToAbs(x);
        int32_t ty = normToAbs(y);
        sendAbsMouseReport(currentMouseButtons, tx, ty, 0);
        resp["ok"] = true;
        resp["x"] = x;
        resp["y"] = y;
        resp["raw_x"] = tx;
        resp["raw_y"] = ty;
        return true;
    }
    if (strcmp(cmd, "tap") == 0) {
        double x = req["x"].as<double>();
        double y = req["y"].as<double>();
        int32_t tx = normToAbs(x);
        int32_t ty = normToAbs(y);
        uint8_t btn = parseMouseButton(req["button"] | "left");
        int count = constrain(static_cast<int>(req["count"] | 1), 1, 5);
        bool wakeNudge = req["wake_nudge"].is<bool>() ? req["wake_nudge"].as<bool>() : cfgTapWakeNudge;
        int32_t preDelayMs = constrain(
            static_cast<int32_t>(req["pre_delay_ms"] | static_cast<int32_t>(cfgTapPreDelayMs)),
            10,
            500);
        int32_t holdMs = constrain(
            static_cast<int32_t>(req["hold_ms"] | static_cast<int32_t>(cfgTapHoldMs)),
            15,
            500);
        // iOS AssistiveTouch ignores X/Y in reports that change button state and may
        // sleep/ignore a motionless report at the exact same coordinates:
        // optionally send a tiny +/-64 raw nudge first, then settle at (tx, ty) before pressing.
        if (wakeNudge) {
            int32_t nudgeX = (tx + 64 <= ABS_MAX) ? (tx + 64) : (tx - 64);
            int32_t nudgeY = (ty + 64 <= ABS_MAX) ? (ty + 64) : (ty - 64);
            sendAbsMouseReport(currentMouseButtons, nudgeX, nudgeY, 0);
            delay(45);
        }
        sendAbsMouseReport(currentMouseButtons, tx, ty, 0);
        delay(preDelayMs);
        for (int i = 0; i < count; ++i) {
            sendAbsMouseReport(currentMouseButtons | btn, tx, ty, 0);
            delay(holdMs);
            sendAbsMouseReport(currentMouseButtons, tx, ty, 0);
            if (i + 1 < count) delay(75);
        }
        resp["ok"] = true;
        resp["x"] = x;
        resp["y"] = y;
        resp["raw_x"] = tx;
        resp["raw_y"] = ty;
        resp["count"] = count;
        return true;
    }
    if (strcmp(cmd, "long_press") == 0) {
        double x = req["x"].as<double>();
        double y = req["y"].as<double>();
        int32_t tx = normToAbs(x);
        int32_t ty = normToAbs(y);
        uint8_t btn = parseMouseButton(req["button"] | "left");
        int32_t holdMs = constrain(static_cast<int32_t>(req["ms"] | 700), 100, 5000);
        sendAbsMouseReport(currentMouseButtons, tx, ty, 0);
        delay(30);
        sendAbsMouseReport(currentMouseButtons | btn, tx, ty, 0);
        delay(holdMs);
        sendAbsMouseReport(currentMouseButtons, tx, ty, 0);
        resp["ok"] = true;
        resp["x"] = x;
        resp["y"] = y;
        resp["ms"] = holdMs;
        return true;
    }
    if (strcmp(cmd, "swipe") == 0) {
        double x1 = req["x1"].as<double>();
        double y1 = req["y1"].as<double>();
        double x2 = req["x2"].as<double>();
        double y2 = req["y2"].as<double>();
        int32_t ax1 = normToAbs(x1);
        int32_t ay1 = normToAbs(y1);
        int32_t ax2 = normToAbs(x2);
        int32_t ay2 = normToAbs(y2);
        uint8_t btn = parseMouseButton(req["button"] | "left");
        const char* rawProfile = req["profile"] | "linear";
        const char* profile = "linear";
        if (strcasecmp(rawProfile, "ease_out") == 0 || strcasecmp(rawProfile, "precise") == 0) {
            profile = "ease_out";
        } else if (strcasecmp(rawProfile, "fling") == 0) {
            profile = "fling";
        }
        int32_t durationMs = constrain(static_cast<int32_t>(req["duration_ms"] | 350), 60, 3000);
        int32_t defaultBrakeMs = (strcmp(profile, "ease_out") == 0) ? 140 : 0;
        int32_t brakeMs = req["brake_ms"].isNull()
            ? defaultBrakeMs
            : constrain(req["brake_ms"].as<int32_t>(), 0, 500);
        int32_t defaultHoldEndMs = (strcmp(profile, "ease_out") == 0)
            ? 60
            : ((strcmp(profile, "fling") == 0) ? 0 : static_cast<int32_t>(cfgSwipeHoldEndMs));
        int32_t holdEndMs = req["hold_end_ms"].isNull()
            ? defaultHoldEndMs
            : constrain(req["hold_end_ms"].as<int32_t>(), 0, 1000);
        uint8_t held = currentMouseButtons | btn;
        sendAbsMouseReport(currentMouseButtons, ax1, ay1, 0);
        delay(30);
        sendAbsMouseReport(held, ax1, ay1, 0);
        delay(35);
        glideAbsPointerProfiled(held, ax1, ay1, ax2, ay2, durationMs, profile);
        if (brakeMs > 0) activeBrakeAbsPointer(held, ax1, ay1, ax2, ay2, brakeMs);
        if (holdEndMs > 0) delay(holdEndMs);
        sendAbsMouseReport(currentMouseButtons, ax2, ay2, 0);
        resp["ok"] = true;
        resp["x1"] = x1;
        resp["y1"] = y1;
        resp["x2"] = x2;
        resp["y2"] = y2;
        resp["profile"] = profile;
        resp["duration_ms"] = durationMs;
        resp["brake_ms"] = brakeMs;
        resp["hold_end_ms"] = holdEndMs;
        return true;
    }
    if (strcmp(cmd, "mouse_move") == 0) {
        int32_t dx = req["dx"] | 0;
        int32_t dy = req["dy"] | 0;
        int32_t wheel = req["wheel"] | 0;
        moveMouseChunked(currentMouseButtons, dx, dy, wheel);
        resp["ok"] = true;
        resp["dx"] = dx;
        resp["dy"] = dy;
        resp["wheel"] = wheel;
        return true;
    }
    if (strcmp(cmd, "mouse_click") == 0) {
        uint8_t btn = parseMouseButton(req["button"] | "left");
        int count = constrain(static_cast<int>(req["count"] | 1), 1, 5);
        for (int i = 0; i < count; ++i) {
            sendAbsMouseReport(currentMouseButtons | btn, currentAbsX, currentAbsY, 0);
            delay(35);
            sendAbsMouseReport(currentMouseButtons, currentAbsX, currentAbsY, 0);
            if (i + 1 < count) delay(75);
        }
        resp["ok"] = true;
        resp["count"] = count;
        return true;
    }
    if (strcmp(cmd, "mouse_down") == 0) {
        uint8_t btn = parseMouseButton(req["button"] | "left");
        currentMouseButtons |= btn;
        sendAbsMouseReport(currentMouseButtons, currentAbsX, currentAbsY, 0);
        resp["ok"] = true;
        resp["buttons"] = currentMouseButtons;
        return true;
    }
    if (strcmp(cmd, "mouse_up") == 0) {
        uint8_t btn = parseMouseButton(req["button"] | "left");
        currentMouseButtons &= ~btn;
        sendAbsMouseReport(currentMouseButtons, currentAbsX, currentAbsY, 0);
        resp["ok"] = true;
        resp["buttons"] = currentMouseButtons;
        return true;
    }
    if (strcmp(cmd, "mouse_drag") == 0) {
        uint8_t btn = parseMouseButton(req["button"] | "left");
        int32_t dx = req["dx"] | 0;
        int32_t dy = req["dy"] | 0;
        int steps = constrain(static_cast<int>(req["steps"] | 12), 1, 100);
        int32_t durationMs = constrain(steps * 20, 80, 2000);
        int32_t sx = currentAbsX;
        int32_t sy = currentAbsY;
        int32_t tx = constrain(sx + dx * REL_TO_ABS_SCALE, 0, ABS_MAX);
        int32_t ty = constrain(sy + dy * REL_TO_ABS_SCALE, 0, ABS_MAX);
        uint8_t held = currentMouseButtons | btn;
        sendAbsMouseReport(currentMouseButtons, sx, sy, 0);
        delay(30);
        sendAbsMouseReport(held, sx, sy, 0);
        delay(35);
        glideAbsPointer(held, sx, sy, tx, ty, durationMs);
        delay(25);
        sendAbsMouseReport(currentMouseButtons, tx, ty, 0);
        resp["ok"] = true;
        resp["dx"] = dx;
        resp["dy"] = dy;
        return true;
    }
    if (strcmp(cmd, "key_tap") == 0) {
        const char* keyName = req["key"] | "";
        uint8_t keycode = 0, mods = 0;
        if (!namedKeyToHid(keyName, keycode, mods)) {
            resp["ok"] = false;
            resp["error"] = "unsupported_key";
            return false;
        }
        if (req["mods"].is<JsonArrayConst>()) {
            for (JsonVariantConst v : req["mods"].as<JsonArrayConst>()) {
                const char* m = v | "";
                if (strcasecmp(m, "CTRL") == 0 || strcasecmp(m, "LCTRL") == 0) mods |= 0x01;
                else if (strcasecmp(m, "SHIFT") == 0 || strcasecmp(m, "LSHIFT") == 0) mods |= 0x02;
                else if (strcasecmp(m, "ALT") == 0 || strcasecmp(m, "LALT") == 0) mods |= 0x04;
                else if (strcasecmp(m, "GUI") == 0 || strcasecmp(m, "WIN") == 0 || strcasecmp(m, "CMD") == 0) mods |= 0x08;
            }
        }
        sendKeyboardReport(mods, keycode);
        delay(30);
        sendKeyboardReport(0, 0);
        resp["ok"] = true;
        resp["key"] = keyName;
        return true;
    }
    if (strcmp(cmd, "key_text") == 0) {
        const char* text = req["text"] | "";
        size_t typed = 0, skipped = 0;
        for (const char* p = text; *p != '\0'; ++p) {
            uint8_t keycode = 0;
            bool shift = false;
            if (asciiToHid(*p, keycode, shift)) {
                sendKeyboardReport(shift ? 0x02 : 0x00, keycode);
                delay(18);
                sendKeyboardReport(0, 0);
                delay(18);
                ++typed;
            } else {
                ++skipped;
            }
        }
        resp["ok"] = true;
        resp["typed"] = typed;
        resp["skipped"] = skipped;
        return true;
    }
    resp["ok"] = false;
    resp["error"] = "unknown_hid_cmd";
    return false;
}

static bool executeHidSingle(JsonVariantConst req, JsonObject resp) {
    bool ok = executeHidSingleImpl(req, resp);
    if (ok) {
        lastHidActivityMs = millis();
    }
    return ok;
}

static String processCommandDoc(const JsonDocument& req) {
    JsonDocument resp;
    const char* cmd = req["cmd"] | "";
    resp["cmd"] = cmd;

    if (strcmp(cmd, "ping") == 0) {
        resp["ok"] = true;
        resp["uptime_ms"] = millis();
        resp["fw"] = FW_NAME;
        resp["fw_version"] = FW_VERSION;
        resp["board_variant"] = BOARD_VARIANT;
        resp["out_mode"] = "ble";
    } else if (strcmp(cmd, "info") == 0 || strcmp(cmd, "config_get") == 0) {
        populateFullStatus(resp);
    } else if (strcmp(cmd, "psram_test") == 0) {
        size_t kb = req["kb"] | 1024;
        if (kb < 1 || kb > 6144) {
            resp["ok"] = false;
            resp["error"] = "kb must be between 1 and 6144";
        } else {
            size_t bytes = kb * 1024;
            uint32_t t0 = millis();
            uint8_t* buf = static_cast<uint8_t*>(ps_malloc(bytes));
            if (!buf) {
                resp["ok"] = false;
                resp["error"] = "ps_malloc_failed";
            } else {
                for (size_t i = 0; i < bytes; ++i) buf[i] = static_cast<uint8_t>((i * 131 + 17) & 0xFF);
                size_t errors = 0;
                for (size_t i = 0; i < bytes; ++i) {
                    if (buf[i] != static_cast<uint8_t>((i * 131 + 17) & 0xFF)) ++errors;
                }
                free(buf);
                resp["ok"] = (errors == 0);
                resp["kb"] = kb;
                resp["elapsed_ms"] = millis() - t0;
                resp["errors"] = errors;
            }
        }
    } else if (strcmp(cmd, "led") == 0) {
        const char* state = req["state"] | "on";
        if (strcmp(state, "on") == 0) { setLed(true); resp["ok"] = true; resp["led_on"] = true; }
        else if (strcmp(state, "off") == 0) { setLed(false); resp["ok"] = true; resp["led_on"] = false; }
        else if (strcmp(state, "blink") == 0) {
            int count = constrain(static_cast<int>(req["count"] | 3), 1, 20);
            bool prev = ledState;
            for (int i = 0; i < count; ++i) { setLed(true); delay(120); setLed(false); delay(120); }
            setLed(prev);
            resp["ok"] = true;
            resp["count"] = count;
        } else {
            resp["ok"] = false;
            resp["error"] = "unknown_led_state";
        }
    } else if (strcmp(cmd, "wifi_scan") == 0) {
        int maxResults = constrain(static_cast<int>(req["max_results"] | 15), 1, 30);
        WiFi.mode(apActive ? WIFI_AP_STA : WIFI_STA);
        delay(40);
        int found = WiFi.scanNetworks(false, true);
        if (found < 0) {
            resp["ok"] = false;
            resp["error"] = "wifi_scan_failed";
            resp["code"] = found;
        } else {
            int* order = static_cast<int*>(malloc(sizeof(int) * max(found, 1)));
            for (int i = 0; i < found; ++i) order[i] = i;
            for (int i = 0; i < found; ++i) {
                for (int j = i + 1; j < found; ++j) {
                    if (WiFi.RSSI(order[j]) > WiFi.RSSI(order[i])) {
                        int t = order[i]; order[i] = order[j]; order[j] = t;
                    }
                }
            }
            resp["ok"] = true;
            resp["total_found"] = found;
            JsonArray arr = resp["networks"].to<JsonArray>();
            int limit = min(found, maxResults);
            for (int k = 0; k < limit; ++k) {
                int idx = order[k];
                JsonObject item = arr.add<JsonObject>();
                item["ssid"] = WiFi.SSID(idx);
                item["rssi"] = WiFi.RSSI(idx);
                item["ch"] = WiFi.channel(idx);
                item["enc"] = static_cast<int>(WiFi.encryptionType(idx));
            }
            free(order);
            WiFi.scanDelete();
        }
    } else if (strcmp(cmd, "wifi_connect") == 0) {
        String ssid = req["ssid"] | "";
        String pass = req["password"] | "";
        if (ssid.length() == 0) {
            resp["ok"] = false;
            resp["error"] = "ssid_required";
        } else {
            cfgWifiSsid = ssid;
            cfgWifiPass = pass;
            saveStringPref("wifi_ssid", cfgWifiSsid);
            saveStringPref("wifi_pass", cfgWifiPass);
            lastWifiReason = 0;
            beginStaAttempt();

            uint32_t waitMs = constrain(static_cast<uint32_t>(req["wait_ms"] | 12000), 1000, 20000);
            uint32_t deadline = millis() + waitMs;
            while (WiFi.status() != WL_CONNECTED && millis() < deadline) {
                if (staAttemptDisconnects >= 3) break;
                delay(150);
            }
            serviceWifiAndMdns();
            resp["ok"] = true;
            populateWifiStatus(resp);
        }
    } else if (strcmp(cmd, "wifi_status") == 0) {
        resp["ok"] = true;
        populateWifiStatus(resp);
    } else if (strcmp(cmd, "wifi_forget") == 0) {
        cfgWifiSsid = "";
        cfgWifiPass = "";
        lastWifiReason = 0;
        staAttemptDisconnects = 0;
        saveStringPref("wifi_ssid", "");
        saveStringPref("wifi_pass", "");
        WiFi.disconnect(true, true);
        staConnecting = false;
        startFallbackAp();
        resp["ok"] = true;
        populateWifiStatus(resp);
    } else if (strcmp(cmd, "ble_status") == 0) {
        resp["ok"] = true;
        resp["out_mode"] = "ble";
        populateBleStatus(resp);
        populateSlots(resp);
    } else if (strcmp(cmd, "ble_clear_bonds") == 0) {
        if (NimBLEDevice::isInitialized()) {
            NimBLEDevice::deleteAllBonds();
            if (!bleConnected && !NimBLEDevice::getAdvertising()->isAdvertising()) {
                NimBLEDevice::startAdvertising();
            }
        }
        resp["ok"] = true;
        populateBleStatus(resp);
    } else if (strcmp(cmd, "set_slot") == 0) {
        int slot = req["slot"] | 0;
        if (slot < 1 || slot > MAX_BLE_SLOTS) {
            resp["ok"] = false;
            resp["error"] = "slot must be 1..15";
        } else {
            if (req["name"].is<const char*>()) {
                String n = req["name"] | "";
                if (n.length() > 0) {
                    cfgSlotNames[slot] = n;
                    String k = String("slot") + String(slot) + "_name";
                    saveStringPref(k.c_str(), n);
                }
            }
            bool changed = (static_cast<uint8_t>(slot) != cfgBleSlot);
            cfgBleSlot = static_cast<uint8_t>(slot);
            saveUCharPref("ble_slot", cfgBleSlot);
            resp["ok"] = true;
            resp["ble_slot"] = cfgBleSlot;
            resp["rebooting"] = changed;
            populateSlots(resp);
            if (changed) scheduleRestart();
        }
    } else if (strcmp(cmd, "rename_slot") == 0) {
        int slot = req["slot"] | 0;
        String name = req["name"] | "";
        if (slot < 1 || slot > MAX_BLE_SLOTS || name.length() == 0) {
            resp["ok"] = false;
            resp["error"] = "valid slot (1..15) and non-empty name required";
        } else {
            cfgSlotNames[slot] = name;
            String k = String("slot") + String(slot) + "_name";
            saveStringPref(k.c_str(), name);
            resp["ok"] = true;
            populateSlots(resp);
        }
    } else if (strcmp(cmd, "set_token") == 0) {
        cfgApiToken = req["token"] | "";
        saveStringPref("api_token", cfgApiToken);
        resp["ok"] = true;
        resp["token_required"] = cfgApiToken.length() > 0;
    } else if (strcmp(cmd, "set_monitor_url") == 0) {
        String rawUrl = req["url"] | "";
        String cleanUrl;
        if (!sanitizeMonitorUrl(rawUrl, cleanUrl)) {
            resp["ok"] = false;
            resp["error"] = "invalid_monitor_url";
        } else {
            cfgMonitorUrl = cleanUrl;
            bool persist = req["persist"].is<bool>() ? req["persist"].as<bool>() : true;
            if (persist) {
                saveStringPref("mon_url", cfgMonitorUrl);
            }
            resp["ok"] = true;
            resp["monitor_url"] = cfgMonitorUrl;
            resp["persisted"] = persist;
        }
    } else if (strcmp(cmd, "get_monitor_url") == 0) {
        bool wifiUp = (WiFi.status() == WL_CONNECTED);
        resp["ok"] = true;
        resp["monitor_url"] = cfgMonitorUrl;
        resp["mdns"] = MDNS_HOST;
        resp["wifi_connected"] = wifiUp;
        resp["wifi_ip"] = wifiUp ? WiFi.localIP().toString() : "";
        resp["ap_active"] = apActive;
        resp["ap_ip"] = apActive ? WiFi.softAPIP().toString() : "";
    } else if (strcmp(cmd, "keep_awake") == 0) {
        bool mutated = false;
        bool modeValid = true;
        if (req["mode"].is<const char*>()) {
            uint8_t parsedMode = KA_MODE_KEY_CTRL;
            if (!parseKeepAwakeMode(req["mode"].as<const char*>(), parsedMode)) {
                modeValid = false;
                resp["ok"] = false;
                resp["error"] = "invalid_keep_awake_mode";
            } else {
                keepAwakeMode = parsedMode;
                mutated = true;
            }
        }
        if (modeValid) {
            if (req["interval_sec"].is<int>() || req["interval_sec"].is<long>()) {
                keepAwakeIntervalSec = static_cast<uint16_t>(
                    constrain(req["interval_sec"].as<int32_t>(), 5, 300));
                mutated = true;
            }
            if (req["ttl_sec"].is<int>() || req["ttl_sec"].is<long>()) {
                keepAwakeTtlSec = static_cast<uint32_t>(
                    constrain(req["ttl_sec"].as<int32_t>(), 0, 86400));
                mutated = true;
            }
            if (req["jitter"].is<int>() || req["jitter"].is<long>()) {
                keepAwakeJitter = static_cast<uint16_t>(
                    constrain(req["jitter"].as<int32_t>(), 1, 256));
                mutated = true;
            }
            if (req["enabled"].is<bool>()) {
                bool en = req["enabled"].as<bool>();
                keepAwakeEnabled = en;
                if (en) {
                    keepAwakeStartMs = millis();
                    lastHidActivityMs = millis();
                } else {
                    keepAwakeStartMs = 0;
                }
                mutated = true;
            }
            if ((req["pulse_now"] | false) && bleConnected && bleEncrypted && currentMouseButtons == 0) {
                fireKeepAwakePulse();
            }
            bool persist = req["persist"].is<bool>() ? req["persist"].as<bool>() : mutated;
            if (persist) {
                saveKeepAwakePrefs();
            }
            resp["ok"] = true;
            resp["persisted"] = persist;
            resp["keep_awake_enabled"] = keepAwakeEnabled;
            resp["keep_awake_mode"] = keepAwakeModeToStr(keepAwakeMode);
            resp["keep_awake_interval_sec"] = keepAwakeIntervalSec;
            resp["keep_awake_ttl_sec"] = keepAwakeTtlSec;
            resp["keep_awake_jitter"] = keepAwakeJitter;
            resp["keep_awake_pulses"] = keepAwakePulseCount;
            uint32_t kaRemaining = 0;
            if (keepAwakeEnabled && keepAwakeTtlSec > 0) {
                uint32_t elapsedSec = (millis() - keepAwakeStartMs) / 1000UL;
                kaRemaining = (elapsedSec < keepAwakeTtlSec) ? (keepAwakeTtlSec - elapsedSec) : 0;
            }
            resp["keep_awake_remaining_sec"] = kaRemaining;
        }
    } else if (strcmp(cmd, "hid_config_set") == 0) {
        if (req["tap_wake_nudge"].is<bool>()) {
            cfgTapWakeNudge = req["tap_wake_nudge"].as<bool>();
        }
        if (req["tap_pre_delay_ms"].is<int>() || req["tap_pre_delay_ms"].is<long>()) {
            cfgTapPreDelayMs = static_cast<uint16_t>(
                constrain(req["tap_pre_delay_ms"].as<int32_t>(), 10, 500));
        }
        if (req["tap_hold_ms"].is<int>() || req["tap_hold_ms"].is<long>()) {
            cfgTapHoldMs = static_cast<uint16_t>(
                constrain(req["tap_hold_ms"].as<int32_t>(), 15, 500));
        }
        if (req["swipe_hold_end_ms"].is<int>() || req["swipe_hold_end_ms"].is<long>()) {
            cfgSwipeHoldEndMs = static_cast<uint16_t>(
                constrain(req["swipe_hold_end_ms"].as<int32_t>(), 0, 1000));
        }
        saveHidDefaultPrefs();
        resp["ok"] = true;
        resp["hid_tap_wake_nudge"] = cfgTapWakeNudge;
        resp["hid_tap_pre_delay_ms"] = cfgTapPreDelayMs;
        resp["hid_tap_hold_ms"] = cfgTapHoldMs;
        resp["hid_swipe_hold_end_ms"] = cfgSwipeHoldEndMs;
    } else if (strcmp(cmd, "hid_batch") == 0) {
        if (!req["steps"].is<JsonArrayConst>()) {
            resp["ok"] = false;
            resp["error"] = "steps array required";
        } else {
            int done = 0;
            bool allOk = true;
            String lastErr = "";
            for (JsonVariantConst step : req["steps"].as<JsonArrayConst>()) {
                const char* scmd = step["cmd"] | "";
                if (strcmp(scmd, "wait") == 0) {
                    int ms = constrain(static_cast<int>(step["ms"] | 100), 1, 5000);
                    delay(ms);
                    ++done;
                } else {
                    JsonDocument tmp;
                    JsonObject obj = tmp.to<JsonObject>();
                    if (!executeHidSingle(step, obj)) {
                        allOk = false;
                        lastErr = obj["error"] | "step_failed";
                        break;
                    }
                    ++done;
                }
            }
            resp["ok"] = allOk;
            resp["steps_done"] = done;
            if (!allOk) resp["error"] = lastErr;
        }
    } else if (
        strcmp(cmd, "mouse_goto") == 0 || strcmp(cmd, "tap") == 0 ||
        strcmp(cmd, "long_press") == 0 || strcmp(cmd, "swipe") == 0 ||
        strcmp(cmd, "mouse_move") == 0 || strcmp(cmd, "mouse_click") == 0 ||
        strcmp(cmd, "mouse_down") == 0 || strcmp(cmd, "mouse_up") == 0 ||
        strcmp(cmd, "mouse_drag") == 0 || strcmp(cmd, "key_tap") == 0 ||
        strcmp(cmd, "key_text") == 0
    ) {
        JsonObject obj = resp.as<JsonObject>();
        executeHidSingle(req.as<JsonVariantConst>(), obj);
    } else {
        resp["ok"] = false;
        resp["error"] = "unknown_cmd";
    }

    String out;
    serializeJson(resp, out);
    return out;
}

static String processCommandJsonText(const String& line) {
    JsonDocument req;
    DeserializationError err = deserializeJson(req, line);
    if (err) {
        JsonDocument resp;
        resp["ok"] = false;
        resp["error"] = String("invalid_json: ") + err.c_str();
        String out;
        serializeJson(resp, out);
        return out;
    }
    return processCommandDoc(req);
}

static void sendCorsHeaders() {
    httpServer.sendHeader("Access-Control-Allow-Origin", "*");
    httpServer.sendHeader("Access-Control-Allow-Methods", "GET,POST,OPTIONS");
    httpServer.sendHeader("Access-Control-Allow-Headers", "Content-Type,X-API-Token,Authorization");
}

static bool checkHttpAuth() {
    if (cfgApiToken.length() == 0) return true;
    String tok = httpServer.header("X-API-Token");
    if (tok == cfgApiToken) return true;
    String auth = httpServer.header("Authorization");
    if (auth == ("Bearer " + cfgApiToken)) return true;
    sendCorsHeaders();
    httpServer.send(401, "application/json", "{\"ok\":false,\"error\":\"unauthorized\"}");
    return false;
}

static void sendHttpJson(int code, const String& jsonStr) {
    sendCorsHeaders();
    httpServer.send(code, "application/json", jsonStr);
}

static void sendMonitorRedirect(const String& suffix, int statusCode = 302) {
    sendCorsHeaders();
    if (cfgMonitorUrl.length() == 0) {
        httpServer.send(503, "application/json", "{\"ok\":false,\"error\":\"monitor_url_not_configured\"}");
        return;
    }
    String target = cfgMonitorUrl + suffix;
    if (httpServer.hasArg("token") && httpServer.arg("token").length() > 0) {
        target += (target.indexOf('?') >= 0 ? "&token=" : "?token=") + httpServer.arg("token");
    }
    httpServer.sendHeader("Location", target);
    httpServer.sendHeader("Cache-Control", "no-store");
    httpServer.send(statusCode, "text/plain", "");
}

static void handleHttpCmdWithFixedOp(const char* fixedCmd) {
    if (!checkHttpAuth()) return;
    JsonDocument doc;
    if (httpServer.hasArg("plain") && httpServer.arg("plain").length() > 0) {
        DeserializationError err = deserializeJson(doc, httpServer.arg("plain"));
        if (err) {
            sendHttpJson(400, "{\"ok\":false,\"error\":\"invalid_json\"}");
            return;
        }
    }
    doc["cmd"] = fixedCmd;
    sendHttpJson(200, processCommandDoc(doc));
}

static void initHttpServer() {
    static const char* authHeaders[] = {"X-API-Token", "Authorization"};
    httpServer.collectHeaders(authHeaders, 2);

    httpServer.on("/", HTTP_GET, []() {
        httpServer.send_P(200, "text/html; charset=utf-8", WEB_UI_HTML);
    });
    httpServer.on("/api/status", HTTP_GET, []() {
        if (!checkHttpAuth()) return;
        JsonDocument doc;
        doc["cmd"] = "info";
        sendHttpJson(200, processCommandDoc(doc));
    });
    httpServer.on("/api/wifi/scan", HTTP_GET, []() {
        if (!checkHttpAuth()) return;
        JsonDocument doc;
        doc["cmd"] = "wifi_scan";
        sendHttpJson(200, processCommandDoc(doc));
    });
    httpServer.on("/api/wifi/connect", HTTP_POST, []() { handleHttpCmdWithFixedOp("wifi_connect"); });
    httpServer.on("/api/wifi/forget", HTTP_POST, []() { handleHttpCmdWithFixedOp("wifi_forget"); });
    httpServer.on("/api/ble/slot", HTTP_POST, []() { handleHttpCmdWithFixedOp("set_slot"); });
    httpServer.on("/api/ble/rename", HTTP_POST, []() { handleHttpCmdWithFixedOp("rename_slot"); });
    httpServer.on("/api/ble/clear_bonds", HTTP_POST, []() { handleHttpCmdWithFixedOp("ble_clear_bonds"); });
    httpServer.on("/api/hid/mouse/move", HTTP_POST, []() { handleHttpCmdWithFixedOp("mouse_move"); });
    httpServer.on("/api/hid/mouse/goto", HTTP_POST, []() { handleHttpCmdWithFixedOp("mouse_goto"); });
    httpServer.on("/api/hid/tap", HTTP_POST, []() { handleHttpCmdWithFixedOp("tap"); });
    httpServer.on("/api/hid/long_press", HTTP_POST, []() { handleHttpCmdWithFixedOp("long_press"); });
    httpServer.on("/api/hid/swipe", HTTP_POST, []() { handleHttpCmdWithFixedOp("swipe"); });
    httpServer.on("/api/hid/mouse/click", HTTP_POST, []() { handleHttpCmdWithFixedOp("mouse_click"); });
    httpServer.on("/api/hid/mouse/drag", HTTP_POST, []() { handleHttpCmdWithFixedOp("mouse_drag"); });
    httpServer.on("/api/hid/key/text", HTTP_POST, []() { handleHttpCmdWithFixedOp("key_text"); });
    httpServer.on("/api/hid/key/tap", HTTP_POST, []() { handleHttpCmdWithFixedOp("key_tap"); });
    httpServer.on("/api/hid/batch", HTTP_POST, []() { handleHttpCmdWithFixedOp("hid_batch"); });
    httpServer.on("/api/keep_awake", HTTP_POST, []() { handleHttpCmdWithFixedOp("keep_awake"); });
    httpServer.on("/api/hid/config", HTTP_POST, []() { handleHttpCmdWithFixedOp("hid_config_set"); });
    httpServer.on("/api/monitor_url", HTTP_GET, []() {
        if (!checkHttpAuth()) return;
        JsonDocument doc;
        doc["cmd"] = "get_monitor_url";
        sendHttpJson(200, processCommandDoc(doc));
    });
    httpServer.on("/api/monitor_url/raw", HTTP_GET, []() {
        if (!checkHttpAuth()) return;
        sendCorsHeaders();
        if (cfgMonitorUrl.length() == 0) {
            httpServer.send(503, "text/plain; charset=utf-8", "");
            return;
        }
        httpServer.send(200, "text/plain; charset=utf-8", cfgMonitorUrl);
    });
    httpServer.on("/api/monitor_url", HTTP_POST, []() { handleHttpCmdWithFixedOp("set_monitor_url"); });
    httpServer.on("/clip/active", HTTP_GET, []() {
        sendMonitorRedirect("/api/slots/active/raw", 302);
    });
    httpServer.on("/clip/board", HTTP_GET, []() {
        sendMonitorRedirect("/clipboard", 302);
    });
    httpServer.on("/clip/push", HTTP_POST, []() {
        sendMonitorRedirect("/api/slots/2", 307);
    });
    httpServer.on("/api/cmd", HTTP_POST, []() {
        if (!checkHttpAuth()) return;
        if (!httpServer.hasArg("plain")) {
            sendHttpJson(400, "{\"ok\":false,\"error\":\"empty_body\"}");
            return;
        }
        sendHttpJson(200, processCommandJsonText(httpServer.arg("plain")));
    });
    httpServer.onNotFound([]() {
        if (httpServer.method() == HTTP_OPTIONS) {
            sendCorsHeaders();
            httpServer.send(204);
            return;
        }
        if (httpServer.method() == HTTP_GET) {
            String uri = httpServer.uri();
            if (uri.startsWith("/clip/")) {
                String rest = uri.substring(6);
                if (rest.length() > 0 && rest.length() <= 2) {
                    bool allDigits = true;
                    for (size_t i = 0; i < rest.length(); ++i) {
                        if (!isDigit(rest.charAt(i))) {
                            allDigits = false;
                            break;
                        }
                    }
                    if (allDigits) {
                        int slotId = rest.toInt();
                        if (slotId >= 1 && slotId <= 10) {
                            sendMonitorRedirect(String("/api/slots/") + String(slotId) + "/raw", 302);
                            return;
                        }
                    }
                }
            }
        }
        sendHttpJson(404, "{\"ok\":false,\"error\":\"not_found\"}");
    });
    httpServer.begin();
}

static void serviceBootButton() {
    uint32_t now = millis();
    if (now < 1500) {
        bootLastSample = false;
        bootStablePressed = false;
        return;
    }

    bool sample = (digitalRead(BOOT_BUTTON_PIN) == LOW);
    if (sample != bootLastSample) {
        bootLastSample = sample;
        bootDebounceMs = now;
    }

    if ((now - bootDebounceMs) >= 40 && sample != bootStablePressed) {
        bootStablePressed = sample;
        if (bootStablePressed) {
            bootPressStartMs = now;
            bootLongHandled = false;
        } else if (!bootLongHandled) {
            uint32_t heldMs = now - bootPressStartMs;
            if (heldMs <= 1500) {
                if (!bootPendingActive) {
                    bootPendingActive = true;
                    bootPendingSlot = cfgBleSlot;
                }
                bootPendingSlot = static_cast<uint8_t>((bootPendingSlot % MAX_BLE_SLOTS) + 1);
                bootLastTapMs = now;
                setLed(true);
                delay(45);
                setLed(false);
            }
        }
    }

    if (bootStablePressed && !bootLongHandled && (now - bootPressStartMs >= 4000)) {
        bootLongHandled = true;
        bootPendingActive = false;
        if (NimBLEDevice::isInitialized()) {
            NimBLEDevice::deleteAllBonds();
            if (!bleConnected && !NimBLEDevice::getAdvertising()->isAdvertising()) {
                NimBLEDevice::startAdvertising();
            }
        }
        for (int i = 0; i < 5; ++i) {
            setLed(true);
            delay(60);
            setLed(false);
            delay(60);
        }
    }

    if (!bootStablePressed && bootPendingActive && (now - bootLastTapMs >= 1200)) {
        bootPendingActive = false;
        if (bootPendingSlot != cfgBleSlot) {
            cfgBleSlot = bootPendingSlot;
            saveUCharPref("ble_slot", cfgBleSlot);
            setLed(true);
            delay(140);
            setLed(false);
            scheduleRestart();
        }
    }
}

void setup() {
    pinMode(LED_BUILTIN, OUTPUT);
    pinMode(BOOT_BUTTON_PIN, INPUT_PULLUP);
    setLed(false);

    esp_efuse_mac_get_default(baseEfuseMac);
    bleRxMutex = xSemaphoreCreateMutex();
    loadConfig();
    lastHidActivityMs = millis();

    Serial.begin(115200);
    initBleStack();
    startWifiOnBoot();
    initHttpServer();

    blinkSlotCode(cfgBleSlot);
}

void loop() {
    httpServer.handleClient();
    serviceWifiAndMdns();
    serviceBootButton();
    tickKeepAwake();

    // Always-on BLE advertising watchdog
    if (!bleConnected && (millis() - lastBleWatchdogMs > 5000)) {
        lastBleWatchdogMs = millis();
        if (NimBLEDevice::isInitialized() && !NimBLEDevice::getAdvertising()->isAdvertising()) {
            NimBLEDevice::startAdvertising();
        }
    }

    // Native USB-Serial/JTAG JSON-line command handler
    static String serialLine;
    while (Serial.available() > 0) {
        char c = static_cast<char>(Serial.read());
        if (c == '\r') continue;
        if (c == '\n') {
            serialLine.trim();
            if (serialLine.length() > 0) {
                String resp = processCommandJsonText(serialLine);
                Serial.println(resp);
                serialLine = "";
            }
        } else if (serialLine.length() < 2048) {
            serialLine += c;
        }
    }

    // Drain BLE GATT RX queued commands on loop() thread
    std::vector<String> pendingBle;
    if (xSemaphoreTake(bleRxMutex, 0) == pdTRUE) {
        if (!bleCmdQueue.empty()) {
            pendingBle.swap(bleCmdQueue);
        }
        xSemaphoreGive(bleRxMutex);
    }
    for (const String& cmdLine : pendingBle) {
        String resp = processCommandJsonText(cmdLine);
        sendBleNotifyJson(resp);
    }

    if (pendingRestart && static_cast<int32_t>(millis() - restartAtMs) >= 0) {
        Serial.flush();
        delay(50);
        ESP.restart();
    }

    delay(2);
}
