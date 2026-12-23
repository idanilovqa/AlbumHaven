package org.albumhaven.shell.updates

import org.junit.Assert.assertEquals
import org.junit.Test
import java.io.IOException
import java.security.InvalidAlgorithmParameterException
import java.security.KeyStoreException
import java.security.NoSuchAlgorithmException
import java.security.NoSuchProviderException
import java.security.ProviderException

class DeviceKeyFailureTest {
    // android.security.KeyStoreException's retry policies (API 33; RETRY_AFTER_NEXT_REBOOT from 34).
    private val never = 1
    private val backoff = 2
    private val whenOnline = 3
    private val afterReboot = 4

    @Test
    fun `attestation keys waiting for the network wait for the phone to be online, not unsupported`() {
        // Run 51083253457: keystore2 OUT_OF_KEYS_PENDING_INTERNET_CONNECTIVITY, ERROR_ATTESTATION_KEYS_UNAVAILABLE.
        assertEquals(DeviceKey.Offline, keyFailure(ProviderException("Failed to generate key pair"), KeystoreError(whenOnline, true)))
        assertEquals(DeviceKey.Offline, keyFailure(ProviderException(), KeystoreError(whenOnline, false)))
    }

    @Test
    fun `other failures Android would retry are not ready yet, for a reason in the phone`() {
        for (policy in listOf(backoff, afterReboot)) {
            assertEquals(DeviceKey.Pending, keyFailure(ProviderException(), KeystoreError(policy, false)))
        }
        assertEquals(DeviceKey.Pending, keyFailure(ProviderException(), KeystoreError(never, true)))
    }

    @Test
    fun `Android's never retry for a failure it does not call transient is permanent`() {
        assertEquals(DeviceKey.Unsupported, keyFailure(ProviderException(), KeystoreError(never, false)))
    }

    @Test
    fun `no EC key support or a rejected spec is permanent on every version`() {
        for (failure in listOf(NoSuchAlgorithmException(), NoSuchProviderException(), InvalidAlgorithmParameterException())) {
            assertEquals(DeviceKey.Unsupported, keyFailure(failure, null))
        }
    }

    @Test
    fun `an unexplained failure before API 33 or a keystore not ready may pass later`() {
        for (failure in listOf(ProviderException(), KeyStoreException(), IOException())) {
            assertEquals(DeviceKey.Pending, keyFailure(failure, null))
        }
    }
}
