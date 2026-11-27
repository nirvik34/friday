package com.friday.node.rules

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class LlmOutputGuardTest {
    private val src = "You've been stressed for a while. Even a 5-minute break can reset your focus."

    @Test fun keepsAPlainRewrite() =
        assertEquals("A short break could help you reset.", LlmOutputGuard.clean("A short break could help you reset.", src))

    @Test fun stripsChattyPreambleAndQuotes() =
        assertEquals("Take five, you've earned it.", LlmOutputGuard.clean("Sure! Here's a warmer version: \"Take five, you've earned it.\"", src))

    @Test fun rejectsClaimedActions() =
        assertNull(LlmOutputGuard.clean("I've cleared your next hour so you can rest.", src))

    @Test fun rejectsNewPhoneNumbersAndLinks() {
        assertNull(LlmOutputGuard.clean("Call 1800-555-0199 about your bank.", "3 messages from bank"))
        assertNull(LlmOutputGuard.clean("Check www.example.com now.", src))
    }

    @Test fun allowsNumbersThatAreInTheSource() =
        assertEquals("Even 5 minutes away helps.", LlmOutputGuard.clean("Even 5 minutes away helps.", src))

    @Test fun rejectsEmptyAndRambling() {
        assertNull(LlmOutputGuard.clean("   ", src))
        assertNull(LlmOutputGuard.clean("word ".repeat(120), src))
    }
}
