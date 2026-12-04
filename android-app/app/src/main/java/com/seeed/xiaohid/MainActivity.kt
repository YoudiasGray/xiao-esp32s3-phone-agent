package com.seeed.xiaohid

import android.Manifest
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.text.method.ScrollingMovementMethod
import android.view.View
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import com.google.android.material.tabs.TabLayout
import com.seeed.xiaohid.databinding.ActivityMainBinding
import org.json.JSONArray
import org.json.JSONObject

class MainActivity : AppCompatActivity(), BleConfigClient.Listener {

    private lateinit var binding: ActivityMainBinding
    private lateinit var bleClient: BleConfigClient
    private val httpClient = HttpApiClient()
    private var latestWifiIp: String = ""

    private val permLauncher = registerForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) { grants ->
        if (grants.values.all { it }) {
            bleClient.startScan()
        } else {
            appendLog("缺少蓝牙/定位权限，无法扫描 BLE 设备")
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        binding = ActivityMainBinding.inflate(layoutInflater)
        setContentView(binding.root)

        binding.tvLog.movementMethod = ScrollingMovementMethod()
        val versionBanner = "v${BuildConfig.VERSION_NAME} (Build #${BuildConfig.VERSION_CODE}) · 编译: ${BuildConfig.BUILD_TIME} · ${BuildConfig.BUILD_TAG}"
        binding.tvAppVersion.text = versionBanner
        binding.tvLog.text = "App $versionBanner"
        bleClient = BleConfigClient(this, this)

        setupTabs()
        setupActions()
    }

    override fun onDestroy() {
        bleClient.disconnect()
        super.onDestroy()
    }

    private fun setupTabs() {
        binding.tabLayout.addOnTabSelectedListener(object : TabLayout.OnTabSelectedListener {
            override fun onTabSelected(tab: TabLayout.Tab) {
                binding.tabDevice.visibility = if (tab.position == 0) View.VISIBLE else View.GONE
                binding.tabWifi.visibility = if (tab.position == 1) View.VISIBLE else View.GONE
                binding.tabHid.visibility = if (tab.position == 2) View.VISIBLE else View.GONE
            }

            override fun onTabUnselected(tab: TabLayout.Tab) {}
            override fun onTabReselected(tab: TabLayout.Tab) {}
        })
    }

    private fun setupActions() {
        binding.btnBleScan.setOnClickListener { ensurePermissionsAndScan() }
        binding.btnBleDisconnect.setOnClickListener { bleClient.disconnect() }
        binding.btnRefreshStatus.setOnClickListener { sendCommand(JSONObject().put("cmd", "config_get")) }
        binding.btnBlinkLed.setOnClickListener {
            sendCommand(JSONObject().put("cmd", "led").put("state", "blink").put("count", 3))
        }

        binding.btnClearBonds.setOnClickListener {
            sendCommand(JSONObject().put("cmd", "ble_clear_bonds"))
        }

        binding.btnWifiScan.setOnClickListener {
            sendCommand(JSONObject().put("cmd", "wifi_scan").put("max_results", 15))
        }
        binding.btnWifiStatus.setOnClickListener {
            sendCommand(JSONObject().put("cmd", "wifi_status"))
        }
        binding.btnWifiForget.setOnClickListener {
            sendCommand(JSONObject().put("cmd", "wifi_forget"))
        }
        binding.btnWifiConnect.setOnClickListener {
            val ssid = binding.etWifiSsid.text.toString().trim()
            val pass = binding.etWifiPass.text.toString()
            if (ssid.isEmpty()) {
                Toast.makeText(this, "请先填写或点选 Wi-Fi SSID", Toast.LENGTH_SHORT).show()
                return@setOnClickListener
            }
            sendCommand(
                JSONObject()
                    .put("cmd", "wifi_connect")
                    .put("ssid", ssid)
                    .put("password", pass)
                    .put("wait_ms", 9000)
            )
        }
        binding.btnCopyIp.setOnClickListener {
            val ip = latestWifiIp.ifBlank { binding.etHttpHost.text.toString().trim() }
            if (ip.isBlank()) {
                Toast.makeText(this, "暂无可复制的 IP", Toast.LENGTH_SHORT).show()
                return@setOnClickListener
            }
            val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
            cm.setPrimaryClip(ClipData.newPlainText("xiao_ip", ip))
            Toast.makeText(this, "已复制: $ip", Toast.LENGTH_SHORT).show()
        }
        binding.btnOpenWeb.setOnClickListener {
            val host = latestWifiIp.ifBlank { binding.etHttpHost.text.toString().trim() }
            if (host.isBlank()) {
                Toast.makeText(this, "请先配网获取局域网 IP", Toast.LENGTH_SHORT).show()
                return@setOnClickListener
            }
            val url = if (host.startsWith("http")) host else "http://$host/"
            startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
        }

        binding.touchpadView.onMoveDelta = { dx, dy ->
            sendCommand(JSONObject().put("cmd", "mouse_move").put("dx", dx).put("dy", dy), quiet = true)
        }
        binding.touchpadView.onTapClick = {
            sendCommand(JSONObject().put("cmd", "mouse_click").put("button", "left"))
        }
        binding.btnLeftClick.setOnClickListener {
            sendCommand(JSONObject().put("cmd", "mouse_click").put("button", "left"))
        }
        binding.btnRightClick.setOnClickListener {
            sendCommand(JSONObject().put("cmd", "mouse_click").put("button", "right"))
        }
        binding.btnSwipeUp.setOnClickListener {
            sendCommand(JSONObject().put("cmd", "mouse_drag").put("dx", 0).put("dy", -200).put("steps", 12))
        }
        binding.btnSwipeDown.setOnClickListener {
            sendCommand(JSONObject().put("cmd", "mouse_drag").put("dx", 0).put("dy", 200).put("steps", 12))
        }
        binding.btnSendText.setOnClickListener {
            val t = binding.etHidText.text.toString()
            if (t.isNotEmpty()) {
                sendCommand(JSONObject().put("cmd", "key_text").put("text", t))
            }
        }
        binding.btnKeyEnter.setOnClickListener { sendCommand(JSONObject().put("cmd", "key_tap").put("key", "ENTER")) }
        binding.btnKeyBs.setOnClickListener { sendCommand(JSONObject().put("cmd", "key_tap").put("key", "BACKSPACE")) }
        binding.btnKeyEsc.setOnClickListener { sendCommand(JSONObject().put("cmd", "key_tap").put("key", "ESC")) }
        binding.btnKeyHome.setOnClickListener { sendCommand(JSONObject().put("cmd", "key_tap").put("key", "HOME")) }
    }

    private fun ensurePermissionsAndScan() {
        val perms = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            arrayOf(Manifest.permission.BLUETOOTH_SCAN, Manifest.permission.BLUETOOTH_CONNECT)
        } else {
            arrayOf(Manifest.permission.ACCESS_FINE_LOCATION)
        }
        val missing = perms.filter {
            ContextCompat.checkSelfPermission(this, it) != PackageManager.PERMISSION_GRANTED
        }
        if (missing.isEmpty()) {
            bleClient.startScan()
        } else {
            permLauncher.launch(missing.toTypedArray())
        }
    }

    private fun sendCommand(payload: JSONObject, quiet: Boolean = false) {
        val preferHttp = binding.cbPreferHttp.isChecked
        val host = binding.etHttpHost.text.toString().trim()
        val useHttp = (preferHttp && host.isNotEmpty()) || (!bleClient.isConnected() && host.isNotEmpty())
        if (!useHttp && bleClient.isConnected()) {
            if (!quiet) appendLog("BLE -> $payload")
            bleClient.sendCommand(payload)
            return
        }
        if (host.isNotEmpty()) {
            if (!quiet) appendLog("HTTP($host) -> $payload")
            httpClient.sendCommand(host, "", payload) { result ->
                result.onSuccess { onJsonResponse(it) }
                result.onFailure { appendLog("HTTP 失败: ${it.message}") }
            }
            return
        }
        val tip = "请先在「设备与切换」页点击并连上 XIAO-HID-S1（等待右上角变成绿色 BLE 已连）"
        appendLog(tip)
        if (!quiet) Toast.makeText(this, tip, Toast.LENGTH_SHORT).show()
    }

    override fun onScanResultUpdated(devices: List<ScannedXiaoDevice>) {
        binding.bleDeviceList.removeAllViews()
        for (item in devices) {
            val btn = Button(this).apply {
                text = "${item.name}  (${item.address})  ${item.rssi} dBm"
                setOnClickListener {
                    binding.tvConnBadge.text = "BLE 连接中..."
                    binding.tvConnBadge.setTextColor(Color.parseColor("#F59E0B"))
                    bleClient.connect(item.device)
                }
            }
            binding.bleDeviceList.addView(btn)
        }
    }

    override fun onConnectionStateChanged(connected: Boolean, deviceName: String?, message: String) {
        appendLog(message)
        binding.tvConnBadge.text = if (connected) "BLE: ${deviceName ?: "已连"}" else "BLE 未连"
        binding.tvConnBadge.setTextColor(Color.parseColor(if (connected) "#22C55E" else "#38BDF8"))
        if (connected) {
            sendCommand(JSONObject().put("cmd", "config_get"))
        }
    }

    override fun onJsonResponse(json: JSONObject) {
        val cmd = json.optString("cmd")
        if (cmd != "mouse_move") {
            appendLog("<- $json")
        }
        when (cmd) {
            "info", "config_get" -> renderConfigStatus(json)
            "wifi_scan" -> renderWifiScan(json.optJSONArray("networks"))
            "wifi_connect", "wifi_status", "wifi_forget" -> renderWifiStatus(json)
            "rename_slot" -> renderSlots(json.optJSONArray("slots"))
            "set_mode", "set_slot" -> {
                if (json.optBoolean("rebooting", false)) {
                    appendLog("设备正在切换配置并重启，约 3~4 秒后可重新扫描或刷新状态...")
                }
            }
        }
    }

    private fun renderConfigStatus(json: JSONObject) {
        val fw = json.optString("fw", "-")
        val slot = json.optInt("ble_slot", 1)
        val bleName = json.optString("ble_name", "-")
        val blePeer = json.optString("ble_peer", "")
        val temp = json.optDouble("temp_c", 0.0)
        val psramKb = json.optLong("psram_free", 0) / 1024
        binding.tvStatusSummary.text = buildString {
            append("App: v${BuildConfig.VERSION_NAME} (${BuildConfig.BUILD_TAG}) | 固件: $fw\n")
            append("激活槽位: Slot $slot ($bleName) | BLE 对端: ${blePeer.ifBlank { "无/等待配对" }} | 绑定数: ${json.optInt("ble_bonds", 0)}\n")
            append("温度: $temp °C | 可用 PSRAM: $psramKb KB")
        }
        renderWifiStatus(json)
        renderSlots(json.optJSONArray("slots"))
    }

    private fun renderWifiStatus(json: JSONObject) {
        val connected = json.optBoolean("wifi_connected", false)
        val ssid = json.optString("wifi_ssid", "")
        val ip = json.optString("wifi_ip", "")
        val rssi = json.optInt("wifi_rssi", 0)
        val apActive = json.optBoolean("ap_active", false)
        val apIp = json.optString("ap_ip", "")
        val mdns = json.optString("mdns", "xiao-hid")
        val reasonText = json.optString("wifi_last_reason_text", "")
        if (ip.isNotBlank()) {
            latestWifiIp = ip
            binding.etHttpHost.setText(ip)
        }
        binding.tvWifiInfo.text = buildString {
            if (connected) {
                append("已连接 Wi-Fi: $ssid ($rssi dBm)\n局域网 IP: $ip")
            } else {
                append("路由器 Wi-Fi: 未连接")
                if (reasonText.isNotBlank()) append(" ($reasonText)")
                append("\n")
            }
            if (!connected && apActive) append("热点兜底: XIAO-S3-Setup ($apIp)")
            append("\nmDNS 地址: http://$mdns.local")
        }
    }

    private fun renderWifiScan(arr: JSONArray?) {
        binding.wifiApList.removeAllViews()
        if (arr == null) return
        for (i in 0 until arr.length()) {
            val obj = arr.getJSONObject(i)
            val ssid = obj.optString("ssid", "")
            val rssi = obj.optInt("rssi", 0)
            val ch = obj.optInt("ch", 0)
            val btn = Button(this).apply {
                text = "${ssid.ifBlank { "<隐藏网络>" }}  |  CH$ch  |  $rssi dBm"
                setOnClickListener { binding.etWifiSsid.setText(ssid) }
            }
            binding.wifiApList.addView(btn)
        }
    }

    private fun renderSlots(arr: JSONArray?) {
        binding.slotContainer.removeAllViews()
        if (arr == null) return
        for (i in 0 until arr.length()) {
            val s = arr.getJSONObject(i)
            val slotNum = s.optInt("slot")
            val active = s.optBoolean("active")
            val bleName = s.optString("ble_name")
            val bleAddr = s.optString("ble_addr")
            val name = s.optString("name")

            val card = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                setBackgroundColor(Color.parseColor(if (active) "#14532D" else "#1E293B"))
                setPadding(24, 18, 24, 18)
                val lp = LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT
                )
                lp.topMargin = 14
                layoutParams = lp
            }
            val title = TextView(this).apply {
                text = "Slot $slotNum ($bleName | $bleAddr)" + if (active) "  [当前激活]" else ""
                setTextColor(Color.parseColor(if (active) "#4ADE80" else "#F8FAFC"))
                textSize = 13f
            }
            val et = EditText(this).apply {
                setText(name)
                setTextColor(Color.WHITE)
                hint = "输入备注名"
                setHintTextColor(Color.GRAY)
            }
            val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
            val btnRename = Button(this).apply {
                text = "保存备注"
                setOnClickListener {
                    sendCommand(
                        JSONObject().put("cmd", "rename_slot")
                            .put("slot", slotNum)
                            .put("name", et.text.toString().trim())
                    )
                }
            }
            val btnSwitch = Button(this).apply {
                text = if (active) "已激活" else "切换到 Slot $slotNum"
                isEnabled = !active
                setOnClickListener {
                    sendCommand(
                        JSONObject().put("cmd", "set_slot")
                            .put("slot", slotNum)
                            .put("name", et.text.toString().trim())
                    )
                }
            }
            row.addView(btnRename)
            row.addView(btnSwitch)
            card.addView(title)
            card.addView(et)
            card.addView(row)
            binding.slotContainer.addView(card)
        }
    }

    override fun onLog(message: String) {
        appendLog(message)
    }

    private fun appendLog(msg: String) {
        val current = binding.tvLog.text.toString()
        val updated = (current + "\n" + msg).takeLast(3500)
        binding.tvLog.text = updated
        val scrollAmount = (binding.tvLog.layout?.getLineTop(binding.tvLog.lineCount) ?: 0) - binding.tvLog.height
        if (scrollAmount > 0) binding.tvLog.scrollTo(0, scrollAmount)
    }
}
