package com.friday.node.data.remote

import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.app.usage.UsageEvents
import android.app.usage.UsageStatsManager
import android.os.BatteryManager
import android.provider.Settings
import android.util.Log
import com.friday.node.utils.BatteryOptimizer
import com.friday.node.rules.LocalRules
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone
import java.util.UUID

/**
 * Aggregates individual sensor events into the unified ContextObject
 * schema expected by the FRIDAY backend orchestrator.
 *
 * Backend expects:
 * {
 *   "metadata": { "timestamp", "device_id", "session_id", "message_id" },
 *   "user_state": { "stress_score", "emotion_label" },
 *   "sensor_data": { "battery_level", "location", "app_switches",
 *                     "notification_count", "typo_rate", "screen_on_time",
 *                     "active_media" },
 *   "active_task": { ... } (optional)
 * }
 */
class ContextObjectBuilder(private val context: Context) {

    private val TAG = "FRIDAY_ContextBuilder"

    // Accumulating counters (reset after each snapshot push)
    @Volatile var appSwitchCount: Int = 0
        private set
    @Volatile var notificationCount: Int = 0
        private set
    private val notificationApps = linkedSetOf<String>()
    @Volatile var totalTypingDelayMs: Long = 0
        private set
    @Volatile var typingEventCount: Int = 0
        private set
    @Volatile var lastFocusedPackage: String = "unknown"
        private set
    @Volatile var lastLocation: String = "home"
        private set
    @Volatile var sessionStartTimeMs: Long = System.currentTimeMillis()
        private set

    // Session identifier persists across context snapshots
    val sessionId: String = "android_${System.currentTimeMillis()}_${UUID.randomUUID().toString().take(6)}"
    val deviceId: String by lazy {
        try {
            Settings.Secure.getString(context.contentResolver, Settings.Secure.ANDROID_ID) ?: "android_node"
        } catch (e: Exception) {
            "android_node"
        }
    }

    // ────────────────────────────────────────────────────────────────
    // Event ingestion methods (called by services via broadcast)
    // ────────────────────────────────────────────────────────────────

    @Synchronized
    fun recordAppSwitch(packageName: String) {
        appSwitchCount++
        lastFocusedPackage = packageName
    }

    @Synchronized
    fun recordNotification(packageName: String?) {
        notificationCount++
        packageName?.let { notificationApps += appName(it) }
    }

    /** Package → the app names the rules know ("com.google.android.gm" → "gmail"). */
    private fun appName(pkg: String): String = APP_ALIASES[pkg]
        ?: pkg.split('.').lastOrNull { it.lowercase() !in setOf("android", "app", "mobile", "lite") }?.lowercase()
        ?: pkg

    private fun typingCadenceCharsPerMin(): Double? {
        if (typingEventCount == 0) return null
        val avgDelayMs = totalTypingDelayMs.toDouble() / typingEventCount
        return if (avgDelayMs > 0) 60_000.0 / avgDelayMs else null
    }

    private fun stressLabel(score: Double) = when { // config.StressLevel
        score < 40 -> "low"; score < 65 -> "medium"; score < 85 -> "high"; else -> "crisis"
    }

    @Synchronized
    fun recordTypingCadence(averageDelayMs: Long) {
        totalTypingDelayMs += averageDelayMs
        typingEventCount++
    }

    fun setLocation(location: String) {
        lastLocation = location
    }

    // ────────────────────────────────────────────────────────────────
    // System-level UsageStatsManager queries
    // ────────────────────────────────────────────────────────────────

    private fun getAppSwitchesFromUsageStats(intervalMs: Long): Int {
        val usageStatsManager = context.getSystemService(Context.USAGE_STATS_SERVICE) as? UsageStatsManager ?: return 0
        val endTime = System.currentTimeMillis()
        val startTime = endTime - intervalMs

        return try {
            val events = usageStatsManager.queryEvents(startTime, endTime)
            var switches = 0
            val event = UsageEvents.Event()
            while (events.hasNextEvent()) {
                events.getNextEvent(event)
                if (event.eventType == UsageEvents.Event.ACTIVITY_RESUMED ||
                    event.eventType == UsageEvents.Event.MOVE_TO_FOREGROUND) {
                    switches++
                }
            }
            switches
        } catch (e: SecurityException) {
            Log.d(TAG, "UsageStats permission not granted; falling back to accessibility counter.")
            0
        } catch (e: Exception) {
            Log.e(TAG, "Failed to query usage events: ${e.message}")
            0
        }
    }

    private fun getForegroundAppFromUsageStats(): String {
        val usageStatsManager = context.getSystemService(Context.USAGE_STATS_SERVICE) as? UsageStatsManager ?: return "unknown"
        val endTime = System.currentTimeMillis()
        val startTime = endTime - 60_000 // Look back 1 minute

        return try {
            val events = usageStatsManager.queryEvents(startTime, endTime)
            var lastPkg = "unknown"
            val event = UsageEvents.Event()
            while (events.hasNextEvent()) {
                events.getNextEvent(event)
                if (event.eventType == UsageEvents.Event.ACTIVITY_RESUMED ||
                    event.eventType == UsageEvents.Event.MOVE_TO_FOREGROUND) {
                    lastPkg = event.packageName ?: "unknown"
                }
            }
            lastPkg
        } catch (e: SecurityException) {
            "unknown"
        } catch (e: Exception) {
            Log.e(TAG, "Failed to query foreground app event: ${e.message}")
            "unknown"
        }
    }

