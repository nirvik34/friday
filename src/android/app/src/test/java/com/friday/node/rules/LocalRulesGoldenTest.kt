package com.friday.node.rules

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.OffsetDateTime

/**
 * golden_rules.json is the frozen behavioural spec of the decision pipeline. It was produced by
 * the hub's Python pipeline before the phone became the only decider (that code is deleted).
 * A deliberate rule change means updating these vectors in the same change.
 */
class LocalRulesGoldenTest {

    private val golden = JSONObject(
        javaClass.classLoader!!.getResource("golden_rules.json")!!.readText()
    )
    private val nowMs = OffsetDateTime.parse(golden.getString("now")).toInstant().toEpochMilli()

    @Test
    fun matchesHubOnEveryGoldenCase() {
        val cases = golden.getJSONArray("cases")
        val failures = mutableListOf<String>()
        for (i in 0 until cases.length()) {
            val c = cases.getJSONObject(i)
            val history = c.getJSONArray("stress_history").let { a -> List(a.length()) { a.getInt(it) } }
            val lastCardAt = if (c.isNull("last_card_age_s")) null else nowMs - c.getLong("last_card_age_s") * 1000
            val exp = c.getJSONObject("expected")
            val got = LocalRules.decide(c.getJSONObject("context"), history, lastCardAt, nowMs)
            try {
                if (exp.optBoolean("skipped")) {
                    assertNull("case $i should be skipped", got)
                    continue
                }
                requireNotNull(got) { "case $i unexpectedly skipped" }
                assertEquals("case $i delivered", !exp.getBoolean("silenced"), got.delivered)
                assertEquals("case $i agent", exp.getString("agent"), got.agent)
                assertEquals("case $i score", exp.getDouble("score"), got.score, 0.051)
                if (got.delivered) {
                    assertEquals("case $i condition", exp.getString("condition"), got.condition)
                    assertEquals("case $i message", exp.getString("message"), got.message)
                }
            } catch (e: AssertionError) {
                failures += e.message ?: "case $i"
            }
        }
        assertTrue("${failures.size}/${cases.length()} mismatches, first: ${failures.take(5)}", failures.isEmpty())
    }

    @Test
    fun crisisPhrasesMatchHubRegex() {
        listOf("I want to kill myself", "there's no point in living", "I've been self-harming")
            .forEach { assertTrue(it, LocalRules.detectCrisis(it)) }
        listOf("there's no point in this meeting", "this bug is killing me", "")
            .forEach { assertTrue(it, !LocalRules.detectCrisis(it)) }
    }
}
