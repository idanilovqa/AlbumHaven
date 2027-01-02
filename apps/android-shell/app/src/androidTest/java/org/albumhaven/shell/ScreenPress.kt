package org.albumhaven.shell

import android.app.Instrumentation
import android.os.SystemClock
import android.util.Log
import android.view.InputDevice
import android.view.MotionEvent

private const val PRESS_MS = 50L

/**
 * A short press at ([x], [y]) of the screen, whose length no slow app can stretch; every tap on a page
 * goes through it. UiDevice.click waits for the app to have handled the finger's down before it lifts
 * it 100 ms later: on a busy emulator that made a long press, which selects text and clicks nothing
 * (CI, run 51991451243). Here the lift is sent right behind the down, and only the lift is waited for.
 */
fun Instrumentation.pressScreen(x: Int, y: Int): Boolean {
    Log.d("ScreenPress", "Pressing ($x, $y).")
    val lifted = SystemClock.uptimeMillis()
    val pressed = lifted - PRESS_MS
    val finger = MotionEvent.PointerProperties().apply {
        id = 0
        toolType = MotionEvent.TOOL_TYPE_FINGER
    }
    val place = MotionEvent.PointerCoords().apply {
        this.x = x.toFloat()
        this.y = y.toFloat()
        pressure = 1f
        size = 1f
    }
    fun send(action: Int, at: Long, wait: Boolean): Boolean {
        val event = MotionEvent.obtain(
            pressed, at, action, 1, arrayOf(finger), arrayOf(place), 0, 0, 1f, 1f, 0, 0, InputDevice.SOURCE_TOUCHSCREEN, 0,
        )
        return uiAutomation.injectInputEvent(event, wait).also { event.recycle() }
    }
    return send(MotionEvent.ACTION_DOWN, pressed, wait = false) && send(MotionEvent.ACTION_UP, lifted, wait = true)
}
