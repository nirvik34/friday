package com.friday.node.rules

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class LocalSessionTest {
    private fun ctx(stress: Int, notif: Int = 15, text: String? = null) = JSONObject().apply {
        put("user_state", JSONObject().put("stress_score", stress))
        put("sensor_data", JSONObject().put("battery_level", 90).put("notification_count", notif))
        text?.let { put("text_input", it) }
    }

    @Test
    fun secondCardInsideCooldownIsSuppressed() {
        val s = LocalSession()
        val first = s.evaluate(ctx(90), nowMs = 1_000_000)
        assertTrue(first!!.delivered)
        assertNull(s.evaluate(ctx(90), nowMs = 1_000_000 + 60_000))
        assertTrue(s.evaluate(ctx(90), nowMs = 1_000_000 + 601_000)!!.delivered)
    }

    @Test
    fun snapshotTextIsIgnoredCrisisLivesInTheQueryPath() {
        // v2 snapshots carry no user text; a stray text_input must not create a crisis card
        val d = LocalSession().evaluate(ctx(20, notif = 0, text = "i want to die"), 1_000)
        assertTrue(d == null || d.condition != "crisis")
    }

    @Test
    fun evaluatedStressFeedsTheSustainedStressRule() {
        val s = LocalSession()
        var t = 0L
        repeat(5) { s.evaluate(ctx(70, notif = 0), t); t += 700_000 } // 5 high readings, each evaluated
        assertTrue(s.recentStress().take(5).all { it == 70 })
    }

    @Test
    fun focusIntentMatchesHubPhrases() {
        assertEquals(true, LocalRules.focusIntent("please mute everything"))
        assertEquals(true, LocalRules.focusIntent("turn on do not disturb"))
        assertEquals(false, LocalRules.focusIntent("unmute please"))
        assertEquals(false, LocalRules.focusIntent("end focus mode"))
        assertNull(LocalRules.focusIntent("how is my focus today"))
        assertNull(LocalRules.focusIntent("how long is my commute?"))
    }

    @Test
    fun onlineSnapshotsFeedLocalStressHistory() {
        val s = LocalSession()
        repeat(3) { s.recordStress(ctx(72)) }
        assertEquals(listOf(72, 72, 72), s.recentStress())
    }
}
