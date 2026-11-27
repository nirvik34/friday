package com.friday.node.utils

import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyStore
import java.security.spec.KeySpec
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.SecretKeyFactory
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.PBEKeySpec
import javax.crypto.spec.SecretKeySpec

/**
 * AES-256-GCM for the offline event buffer.
 * New data uses a non-exportable key held in the Android Keystore.
 * The old hard-coded PBKDF2 key is kept only to read data written before this change.
 */
object CryptoUtils {
    private const val ALGORITHM = "AES/GCM/NoPadding"
    private const val TAG_LENGTH_BIT = 128
    private const val IV_LENGTH_BYTE = 12
    private const val KEYSTORE = "AndroidKeyStore"
    private const val KEY_ALIAS = "friday_event_buffer_key"

    private val keystoreKey: SecretKey by lazy {
        val ks = KeyStore.getInstance(KEYSTORE).apply { load(null) }
        (ks.getKey(KEY_ALIAS, null) as? SecretKey) ?: KeyGenerator
            .getInstance(KeyProperties.KEY_ALGORITHM_AES, KEYSTORE)
            .apply {
                init(
                    KeyGenParameterSpec.Builder(
                        KEY_ALIAS,
                        KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT
                    )
                        .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                        .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                        .setKeySize(256)
                        .build()
                )
            }
            .generateKey()
    }

    // Legacy key: decrypt-only, so events buffered by older builds are not lost.
    private val legacyKey: SecretKeySpec by lazy {
        val salt = byteArrayOf(0x1a, 0x2b, 0x3c, 0x4d, 0x5e, 0x6f, 0x7a, 0x8b.toByte())
        val factory = SecretKeyFactory.getInstance("PBKDF2WithHmacSHA1")
        val spec: KeySpec = PBEKeySpec("friday_secure_passphrase_2026".toCharArray(), salt, 65536, 256)
        SecretKeySpec(factory.generateSecret(spec).encoded, "AES")
    }

    fun encrypt(plainText: String): String {
        return try {
            val cipher = Cipher.getInstance(ALGORITHM)
            cipher.init(Cipher.ENCRYPT_MODE, keystoreKey) // Keystore generates a random IV
            val iv = cipher.iv
            val encryptedBytes = cipher.doFinal(plainText.toByteArray(Charsets.UTF_8))
            "[ENC]" + Base64.encodeToString(iv + encryptedBytes, Base64.NO_WRAP)
        } catch (e: Exception) {
            plainText
        }
    }

    fun decrypt(cipherText: String): String {
        if (!cipherText.startsWith("[ENC]")) return cipherText
        return try {
            val combined = Base64.decode(cipherText.substring(5), Base64.NO_WRAP)
            val iv = combined.copyOfRange(0, IV_LENGTH_BYTE)
            val encryptedBytes = combined.copyOfRange(IV_LENGTH_BYTE, combined.size)
            try {
                decryptWith(keystoreKey, iv, encryptedBytes)
            } catch (e: Exception) {
                decryptWith(legacyKey, iv, encryptedBytes)
            }
        } catch (e: Exception) {
            cipherText
        }
    }

    private fun decryptWith(key: SecretKey, iv: ByteArray, data: ByteArray): String {
        val cipher = Cipher.getInstance(ALGORITHM)
        cipher.init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(TAG_LENGTH_BIT, iv))
        return String(cipher.doFinal(data), Charsets.UTF_8)
    }
}
