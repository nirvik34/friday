package com.friday.node.rules

import org.json.JSONObject
import java.math.BigDecimal
import java.math.RoundingMode

/**
 * FRIDAY's decision pipeline. The phone is the only place decisions are made — speak or stay
 * silent, and what to say — online or offline; the hub just records and relays the result.
 *
 * Behaviour is pinned by LocalRulesGoldenTest (frozen vectors in src/test/resources).
 * The phone has no vector memory, so memory alignment is 0 whenever the memory step runs.
 */
object LocalRules {

    const val CRISIS_MESSAGE =
        "It sounds like you're going through something really painful, and you don't have to face it alone. " +
        "Please call Tele-MANAS at 14416 (free, 24/7) or 112 if you're in immediate danger."

    private const val SCORE_THRESHOLD = 40.0
    private const val CARD_COOLDOWN_MS = 600_000L
    private const val GHOST_BATTERY = 20

    private val CRISIS = Regex(
        "\\b(can'?t go on|don'?t want to (be here|live|be alive|wake up)|" +
        "want to die|wanna die|wish i (was|were) dead|better off (dead|without me)|" +
        "kill(ing)? my ?self|end (it all|my life)|take my (own )?life|" +
        "suicid\\w*|self[- ]?harm\\w*|hurt(ing)? my ?self|cut(ting)? my ?self|" +
        "no (point|reason) (in |to )?(living|being alive|going on|carrying on|anymore))\\b",
        RegexOption.IGNORE_CASE
    )

    private val FOCUS_OFF = Regex("\\b(unmute|stop focus|end focus|focus off|turn off focus)\\b")
    private val FOCUS_ON = Regex("\\b(mute|silence|do not disturb|focus mode|turn on focus|start focus)\\b")

    data class Decision(
        val delivered: Boolean,   // false = scored but below threshold (empathetic silence)
        val condition: String,
        val agent: String,
        val message: String,
        val score: Double
    )

    fun detectCrisis(text: String?): Boolean = !text.isNullOrEmpty() && CRISIS.containsMatchIn(text)

    /** JSON null and missing both mean [def] (Android's optString would return the text "null"). */
    private fun JSONObject.str(key: String, def: String): String = if (isNull(key)) def else optString(key, def)

    /** main.detect_focus_intent: true = focus on, false = off, null = not a focus command. */
    fun focusIntent(text: String): Boolean? {
        val t = text.lowercase()
        // Whole phrases only: "how's my focus?" / "my commute" must not silence the phone
        if (FOCUS_OFF.containsMatchIn(t)) return false
        if (FOCUS_ON.containsMatchIn(t)) return true
        return null
    }

    /**
     * Order: ghost mode → cooldown → route → agents → score.
     * (Snapshots carry no user text: crisis is handled where text exists — typed/spoken queries.)
     * @param stressHistory recent stress scores, newest first
     * @param lastCardAtMs when the last card was delivered (null = never)
     * @return null when nothing is evaluated (low battery or cooldown)
     */
    fun decide(ctx: JSONObject, stressHistory: List<Int>, lastCardAtMs: Long?, nowMs: Long): Decision? {
        val sensor = ctx.optJSONObject("sensor_data") ?: JSONObject()
        if (sensor.optDouble("battery_level", 100.0) < GHOST_BATTERY) return null
        if (lastCardAtMs != null && nowMs - lastCardAtMs < CARD_COOLDOWN_MS) return null

        val state = ctx.optJSONObject("user_state") ?: JSONObject()
        val (condition, chain) = route(ctx, sensor, state)
        val results = mutableMapOf<String, Map<String, Any?>>()
        for (agent in chain) {
            results[agent] = when (agent) {
                "emotion" -> emotion(sensor)
                "memory" -> mapOf("alignment_score" to 0.0) // no vector memory on the phone
                "wellbeing" -> wellbeing(state, stressHistory)
                "burnout" -> burnout(sensor, stressHistory)
                "notif" -> notif(sensor)
                "context" -> context(sensor)
                "task" -> task(sensor)
                else -> mapOf("candidates" to candidates(sensor, state, results))
            }
        }

        @Suppress("UNCHECKED_CAST")
        val cands = results["decision"]?.get("candidates") as List<Candidate>
        val memoryScore = memoryAlignment(results)
        var best: Candidate = cands.first()
        var bestScore = -1.0
        for (c in cands) {
            val s = scoreCandidate(c, sensor, state, memoryScore)
            if (s > bestScore) { bestScore = s; best = c }
        }
        return if (bestScore < SCORE_THRESHOLD) Decision(false, condition, best.agent, "", pyRound(bestScore, 1))
        else Decision(true, condition, best.agent, best.text, pyRound(bestScore, 1))
    }

