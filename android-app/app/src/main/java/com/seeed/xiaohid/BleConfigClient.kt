package com.seeed.xiaohid

import android.annotation.SuppressLint
import android.bluetooth.*
import android.bluetooth.le.BluetoothLeScanner
import android.bluetooth.le.ScanCallback
import android.bluetooth.le.ScanResult
import android.bluetooth.le.ScanSettings
import android.content.Context
import android.os.Build
import android.os.Handler
import android.os.Looper
import org.json.JSONObject
import java.nio.charset.StandardCharsets
import java.util.UUID
import java.util.concurrent.ConcurrentLinkedQueue

data class ScannedXiaoDevice(
    val name: String,
    val address: String,
    val rssi: Int,
    val device: BluetoothDevice
)

@SuppressLint("MissingPermission")
class BleConfigClient(
    private val context: Context,
    private val listener: Listener
) {
    interface Listener {
        fun onScanResultUpdated(devices: List<ScannedXiaoDevice>)
        fun onConnectionStateChanged(connected: Boolean, deviceName: String?, message: String)
        fun onJsonResponse(json: JSONObject)
        fun onLog(message: String)
    }

    companion object {
        val SVC_UUID: UUID = UUID.fromString("6e400001-b5a3-f393-e0a9-e50e24dcca9e")
        val RX_UUID: UUID = UUID.fromString("6e400002-b5a3-f393-e0a9-e50e24dcca9e")
        val TX_UUID: UUID = UUID.fromString("6e400003-b5a3-f393-e0a9-e50e24dcca9e")
        val CCCD_UUID: UUID = UUID.fromString("00002902-0000-1000-8000-00805f9b34fb")
    }

    private val mainHandler = Handler(Looper.getMainLooper())
    private val btManager = context.getSystemService(Context.BLUETOOTH_SERVICE) as BluetoothManager
    private val adapter: BluetoothAdapter? get() = btManager.adapter
    private var scanner: BluetoothLeScanner? = null
    private var scanning = false

    private val foundMap = LinkedHashMap<String, ScannedXiaoDevice>()
    private var gatt: BluetoothGatt? = null
    private var rxChar: BluetoothGattCharacteristic? = null
    private var txChar: BluetoothGattCharacteristic? = null
    private var negotiatedMtu = 23
    private var ready = false

    private val rxAccum = StringBuilder()
    private val writeQueue = ConcurrentLinkedQueue<ByteArray>()
    private var writing = false

    private val scanCallback = object : ScanCallback() {
        override fun onScanResult(callbackType: Int, result: ScanResult) {
            val dev = result.device ?: return
            val name = result.scanRecord?.deviceName ?: dev.name ?: ""
            val uuids = result.scanRecord?.serviceUuids?.map { it.uuid } ?: emptyList()
            if (!name.contains("XIAO", ignoreCase = true) && !uuids.contains(SVC_UUID)) {
                return
            }
            val displayName = name.ifBlank { "XIAO-BLE" }
            foundMap[dev.address] = ScannedXiaoDevice(displayName, dev.address, result.rssi, dev)
            val list = foundMap.values.sortedByDescending { it.rssi }
            mainHandler.post { listener.onScanResultUpdated(list) }
        }

        override fun onScanFailed(errorCode: Int) {
            scanning = false
            mainHandler.post { listener.onLog("BLE 扫描失败: code=$errorCode") }
        }
    }

    fun isConnected(): Boolean = ready && gatt != null

    fun startScan(durationMs: Long = 8000) {
        val adp = adapter
        if (adp == null || !adp.isEnabled) {
            listener.onLog("手机蓝牙未开启")
            return
        }
        stopScan()
        foundMap.clear()
        adp.bondedDevices?.forEach { dev ->
            val bName = dev.name ?: ""
            if (bName.contains("XIAO", ignoreCase = true)) {
                foundMap[dev.address] = ScannedXiaoDevice("$bName (已配对)", dev.address, -30, dev)
            }
        }
        listener.onScanResultUpdated(foundMap.values.toList())
        scanner = adp.bluetoothLeScanner
        val settings = ScanSettings.Builder()
            .setScanMode(ScanSettings.SCAN_MODE_LOW_LATENCY)
            .build()
        scanning = true
        scanner?.startScan(null, settings, scanCallback)
        listener.onLog("开始扫描 XIAO-HID BLE 设备...")
        mainHandler.postDelayed({ stopScan() }, durationMs)
    }

    fun stopScan() {
        if (!scanning) return
        scanning = false
        try {
            scanner?.stopScan(scanCallback)
        } catch (_: Exception) {
        }
    }

    private fun closeGattSilently() {
        ready = false
        rxChar = null
        txChar = null
        writeQueue.clear()
        writing = false
        try {
            gatt?.disconnect()
            gatt?.close()
        } catch (_: Exception) {
        }
        gatt = null
    }

    fun connect(device: BluetoothDevice) {
        stopScan()
        closeGattSilently()
        rxAccum.clear()
        negotiatedMtu = 23
        listener.onLog("正在发起 BLE 连接: ${device.name ?: device.address}...")
        gatt = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            device.connectGatt(context, false, gattCallback, BluetoothDevice.TRANSPORT_LE)
        } else {
            device.connectGatt(context, false, gattCallback)
        }
    }

    fun disconnect() {
        closeGattSilently()
        mainHandler.post {
            listener.onConnectionStateChanged(false, null, "BLE 已断开")
        }
    }

    fun sendCommand(cmd: JSONObject): Boolean {
        val g = gatt ?: return false
        val ch = rxChar ?: return false
        if (!ready) return false
        val bytes = (cmd.toString() + "\n").toByteArray(StandardCharsets.UTF_8)
        val chunkSize = maxOf(20, minOf(negotiatedMtu - 3, 180))
        var offset = 0
        while (offset < bytes.size) {
            val end = minOf(bytes.size, offset + chunkSize)
            writeQueue.add(bytes.copyOfRange(offset, end))
            offset = end
        }
        drainWriteQueue(g, ch)
        return true
    }

    @Synchronized
    private fun drainWriteQueue(g: BluetoothGatt, ch: BluetoothGattCharacteristic) {
        if (writing) return
        val next = writeQueue.poll() ?: return
        writing = true
        var ok = writeWithType(g, ch, next, BluetoothGattCharacteristic.WRITE_TYPE_NO_RESPONSE)
        if (!ok) {
            ok = writeWithType(g, ch, next, BluetoothGattCharacteristic.WRITE_TYPE_DEFAULT)
        }
        if (!ok) {
            writing = false
            mainHandler.post { listener.onLog("BLE 写入特征失败") }
        }
    }

    private fun writeWithType(
        g: BluetoothGatt,
        ch: BluetoothGattCharacteristic,
        data: ByteArray,
        writeType: Int
    ): Boolean {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            g.writeCharacteristic(ch, data, writeType) == BluetoothStatusCodes.SUCCESS
        } else {
            @Suppress("DEPRECATION")
            ch.writeType = writeType
            @Suppress("DEPRECATION")
            ch.value = data
            @Suppress("DEPRECATION")
            g.writeCharacteristic(ch)
        }
    }

    private val gattCallback = object : BluetoothGattCallback() {
        override fun onConnectionStateChange(g: BluetoothGatt, status: Int, newState: Int) {
            if (newState == BluetoothProfile.STATE_CONNECTED) {
                mainHandler.post { listener.onLog("GATT 已连上 (status=$status)，正在发现服务...") }
                mainHandler.postDelayed({
                    if (gatt === g) {
                        g.discoverServices()
                    }
                }, 250)
            } else if (newState == BluetoothProfile.STATE_DISCONNECTED) {
                ready = false
                rxChar = null
                txChar = null
                try { g.close() } catch (_: Exception) {}
                if (gatt === g) gatt = null
                mainHandler.post {
                    listener.onConnectionStateChanged(false, null, "BLE 连接断开 (status=$status)")
                }
            }
        }

        override fun onMtuChanged(g: BluetoothGatt, mtu: Int, status: Int) {
            if (status == BluetoothGatt.GATT_SUCCESS) {
                negotiatedMtu = mtu
                mainHandler.post { listener.onLog("MTU 协商成功: $mtu") }
            } else {
                mainHandler.post { listener.onLog("MTU 协商跳过 (status=$status, mtu=$negotiatedMtu)") }
            }
        }

        override fun onServicesDiscovered(g: BluetoothGatt, status: Int) {
            if (status != BluetoothGatt.GATT_SUCCESS) {
                mainHandler.post { listener.onLog("服务发现失败: status=$status") }
                return
            }
            val svc = g.getService(SVC_UUID)
            rxChar = svc?.getCharacteristic(RX_UUID)
            txChar = svc?.getCharacteristic(TX_UUID)
            val tx = txChar
            if (svc == null || rxChar == null || tx == null) {
                val svcs = g.services.joinToString { it.uuid.toString().take(8) }
                mainHandler.post { listener.onLog("未找到 XIAO 配置服务 (已发现: $svcs)") }
                return
            }
            g.setCharacteristicNotification(tx, true)
            val cccd = tx.getDescriptor(CCCD_UUID)
            if (cccd != null) {
                val wrote = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    g.writeDescriptor(cccd, BluetoothGattDescriptor.ENABLE_NOTIFICATION_VALUE) ==
                        BluetoothStatusCodes.SUCCESS
                } else {
                    @Suppress("DEPRECATION")
                    cccd.value = BluetoothGattDescriptor.ENABLE_NOTIFICATION_VALUE
                    @Suppress("DEPRECATION")
                    g.writeDescriptor(cccd)
                }
                if (!wrote) {
                    ready = true
                    val name = g.device?.name ?: g.device?.address
                    mainHandler.post {
                        listener.onConnectionStateChanged(true, name, "BLE 已就绪(无CCCD确认)")
                    }
                    g.requestMtu(247)
                }
            } else {
                ready = true
                val name = g.device?.name ?: g.device?.address
                mainHandler.post { listener.onConnectionStateChanged(true, name, "BLE 已就绪") }
                g.requestMtu(247)
            }
        }

        override fun onDescriptorWrite(g: BluetoothGatt, descriptor: BluetoothGattDescriptor, status: Int) {
            ready = true
            val name = g.device?.name ?: g.device?.address
            mainHandler.post {
                listener.onConnectionStateChanged(true, name, "BLE 控制通道已就绪 (descStatus=$status)")
            }
            g.requestMtu(247)
        }

        override fun onCharacteristicWrite(g: BluetoothGatt, characteristic: BluetoothGattCharacteristic, status: Int) {
            synchronized(this@BleConfigClient) {
                writing = false
            }
            val ch = rxChar ?: return
            drainWriteQueue(g, ch)
        }

        @Deprecated("Deprecated in API 33")
        override fun onCharacteristicChanged(g: BluetoothGatt, characteristic: BluetoothGattCharacteristic) {
            @Suppress("DEPRECATION")
            val value = characteristic.value ?: return
            handleIncomingBytes(value)
        }

        override fun onCharacteristicChanged(
            g: BluetoothGatt,
            characteristic: BluetoothGattCharacteristic,
            value: ByteArray
        ) {
            handleIncomingBytes(value)
        }
    }

    private fun handleIncomingBytes(bytes: ByteArray) {
        val text = String(bytes, StandardCharsets.UTF_8)
        synchronized(rxAccum) {
            rxAccum.append(text)
            while (true) {
                val nl = rxAccum.indexOf("\n")
                if (nl < 0) break
                val line = rxAccum.substring(0, nl).trim()
                rxAccum.delete(0, nl + 1)
                if (line.startsWith("{")) {
                    try {
                        val json = JSONObject(line)
                        mainHandler.post { listener.onJsonResponse(json) }
                    } catch (e: Exception) {
                        mainHandler.post { listener.onLog("JSON 解析异常: ${e.message}") }
                    }
                }
            }
        }
    }
}
