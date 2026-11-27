package com.friday.node.data.remote

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.security.KeyFactory
import java.security.spec.PKCS8EncodedKeySpec
import java.util.Base64

/** pairing_vector.json was produced by the hub's own pairing.py — the phone must agree byte for byte. */
class PairingCryptoTest {
    private val v = JSONObject(javaClass.classLoader!!.getResource("pairing_vector.json")!!.readText())
    private fun b64(k: String) = Base64.getDecoder().decode(v.getString(k))
    private val phonePriv = KeyFactory.getInstance("EC").generatePrivate(PKCS8EncodedKeySpec(b64("phone_private_pkcs8")))

    @Test
    fun derivesTheSameDeviceSecretAsTheHub() {
        val secret = PairingCrypto.deriveSecret(phonePriv, b64("hub_public_der"), v.getString("pin"))
        assertEquals(v.getString("secret_hex"), secret.joinToString("") { "%02x".format(it) })
    }

    @Test
    fun checksTheHubConfirmation() {
        val secret = PairingCrypto.deriveSecret(phonePriv, b64("hub_public_der"), v.getString("pin"))
        assertTrue(PairingCrypto.confirmOk(secret, v.getString("device_id"), v.getString("confirm")))
        assertFalse(PairingCrypto.confirmOk(secret, v.getString("device_id"), "00".repeat(32)))
        assertFalse(PairingCrypto.confirmOk(PairingCrypto.deriveSecret(phonePriv, b64("hub_public_der"), "000000"),
            v.getString("device_id"), v.getString("confirm")))  // wrong PIN → different key
    }

    @Test
    fun fingerprintMatchesTheQrCode() {
        assertEquals(v.getString("fingerprint"), PairingCrypto.fingerprint(b64("hub_public_der")))
    }

    @Test
    fun signsLikeTheHubVerifies() {
        val secret = PairingCrypto.deriveSecret(phonePriv, b64("hub_public_der"), v.getString("pin"))
        assertEquals(v.getString("voice_sig"), PairingCrypto.sign(secret, "voice_start:dev_vector:1700000000000"))
    }

    @Test
    fun parsesQrPayload() {
        val qr = PairingCrypto.parseQr("""{"v":1,"hub":"ws://192.168.1.5:8000/ws/android","pin":"123456","fp":"abc"}""")!!
        assertEquals("http://192.168.1.5:8000", qr.hubHttpUrl)
        assertEquals("123456", qr.pin)
        assertEquals("abc", qr.fingerprint)
        assertEquals(null, PairingCrypto.parseQr("not json"))
        assertEquals(null, PairingCrypto.parseQr("""{"v":1,"hub":"http://evil","pin":"1","fp":"x"}"""))  // only ws:// hubs, 6-digit PINs
    }
}