    // ── routing (config.ROUTING_RULES, highest priority first) ───────────────────────────

    private fun route(ctx: JSONObject, sensor: JSONObject, state: JSONObject): Pair<String, List<String>> {
        val stress = state.optDouble("stress_score", 0.0)
        val notif = sensor.optDouble("notification_count", 0.0)
        val switches = sensor.optDouble("app_switches", 0.0)
        return when {
            stress >= 80 && switches >= 20 -> "burnout_risk" to listOf("wellbeing", "burnout", "decision")
            stress >= 65 -> "high_stress" to listOf("emotion", "memory", "wellbeing", "decision")
            notif >= 10 || switches >= 15 -> "notification_overload" to listOf("notif", "task", "emotion", "decision")
            sensor.has("location") && !sensor.isNull("location") -> "context_shift" to listOf("context", "memory", "decision")
            else -> "default" to listOf("task", "emotion", "decision")
        }
    }

    // ── agents ───────────────────────────────────────────────────────────────────────────

    private fun norm(v: Double, ceiling: Double) = pyRound(minOf(v / ceiling, 1.0) * 100, 2)

    /**
     * The ONE stress score (agents/emotion.py stress_score): only signals the phone really
     * measures. The phone sends it as user_state.stress_score and routes on it.
     */
    fun stressScore(sensor: JSONObject): Double {
        val cadence = sensor.optDouble("typing_cadence", 60.0) // absent = no typing observed
        return pyRound(
            (norm(sensor.optDouble("app_switches", 0.0), 30.0) * 0.30 +
             norm(sensor.optDouble("notification_count", 0.0), 20.0) * 0.30 +
             maxOf(0.0, 1.0 - cadence / 60.0) * 100 * 0.20 +
             norm(sensor.optDouble("screen_on_time", 0.0), 10800.0) * 0.20).coerceIn(0.0, 100.0),
            2
        )
    }

    private fun emotion(sensor: JSONObject): Map<String, Any?> {
        val composite = stressScore(sensor)
        val notif = sensor.optInt("notification_count", 0)
        val summary = when {
            composite < 40 -> "You seem calm. Carry on!"
            composite < 65 -> "You seem a bit busy. I'm keeping an eye out for you."
            composite < 85 -> if (notif >= 10)
                "You have $notif notifications piling up and your activity looks a bit scattered. Want me to help prioritise?"
                else "Looks like you're stressed. Want to prioritise your tasks?"
            else -> "You seem to be under intense pressure right now. Looks like a lot is happening — want to take a quick breath?"
        }
        return mapOf("summary" to summary)
    }

    private fun wellbeing(state: JSONObject, history: List<Int>): Map<String, Any?> {
        val stress = state.optDouble("stress_score", 0.0)
        val sustained = history.take(20).count { it >= 65 } >= 5
        var risk = when { stress >= 80 -> 3; stress >= 65 -> 2; stress >= 50 -> 1; else -> 0 }
        if (sustained) risk += 2
        val note = when {
            risk >= 6 -> "You've been under a lot of pressure lately. It's okay to step back — want me to clear your next hour?"
            sustained -> "You've been stressed for a while. Even a 5-minute break can reset your focus."
            else -> null
        }
        return mapOf("wellbeing_note" to note)
    }

