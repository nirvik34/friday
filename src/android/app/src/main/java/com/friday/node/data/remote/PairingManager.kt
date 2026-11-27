package com.friday.node.data.remote

import android.content.Context
import android.os.Build
import com.friday.node.utils.CryptoUtils
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.security.KeyPairGenerator
import java.security.spec.ECGenParameterSpec
import java.util.Base64
import java.util.concurrent.TimeUnit

/** Pairs this phone with a hub once and keeps its device key (Keystore-encrypted). */
object PairingManager {
    private const val PREFS = "friday_pairing"

    class Paired(val deviceId: String, val secret: ByteArray, val hubWsUrl: String)

    @Volatile private var cached: Paired? = null
    private val http = OkHttpClient.Builder().connectTimeout(10, TimeUnit.SECONDS).readTimeout(10, TimeUnit.SECONDS).build()

    fun current(context: Context): Paired? {
        cached?.let { return it }
        val p = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val id = p.getString("device_id", null) ?: return null
        val enc = p.getString("secret", null) ?: return null
        val hex = CryptoUtils.decrypt(enc).takeIf { it != enc || !enc.startsWith("[ENC]") } ?: return null
        val secret = hex.chunked(2).map { it.toInt(16).toByte() }.toByteArray()
        return Paired(id, secret, p.getString("hub_ws_url", "") ?: "").also { cached = it }
    }

    /**
     * @param expectedFingerprint from the QR code; null when the PIN was typed (then a fake hub on
     *        the same Wi-Fi could intercept pairing — the QR path rules that out).
     */
    suspend fun pair(context: Context, hubHttpUrl: String, pin: String, expectedFingerprint: String?): Result<Paired> =
        withContext(Dispatchers.IO) {
            runCatching {
                val kp = KeyPairGenerator.getInstance("EC").apply { initialize(ECGenParameterSpec("secp256r1")) }.generateKeyPair()
                val body = JSONObject().apply {
                    put("pin", pin)
                    put("device_name", "${Build.MANUFACTURER} ${Build.MODEL}".trim())
                    put("public_key", Base64.getEncoder().encodeToString(kp.public.encoded))
                }.toString().toRequestBody("application/json".toMediaType())
                val resp = http.newCall(Request.Builder().url("${hubHttpUrl.trimEnd('/')}/api/pair/complete").post(body).build()).execute()
                val text = resp.use { r ->
                    check(r.code != 403) { "The hub refused the PIN (wrong, expired or already used)." }
                    check(r.isSuccessful) { "Hub error ${r.code}." }
                    r.body?.string() ?: error("Empty reply from the hub.")
                }
                val j = JSONObject(text)
                val hubPub = Base64.getDecoder().decode(j.getString("hub_public_key"))
                if (expectedFingerprint != null) {
                    check(PairingCrypto.fingerprint(hubPub) == expectedFingerprint) { "Hub key doesn't match the QR code — not pairing." }
                }
                val secret = PairingCrypto.deriveSecret(kp.private, hubPub, pin)
                val deviceId = j.getString("device_id")
                check(PairingCrypto.confirmOk(secret, deviceId, j.getString("confirm"))) { "Hub failed to prove it knows the PIN." }

                val enc = CryptoUtils.encrypt(secret.joinToString("") { "%02x".format(it) })
                check(enc.startsWith("[ENC]")) { "Could not protect the device key on this phone." }
                val wsUrl = hubHttpUrl.trimEnd('/').replace("http://", "ws://").replace("https://", "wss://") + "/ws/android"
                context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
                    .putString("device_id", deviceId).putString("secret", enc).putString("hub_ws_url", wsUrl).apply()
                Paired(deviceId, secret, wsUrl).also { cached = it }
            }
        }

    fun forget(context: Context) {
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().clear().apply()
        cached = null
    }
}
