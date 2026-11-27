package com.friday.node.rules

/**
 * Checks what the on-device LLM wrote before the user sees it as FRIDAY's words.
 * null = discard it and show the deterministic text instead.
 */
object LlmOutputGuard {
    private const val MAX_CHARS = 280
    private val PREAMBLE = Regex(
        "^(sure|okay|ok|of course|certainly|absolutely)?[!,.]*\\s*(here('s| is)[^:\\n]*:)?\\s*",
        RegexOption.IGNORE_CASE
    )
    // FRIDAY's rule text offers ("want me to clear your next hour?"); the model must not claim it acted
    private val ACTION_CLAIM = Regex(
        "\\bI(?:'ve| have| just| will|'ll)?\\s+(?:already\\s+)?(muted|silenced|cleared|scheduled|sent|called|booked|" +
        "blocked|turned|set|cancel+ed|moved|deleted|enabled|disabled|paused|snoozed|archived|replied|texted|emailed)\\b",
        RegexOption.IGNORE_CASE
    )
    private val LINK = Regex("https?://|www\\.", RegexOption.IGNORE_CASE)
    private val NUMBER = Regex("\\d+")

    fun clean(output: String?, source: String): String? {
        val text = output.orEmpty().trim().replaceFirst(PREAMBLE, "").trim().trim('"', '“', '”', '\'').trim()
        return when {
            text.isEmpty() || text.length > MAX_CHARS -> null
            ACTION_CLAIM.containsMatchIn(text) -> null
            LINK.containsMatchIn(text) -> null
            // Numbers (phone numbers, amounts, times) must come from the input, never be invented
            NUMBER.findAll(text).any { it.value !in source } -> null
            else -> text
        }
    }
}
