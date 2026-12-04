package com.seeed.xiaohid

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.DashPathEffect
import android.graphics.Paint
import android.os.Handler
import android.os.Looper
import android.util.AttributeSet
import android.view.MotionEvent
import android.view.View
import kotlin.math.abs
import kotlin.math.roundToInt

class TouchpadView @JvmOverloads constructor(
    context: Context,
    attrs: AttributeSet? = null
) : View(context, attrs) {

    var onMoveDelta: ((dx: Int, dy: Int) -> Unit)? = null
    var onTapClick: (() -> Unit)? = null

    private val borderPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.parseColor("#475569")
        style = Paint.Style.STROKE
        strokeWidth = 4f
        pathEffect = DashPathEffect(floatArrayOf(14f, 10f), 0f)
    }
    private val bgPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.parseColor("#0F172A")
        style = Paint.Style.FILL
    }
    private val textPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.parseColor("#94A3B8")
        textSize = 38f
        textAlign = Paint.Align.CENTER
    }

    private val handler = Handler(Looper.getMainLooper())
    private var lastX = 0f
    private var lastY = 0f
    private var moved = false
    private var accX = 0f
    private var accY = 0f
    private var flushScheduled = false

    private val flushRunnable = Runnable {
        flushScheduled = false
        val dx = accX.roundToInt()
        val dy = accY.roundToInt()
        accX = 0f
        accY = 0f
        if (dx != 0 || dy != 0) {
            onMoveDelta?.invoke(dx, dy)
        }
    }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        canvas.drawRoundRect(4f, 4f, width - 4f, height - 4f, 24f, 24f, bgPaint)
        canvas.drawRoundRect(4f, 4f, width - 4f, height - 4f, 24f, 24f, borderPaint)
        canvas.drawText("触控板：滑动移动指针 / 轻点左键单击", width / 2f, height / 2f + 12f, textPaint)
    }

    override fun onTouchEvent(event: MotionEvent): Boolean {
        when (event.actionMasked) {
            MotionEvent.ACTION_DOWN -> {
                parent?.requestDisallowInterceptTouchEvent(true)
                lastX = event.x
                lastY = event.y
                moved = false
                return true
            }
            MotionEvent.ACTION_MOVE -> {
                val dx = (event.x - lastX) * 1.15f
                val dy = (event.y - lastY) * 1.15f
                lastX = event.x
                lastY = event.y
                if (abs(dx) > 1.5f || abs(dy) > 1.5f) {
                    moved = true
                }
                accX += dx
                accY += dy
                if (!flushScheduled) {
                    flushScheduled = true
                    handler.postDelayed(flushRunnable, 45)
                }
                return true
            }
            MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                parent?.requestDisallowInterceptTouchEvent(false)
                if (flushScheduled) {
                    handler.removeCallbacks(flushRunnable)
                    flushRunnable.run()
                }
                if (!moved && event.actionMasked == MotionEvent.ACTION_UP) {
                    onTapClick?.invoke()
                }
                return true
            }
        }
        return super.onTouchEvent(event)
    }
}
