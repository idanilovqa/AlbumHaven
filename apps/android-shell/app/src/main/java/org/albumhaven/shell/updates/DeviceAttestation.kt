package org.albumhaven.shell.updates

import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import android.security.KeyStoreException as AndroidKeyStoreException
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.security.keystore.StrongBoxUnavailableException
import androidx.core.content.edit
import java.io.IOException
import java.security.GeneralSecurityException
import java.security.InvalidAlgorithmParameterException
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.NoSuchAlgorithmException
import java.security.NoSuchProviderException
import java.security.ProviderException
import java.security.Signature
import java.security.spec.ECGenParameterSpec

/**
 * Artifact signing keys in Android Keystore: EC P-256, sign-only, never exportable. StrongBox is
 * used when the device has it, otherwise the TEE; the server decides whether a software-only key
 * (an emulator) is acceptable.
 */
class KeystoreDeviceKeys(context: Context) : DeviceKeys {
    private val strongBox = context.packageManager.hasSystemFeature(PackageManager.FEATURE_STRONGBOX_KEYSTORE)

    override fun create(alias: String, challenge: ByteArray): DeviceKey = try {
        val store = keyStore()
        store.deleteEntry(alias)
        try {
            generate(alias, challenge, strongBox)
        } catch (_: StrongBoxUnavailableException) {
            generate(alias, challenge, strongBox = false)
        }
        val chain = store.getCertificateChain(alias)?.map { it.encoded }
        // A key without an attestation chain proves nothing to the server.
        if (chain == null || chain.size < 2) {
            store.deleteEntry(alias)
            DeviceKey.Unsupported
        } else {
            DeviceKey.Attested(chain)
        }
    } catch (failure: GeneralSecurityException) {
        keyFailure(failure, keystoreError(failure))
    } catch (failure: ProviderException) {
        keyFailure(failure, keystoreError(failure))
    } catch (failure: IOException) {
        keyFailure(failure, null)
    }

    private fun generate(alias: String, challenge: ByteArray, strongBox: Boolean) {
        val spec = KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_SIGN)
            .setAlgorithmParameterSpec(ECGenParameterSpec("secp256r1"))
            .setDigests(KeyProperties.DIGEST_SHA256)
            .setAttestationChallenge(challenge)
            .setIsStrongBoxBacked(strongBox)
            .build()
        KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_EC, ANDROID_KEYSTORE).apply {
            initialize(spec)
            generateKeyPair()
        }
    }

    override fun sign(alias: String, data: ByteArray): ByteArray? = try {
        val entry = keyStore().getEntry(alias, null) as? KeyStore.PrivateKeyEntry
        entry?.let {
            Signature.getInstance("SHA256withECDSA").run {
                initSign(it.privateKey)
                update(data)
                sign()
            }
        }
    } catch (_: GeneralSecurityException) {
        // Includes KeyPermanentlyInvalidatedException.
        null
    } catch (_: ProviderException) {
        null
    }

    private fun keyStore(): KeyStore = KeyStore.getInstance(ANDROID_KEYSTORE).apply { load(null) }

    /** Android's own account of [failure], from API 33, found in its cause chain. */
    private fun keystoreError(failure: Throwable): KeystoreError? {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return null
        return generateSequence(failure) { it.cause }.take(MAX_CAUSES)
            .filterIsInstance<AndroidKeyStoreException>().firstOrNull()
            ?.let { KeystoreError(it.retryPolicy, it.isTransientFailure) }
    }

    private companion object {
        const val ANDROID_KEYSTORE = "AndroidKeyStore"
        const val MAX_CAUSES = 8
    }
}

/** What Android said about a failed key operation (`android.security.KeyStoreException`, API 33 and up). */
data class KeystoreError(val retryPolicy: Int, val transient: Boolean) {
    companion object {
        /** `KeyStoreException.RETRY_NEVER`. */
        const val RETRY_NEVER = 1

        /** `KeyStoreException.RETRY_WHEN_CONNECTIVITY_AVAILABLE`. */
        const val RETRY_WHEN_CONNECTIVITY_AVAILABLE = 3
    }
}

/**
 * Whether a key that could not be made never will be, or may on a later check. Only positive
 * evidence makes it permanent: no EC key support in Android Keystore, a spec it rejects, or, from
 * API 33, Android's own "never retry" for a failure it does not call transient. Attestation keys
 * still waiting for the network (RETRY_WHEN_CONNECTIVITY_AVAILABLE) wait for the phone to be online;
 * everything else, such as a keystore not ready or an unexplained failure before API 33, may pass.
 */
fun keyFailure(failure: Throwable, keystore: KeystoreError?): DeviceKey = when {
    failure is NoSuchAlgorithmException || failure is NoSuchProviderException ||
        failure is InvalidAlgorithmParameterException -> DeviceKey.Unsupported
    keystore != null && keystore.retryPolicy == KeystoreError.RETRY_NEVER && !keystore.transient -> DeviceKey.Unsupported
    keystore?.retryPolicy == KeystoreError.RETRY_WHEN_CONNECTIVITY_AVAILABLE -> DeviceKey.Offline
    else -> DeviceKey.Pending
}

/** Non-secret: the server's id for each origin's key. A restored copy without the key is re-attested. */
class PreferencesDeviceKeyIds(context: Context) : DeviceKeyIds {
    private val preferences = context.getSharedPreferences("artifact_device_keys", Context.MODE_PRIVATE)

    override fun get(origin: String): String? = preferences.getString(origin, null)

    override fun set(origin: String, id: String?) =
        preferences.edit { if (id == null) remove(origin) else putString(origin, id) }
}
