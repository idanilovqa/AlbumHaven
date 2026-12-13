package org.albumhaven.shell.updates

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class UpdatedFollowUpTest {
    private val own = "org.albumhaven.app.sandbox"
    private val shell = "$own/org.albumhaven.shell.ShellActivity"

    @Test
    fun oneUiHoldsTheWindowThroughTheUpdateSoItReopensTheApp() {
        // The owner's phone, 13:09:01: One UI's updating screen tops the app's only window.
        assertTrue(heldByAnotherApp(listOf("com.android.systemui/com.android.wm.shell.packageupdate.PackageUpdateActivity"), own))
    }

    @Test
    fun theAppOpensItselfWhenNoOtherScreenHoldsItsWindow() {
        assertFalse(heldByAnotherApp(emptyList(), own))
        assertFalse(heldByAnotherApp(listOf(shell), own))
    }
}
