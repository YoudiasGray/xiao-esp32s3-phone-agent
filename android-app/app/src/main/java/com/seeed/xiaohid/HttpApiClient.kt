package com.seeed.xiaohid

import android.os.Handler
import android.os.Looper
import org.json.JSONObject
import java.io.BufferedReader
import java.io.InputStreamReader
import java.io.OutputStreamWriter
import java.net.HttpURLConnection
import java.net.URL
import java.nio.charset.StandardCharsets
import java.util.concurrent.Executors

class HttpApiClient {
    private val executor = Executors.newSingleThreadExecutor()
    private val mainHandler = Handler(Looper.getMainLooper())

    fun sendCommand(
        baseUrl: String,
        token: String,
        payload: JSONObject,
        onResult: (Result<JSONObject>) -> Unit
    ) {
        val cleanBase = baseUrl.trim().trimEnd('/').let {
            if (it.startsWith("http://") || it.startsWith("https://")) it else "http://$it"
        }
        executor.execute {
            var conn: HttpURLConnection? = null
            try {
                val url = URL("$cleanBase/api/cmd")
                conn = (url.openConnection() as HttpURLConnection).apply {
                    requestMethod = "POST"
                    connectTimeout = 4500
                    readTimeout = 16000
                    doOutput = true
                    setRequestProperty("Content-Type", "application/json; charset=utf-8")
                    if (token.isNotBlank()) {
                        setRequestProperty("X-API-Token", token.trim())
                    }
                }
                OutputStreamWriter(conn.outputStream, StandardCharsets.UTF_8).use { writer ->
                    writer.write(payload.toString())
                    writer.flush()
                }
                val code = conn.responseCode
                val stream = if (code in 200..299) conn.inputStream else conn.errorStream
                val body = BufferedReader(InputStreamReader(stream, StandardCharsets.UTF_8)).use { it.readText() }
                val json = JSONObject(body)
                mainHandler.post { onResult(Result.success(json)) }
            } catch (e: Exception) {
                mainHandler.post { onResult(Result.failure(e)) }
            } finally {
                conn?.disconnect()
            }
        }
    }
}