    private fun burnout(sensor: JSONObject, history: List<Int>): Map<String, Any?> {
        val recent = history.take(50)
        val sustained = minOf(if (recent.isEmpty()) 0.0 else recent.sum().toDouble() / recent.size, 100.0)
        val workload = minOf(
            sensor.optDouble("app_switches", 0.0) / 30 * 40 +
            sensor.optDouble("notification_count", 0.0) / 20 * 30 +
            sensor.optDouble("screen_on_time", 0.0) / 60 / 240 * 30,
            100.0
        )
        val recovery = if (sensor.optBoolean("is_charging", false)) 0.0
            else maxOf(0.0, 100 - sensor.optDouble("battery_level", 100.0))
        val composite = pyRound((sustained * 0.40 + workload * 0.35 + recovery * 0.10).coerceIn(0.0, 100.0), 2)
        val (label, rec) = when {
            composite >= 80 -> "critical" to "Please prioritise rest. Consider blocking your calendar for tomorrow morning."
            composite >= 60 -> "high" to "You're burning through energy fast. A short break now will pay off."
            composite >= 40 -> "medium" to "Watch your workload — try to finish one thing before starting another."
            else -> "low" to "You're managing well. Keep it up!"
        }
        return mapOf("risk_label" to label, "recommendation" to rec)
    }

    private val APP_PRIORITY = mapOf(
        "phone" to 10, "messages" to 9, "whatsapp" to 8, "gmail" to 7, "calendar" to 7,
        "slack" to 6, "teams" to 6, "outlook" to 5,
        "instagram" to 2, "twitter" to 2, "youtube" to 1, "zomato" to 1, "flipkart" to 1, "amazon" to 1
    )

    private fun notif(sensor: JSONObject): Map<String, Any?> {
        val n = sensor.optInt("notification_count", 0)
        val apps = sensor.optJSONArray("notification_apps")
            ?.let { a -> List(a.length()) { a.get(it).toString() } }.orEmpty().distinct()
        val scores = apps.associateWith { APP_PRIORITY[it.lowercase().trim()] ?: 3 }
        val priority = scores.filterValues { it >= 7 }.keys
        val suppressed = scores.filterValues { it <= 3 }.keys
        val summary = when {
            n == 0 -> "No pending notifications."
            n < 5 -> "You have $n notification(s). Nothing urgent."
            suppressed.isNotEmpty() -> "$n notifications. Critical: ${priority.joinToString(", ").ifEmpty { "none" }}. " +
                "I can hold ${suppressed.size} low-priority ones for later."
            else -> "$n notifications waiting. Want me to batch the non-urgent ones?"
        }
        return mapOf("notification_count" to n, "summary" to summary)
    }

    private val QUIET_PLACES = setOf("library", "home") // context.py profiles with noise_level "low"

    private fun context(sensor: JSONObject): Map<String, Any?> {
        val location = sensor.str("location", "unknown").lowercase()
        val anomaly = if (location in QUIET_PLACES && sensor.optDouble("app_switches", 0.0) >= 10)
            "You seem unusually scattered for this environment." else null
        val battery = sensor.optDouble("battery_level", 100.0)
        val batteryNote = when {
            sensor.optBoolean("is_charging", false) -> null
            battery < 30 -> "Battery below 30%. Consider charging soon."
            else -> null
        }
        return mapOf("anomaly" to anomaly, "battery_note" to batteryNote)
    }

    private data class Suggestion(val type: String, val text: String)

    private fun task(sensor: JSONObject): Map<String, Any?> {
        val out = mutableListOf<Suggestion>()
        val n = sensor.optInt("notification_count", 0)
        if (n >= 5) out += Suggestion("BATCH_NOTIFICATIONS", "You have $n notifications. Want me to summarise them?")
        if (sensor.optDouble("app_switches", 0.0) >= 12)
            out += Suggestion("SUGGEST_FOCUS", "You've switched apps a lot. Want to lock in on one thing?")
        val screenMin = sensor.optDouble("screen_on_time", 0.0) / 60
        if (screenMin > 90)
            out += Suggestion("SUGGEST_BREAK", "You've been at it for ~${screenMin.toInt()} min. A short break might help.")
        return mapOf("suggestions" to out)
    }

    // ── decision (injection/decision.py) ───────────────────────────────────────────────────

    private data class Candidate(val text: String, val agent: String, val quality: Double, val intrusiveness: Double)

    private fun memoryAlignment(results: Map<String, Map<String, Any?>>) =
        results["memory"]?.get("alignment_score") as Double? ?: 50.0

