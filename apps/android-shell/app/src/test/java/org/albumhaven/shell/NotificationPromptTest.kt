package org.albumhaven.shell

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class NotificationPromptTest {
    private class FakeStore(
        override var askedForNotifications: Boolean = false,
        override var notificationSettingsOffered: Boolean = false,
    ) : NotificationPromptStore {
        override fun recordNotificationAsk() {
            askedForNotifications = true
        }
        override fun recordNotificationSettingsOffer() {
            notificationSettingsOffered = true
        }
    }

    private val neverAsked = NotificationPermission(required = true, granted = false, androidWouldAsk = false)
    private val deniedOnce = NotificationPermission(required = true, granted = false, androidWouldAsk = true)
    private val deniedForGood = NotificationPermission(required = true, granted = false, androidWouldAsk = false)
    private val granted = NotificationPermission(required = true, granted = true, androidWouldAsk = false)
    private val beforeAndroid13 = NotificationPermission(required = false, granted = false, androidWouldAsk = false)

    @Test
    fun theFirstSongWithoutNotificationsAsksAndroidsOwnQuestionOnce() {
        val store = FakeStore()
        assertEquals(NotificationAsk.ASK, NotificationPrompt(store).onPlaying(neverAsked, offerFree = true))
        assertTrue(store.askedForNotifications)
        // The same run's later songs ask nothing, whatever the answer was.
        val prompt = NotificationPrompt(FakeStore())
        prompt.onPlaying(neverAsked, offerFree = true)
        assertEquals(NotificationAsk.NOTHING, prompt.onPlaying(deniedForGood, offerFree = true))
    }

    @Test
    fun grantedOrBeforeAndroid13NothingIsAskedOrRecorded() {
        val store = FakeStore()
        assertEquals(NotificationAsk.NOTHING, NotificationPrompt(store).onPlaying(granted, offerFree = true))
        assertEquals(NotificationAsk.NOTHING, NotificationPrompt(store).onPlaying(beforeAndroid13, offerFree = true))
        assertFalse(store.askedForNotifications)
        assertFalse(store.notificationSettingsOffered)
    }

    @Test
    fun onceAndroidWillNoLongerAskTheMessageOffersTheAppsNotificationSettingsOnce() {
        val store = FakeStore(askedForNotifications = true)
        assertEquals(NotificationAsk.OPEN_SETTINGS, NotificationPrompt(store).onPlaying(deniedForGood, offerFree = true))
        assertTrue(store.notificationSettingsOffered)
        // A later app run neither asks nor offers again.
        assertEquals(NotificationAsk.NOTHING, NotificationPrompt(store).onPlaying(deniedForGood, offerFree = true))
    }

    @Test
    fun aDialogAndroidWouldStillShowIsNotAskedASecondTime() {
        val store = FakeStore(askedForNotifications = true)
        assertEquals(NotificationAsk.NOTHING, NotificationPrompt(store).onPlaying(deniedOnce, offerFree = true))
        assertFalse(store.notificationSettingsOffered)
    }

    @Test
    fun theUpdatePathsEarlierAskCountsAsTheOneAsk() {
        // ShellActivity.askForNotifications records the same first ask.
        val store = FakeStore(askedForNotifications = true)
        assertEquals(NotificationAsk.OPEN_SETTINGS, NotificationPrompt(store).onPlaying(deniedForGood, offerFree = true))
    }

    @Test
    fun whileAnotherOfferIsOnScreenTheMessageWaitsForALaterSong() {
        val store = FakeStore(askedForNotifications = true)
        val prompt = NotificationPrompt(store)
        assertEquals(NotificationAsk.NOTHING, prompt.onPlaying(deniedForGood, offerFree = false))
        assertFalse(store.notificationSettingsOffered)
        assertEquals(NotificationAsk.OPEN_SETTINGS, prompt.onPlaying(deniedForGood, offerFree = true))
    }
}
