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
    return touch(MotionEvent.ACTION_DOWN, x, y, pressed, pressed, wait = false) &&
        touch(MotionEvent.ACTION_UP, x, y, pressed, lifted, wait = true)
}

/** Runs [held] while a finger rests at ([x], [y]) of the screen, then takes the press back: nothing is clicked. */
fun <T> Instrumentation.holdScreen(x: Int, y: Int, held: () -> T): T {
    val pressed = SystemClock.uptimeMillis()
    check(touch(MotionEvent.ACTION_DOWN, x, y, pressed, pressed, wait = true)) { "The press at ($x, $y) was not taken." }
    try {
        return held()
    } finally {
        touch(MotionEvent.ACTION_CANCEL, x, y, pressed, SystemClock.uptimeMillis(), wait = true)
    }
}

private fun Instrumentation.touch(action: Int, x: Int, y: Int, pressed: Long, at: Long, wait: Boolean): Boolean {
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
    val event = MotionEvent.obtain(
        pressed, at, action, 1, arrayOf(finger), arrayOf(place), 0, 0, 1f, 1f, 0, 0, InputDevice.SOURCE_TOUCHSCREEN, 0,
    )
    return uiAutomation.injectInputEvent(event, wait).also { event.recycle() }
}