    private fun getAppSwitches(): Int {
        val usageSwitches = getAppSwitchesFromUsageStats(15_000L)
        return if (usageSwitches > 0) usageSwitches else appSwitchCount
    }

    private fun getFocusedApp(): String {
        val foregroundApp = getForegroundAppFromUsageStats()
        return if (foregroundApp != "unknown") foregroundApp else lastFocusedPackage
    }

    // ────────────────────────────────────────────────────────────────
    // Build the full ContextObject JSON
    // ────────────────────────────────────────────────────────────────

    @Synchronized
    fun buildContextObject(): JSONObject {
        val now = System.currentTimeMillis()
        val isoTimestamp = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss.SSS'Z'", Locale.US).apply {
            timeZone = TimeZone.getTimeZone("UTC")
        }.format(Date(now))

        val currentSwitches = getAppSwitches()
        val currentFocusedApp = getFocusedApp()

        val screenOnTimeSeconds = ((now - sessionStartTimeMs) / 1000).toInt()
        val batteryLevel = getBatteryLevel()

        val contextObject = JSONObject().apply {
            put("metadata", JSONObject().apply {
                put("timestamp", isoTimestamp)
                put("device_id", deviceId)
                put("session_id", sessionId)
                put("message_id", "msg_${now}_${UUID.randomUUID().toString().take(6)}")
                put("schema_version", 2)
            })

            // Only signals the phone really measures (src/schema/context_object.schema.json)
            put("sensor_data", JSONObject().apply {
                put("battery_level", batteryLevel)
                put("is_charging", isCharging())
                put("location", lastLocation)
                put("app_switches", currentSwitches)
                put("notification_count", notificationCount)
                put("notification_apps", org.json.JSONArray(notificationApps.toList()))
                typingCadenceCharsPerMin()?.let { put("typing_cadence", it) }
                put("screen_on_time", screenOnTimeSeconds)
                put("focused_app", currentFocusedApp)
                activeMedia?.let { put("active_media", it) }
                activePage?.let { put("active_page", it) }
            })

            // The ONE stress score, from the sensor values above (same formula as the hub)
            val stress = LocalRules.stressScore(getJSONObject("sensor_data"))
            latestStressScore = stress.toInt()
            put("user_state", JSONObject().apply {
                put("stress_score", stress)
                put("emotion_label", stressLabel(stress))
            })
        }

        Log.d(TAG, "Built ContextObject: stress=$latestStressScore, app_switches=$currentSwitches, " +
                "notifs=$notificationCount, battery=$batteryLevel")

        return contextObject
    }

    /**
     * Build and reset counters for a fresh snapshot interval.
     */
    @Synchronized
    fun buildAndReset(): JSONObject {
        val ctx = buildContextObject()
        // Reset accumulators for next interval
        appSwitchCount = 0
        notificationCount = 0
        notificationApps.clear()
        totalTypingDelayMs = 0
        typingEventCount = 0
        return ctx
    }

    // ────────────────────────────────────────────────────────────────
    // Helpers
    // ────────────────────────────────────────────────────────────────

    private fun isCharging(): Boolean = try {
        val status = context.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
            ?.getIntExtra(BatteryManager.EXTRA_STATUS, -1) ?: -1
        status == BatteryManager.BATTERY_STATUS_CHARGING || status == BatteryManager.BATTERY_STATUS_FULL
    } catch (e: Exception) { false }

    private fun getBatteryLevel(): Int {
        return try {
            val batteryStatus: Intent? = context.registerReceiver(
                null,
                IntentFilter(Intent.ACTION_BATTERY_CHANGED)
            )
            val level = batteryStatus?.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) ?: -1
            val scale = batteryStatus?.getIntExtra(BatteryManager.EXTRA_SCALE, -1) ?: -1
            if (level >= 0 && scale > 0) ((level.toFloat() / scale) * 100).toInt() else 100
        } catch (e: Exception) {
            Log.e(TAG, "Failed to read battery level: ${e.message}")
            100
        }
    }

    companion object {
        /** Latest stress score, shown by the notification and the app (one score everywhere). */
        @Volatile var latestStressScore: Int = 0
        private val APP_ALIASES = mapOf(
            "com.google.android.gm" to "gmail", "com.google.android.apps.messaging" to "messages",
            "com.samsung.android.messaging" to "messages", "com.google.android.dialer" to "phone",
            "com.samsung.android.dialer" to "phone", "com.google.android.calendar" to "calendar",
            "com.microsoft.teams" to "teams", "com.microsoft.office.outlook" to "outlook",
            "com.twitter.android" to "twitter", "in.amazon.mShop.android.shopping" to "amazon"
        )
        @Volatile var activeMedia: JSONObject? = null
        @Volatile var activePage: JSONObject? = null
    }
}