    private fun candidates(
        sensor: JSONObject, state: JSONObject, results: Map<String, Map<String, Any?>>
    ): List<Candidate> {
        val stress = state.optDouble("stress_score", 0.0)
        val n = sensor.optDouble("notification_count", 0.0)
        val screen = sensor.optDouble("screen_on_time", 0.0)
        val mem = memoryAlignment(results)
        val out = mutableListOf<Candidate>()
        fun add(text: String, type: String, agent: String) {
            out += Candidate(text, agent, quality(type, stress, mem), intrusiveness(type, stress, n, screen))
        }

        @Suppress("UNCHECKED_CAST")
        (results["task"]?.get("suggestions") as List<Suggestion>?)?.forEach { add(it.text, it.type, "task") }
        (results["emotion"]?.get("summary") as String?)?.takeIf { it.isNotEmpty() }
            ?.let { add(it, "STRESS_CHECK_IN", "emotion") }
        (results["wellbeing"]?.get("wellbeing_note") as String?)?.let { add(it, "STRESS_CHECK_IN", "wellbeing") }
        results["burnout"]?.let { b ->
            if (b["risk_label"] in setOf("high", "critical")) add(b["recommendation"] as String, "SUGGEST_BREAK", "burnout")
        }
        results["notif"]?.let { r ->
            if ((r["notification_count"] as Int) >= 5) add(r["summary"] as String, "BATCH_NOTIFICATIONS", "notif")
        }
        results["context"]?.let { c ->
            (c["anomaly"] as String?)?.let { add(it, "SUGGEST_FOCUS", "context") }
            (c["battery_note"] as String?)?.let { add(it, "GENERIC", "context") }
        }
        if (out.isEmpty()) add("I'm here if you need anything.", "GENERIC", "decision")
        return out
    }

    private val SPECIFICITY = mapOf(
        "SUGGEST_BREAK" to 0.65, "SUGGEST_FOCUS" to 0.70, "BATCH_NOTIFICATIONS" to 0.60, "STRESS_CHECK_IN" to 0.72,
        "MEMORY_PROMPT" to 0.68, "GENERIC" to 0.40
    )
    private val BASE_INTRUSIVENESS = mapOf(
        "SUGGEST_BREAK" to 25.0, "SUGGEST_FOCUS" to 40.0, "BATCH_NOTIFICATIONS" to 35.0, "STRESS_CHECK_IN" to 30.0,
        "MEMORY_PROMPT" to 20.0, "GENERIC" to 50.0
    )

    private fun quality(type: String, stress: Double, mem: Double): Double {
        val base = (SPECIFICITY[type] ?: 0.50) * 100
        val bonus = when {
            type in setOf("STRESS_CHECK_IN", "SUGGEST_BREAK", "MEMORY_PROMPT") && stress >= 60 -> (stress - 60) * 0.3
            else -> 0.0
        }
        return pyRound(minOf(base + bonus + mem / 100 * 10, 100.0), 1)
    }

    private fun intrusiveness(type: String, stress: Double, n: Double, screenSec: Double): Double {
        val fatigue = minOf(maxOf(screenSec / 60 - 120, 0.0) * 0.1, 10.0)
        return pyRound(
            minOf((BASE_INTRUSIVENESS[type] ?: 50.0) + stress / 100 * 15 + minOf(n * 1.5, 15.0) + fatigue, 100.0), 1
        )
    }

    // ── scoring (fixed weights) ────────────────────────────────────────────────────────────

    private fun scoreCandidate(c: Candidate, sensor: JSONObject, state: JSONObject, memory: Double): Double {
        val battery = sensor.optDouble("battery_level", 100.0)
        val screenMin = sensor.optDouble("screen_on_time", 0.0) / 60
        val timing = pyRound((battery / 100 * 0.5 + maxOf(0.0, 1 - screenMin / 180) * 0.5) * 100, 1)
        return pyRound(
            minOf(state.optDouble("stress_score", 0.0), 100.0) * 0.30 +
            timing * 0.25 + memory * 0.20 + c.quality * 0.10 + (100 - c.intrusiveness) * 0.15,
            2
        )
    }

    /** Python's round(): exact binary value, half-to-even — keeps scores identical to the hub. */
    private fun pyRound(x: Double, digits: Int) =
        if (!x.isFinite()) 0.0 // NaN/Infinity from a malformed field must not drop the card
        else BigDecimal(x).setScale(digits, RoundingMode.HALF_EVEN).toDouble()
}
