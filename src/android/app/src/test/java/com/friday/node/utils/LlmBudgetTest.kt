package com.friday.node.utils

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class LlmBudgetTest {
    private val budget = LlmBudget(CoroutineScope(SupervisorJob() + Dispatchers.Default))

    @Test
    fun fastGenerationReturnsItsText() = runBlocking {
        assertEquals("hi", budget.run(500) { delay(20); "hi" })
    }

    @Test
    fun slowGenerationTimesOutWithinBudget() = runBlocking {
        val t0 = System.currentTimeMillis()
        assertNull(budget.run(100) { delay(1_000); "late" })
        assertTrue("returned after ${System.currentTimeMillis() - t0} ms", System.currentTimeMillis() - t0 < 400)
    }

    @Test
    fun busyModelFallsBackImmediatelyUntilTheTimedOutRunFinishes() = runBlocking {
        assertNull(budget.run(50) { delay(400); "late" })      // keeps running in the background
        val t0 = System.currentTimeMillis()
        assertNull(budget.run(2_000) { "second" })             // must not start a 2nd generation
        assertTrue(System.currentTimeMillis() - t0 < 100)
        delay(500)                                              // first run has finished now
        assertEquals("third", budget.run(500) { "third" })
    }

    @Test
    fun failingGenerationIsNullAndReleasesTheModel() = runBlocking {
        assertNull(budget.run(500) { throw IllegalStateException("native crash") })
        assertEquals("ok", budget.run(500) { "ok" })
    }

    @Test
    fun noFirstTokenInTimeFallsBackFast() = runBlocking {
        val t0 = System.currentTimeMillis()
        // Model never produces a token: give up at the first-token deadline, not the total
        assertNull(budget.run(totalMs = 5_000, firstTokenMs = 100) { _ -> delay(3_000); "late" })
        assertTrue("took ${System.currentTimeMillis() - t0} ms", System.currentTimeMillis() - t0 < 400)
    }

    @Test
    fun earlyFirstTokenGetsTheFullTotalBudget() = runBlocking {
        val r = budget.run(totalMs = 1_000, firstTokenMs = 100) { firstToken ->
            delay(30); firstToken(); delay(300); "done"   // finishes after the first-token deadline
        }
        assertEquals("done", r)
    }
}
