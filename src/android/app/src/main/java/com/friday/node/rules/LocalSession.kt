package com.friday.node.rules

import org.json.JSONObject

/**
 * Per-device memory the hub keeps in SQLite (stress_history) and in the orchestrator
 * (_last_card_at), held on the phone so [LocalRules.decide] can run with no server.
 */
class LocalSession {
    /** Newest first, like stress_history ORDER BY timestamp DESC. */
    private val stressHistory = ArrayDeque<Int>()
    private var lastCardAtMs: Long? = null

    @Synchronized fun recentStress(): List<Int> = stressHistory.toList()

    /** Snapshots sent to the hub still count, so sustained-stress rules see the whole day. */
    @Synchronized fun recordStress(ctx: JSONObject) {
        stressHistory.addFirst(ctx.optJSONObject("user_state")?.optInt("stress_score", 0) ?: 0)
        while (stressHistory.size > 50) stressHistory.removeLast()
    }

    @Synchronized
    fun evaluate(ctx: JSONObject, nowMs: Long = System.currentTimeMillis()): LocalRules.Decision? {
        val d = LocalRules.decide(ctx, stressHistory.toList(), lastCardAtMs, nowMs) ?: return null
        // The hub records stress for every evaluated decision (log_kpi), silenced or not
        recordStress(ctx)
        if (d.delivered) lastCardAtMs = nowMs
        return d
    }
}
