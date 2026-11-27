package com.friday.node.rules

import org.json.JSONObject
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * Guards architecture finding #2: rules must never depend on fields the phone doesn't send.
 * Source-level check (the builder needs a real Android device to run).
 * Working directory for unit tests is src/android/app.
 */
class ContextContractTest {
    private val schema = JSONObject(File("../../schema/context_object.schema.json").readText())
    private fun schemaKeys(section: String) =
        schema.getJSONObject("properties").getJSONObject(section).getJSONObject("properties").keys().asSequence().toSet()

    private val builderSrc = File("src/main/java/com/friday/node/data/remote/ContextObjectBuilder.kt").readText()
    private val rulesSrc = File("src/main/java/com/friday/node/rules/LocalRules.kt").readText()

    /** Keys put inside the `put("<section>", JSONObject().apply { ... })` block. */
    private fun builderKeys(section: String): Set<String> {
        val start = builderSrc.indexOf("put(\"$section\", JSONObject().apply {")
        require(start >= 0) { "builder has no $section block" }
        var depth = 0
        var i = builderSrc.indexOf('{', start)
        val begin = i
        while (true) { if (builderSrc[i] == '{') depth++; if (builderSrc[i] == '}') { depth--; if (depth == 0) break }; i++ }
        return Regex("""put\("([a-z_]+)"""").findAll(builderSrc.substring(begin, i)).map { it.groupValues[1] }.toSet()
    }

    private val rulesSensorKeys = Regex("""sensor\.(?:opt\w+|str|has|isNull)\("([a-z_]+)"""")
        .findAll(rulesSrc).map { it.groupValues[1] }.toSet()

    @Test
    fun phoneSendsOnlySchemaFields() {
        for (section in listOf("metadata", "user_state", "sensor_data")) {
            val extra = builderKeys(section) - schemaKeys(section)
            assertTrue("$section fields not in schema: $extra", extra.isEmpty())
        }
    }

    @Test
    fun everySensorFieldTheRulesReadIsSentByThePhone() {
        val missing = rulesSensorKeys - builderKeys("sensor_data")
        assertTrue("rules read fields the phone never sends: $missing", missing.isEmpty())
    }
}
