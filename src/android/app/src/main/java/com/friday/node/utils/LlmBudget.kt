package com.friday.node.utils

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.async
import kotlinx.coroutines.selects.select
import kotlinx.coroutines.withTimeoutOrNull
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Latency budget for on-device generation. Returns null — "use the rules instead" — when the
 * model is busy, fails, produces no first token within [firstTokenMs], or misses [totalMs].
 * MediaPipe generation can't be cancelled, so a run that misses its budget keeps going in
 * [scope] and the model stays busy until it ends: two generations never run at once, and
 * callers fall back instead of queueing.
 */
class LlmBudget(private val scope: CoroutineScope) {
    private val busy = AtomicBoolean(false)
    val isBusy: Boolean get() = busy.get()

    suspend fun run(
        totalMs: Long,
        firstTokenMs: Long = totalMs,
        block: suspend (firstToken: () -> Unit) -> String?
    ): String? {
        if (!busy.compareAndSet(false, true)) return null
        val started = CompletableDeferred<Unit>()
        val t0 = System.currentTimeMillis()
        val job = scope.async {
            try { block { started.complete(Unit) } } catch (e: Throwable) { null } finally { busy.set(false) }
        }
        // A stuck or overloaded model is detected at the first-token deadline, not the total one
        withTimeoutOrNull(firstTokenMs) { select<Unit> { started.onAwait {}; job.onAwait {} } } ?: return null
        return withTimeoutOrNull((totalMs - (System.currentTimeMillis() - t0)).coerceAtLeast(1)) { job.await() }
    }
}
