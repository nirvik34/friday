package com.friday.node

import android.content.Intent
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.channels.BufferOverflow
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.filter
import kotlinx.coroutines.launch

/**
 * In-process event bus for app-internal signals (replaces sendBroadcast for these actions).
 * Nothing leaves the process, so other installed apps can neither read nor forge them —
 * the problem implicit broadcasts caused. Events keep their Intent shape so receivers' code
 * is unchanged; action names are constants below instead of strings scattered in the app.
 */
object AppEvents {
    const val ACTION_RECEIVED = "com.friday.node.ACTION_RECEIVED"
    const val TRIGGER_CONTEXT_PUSH = "com.friday.node.TRIGGER_CONTEXT_PUSH"
    const val CONNECTION_STATE_CHANGED = "com.friday.node.CONNECTION_STATE_CHANGED"
    const val FOCUS_MODE = "com.friday.node.FOCUS_MODE"
    const val BATTERY_MODE_CHANGED = "com.friday.node.BATTERY_MODE_CHANGED"
    const val TYPING_CADENCE_DETECTED = "com.friday.node.TYPING_CADENCE_DETECTED"
    const val NOTIFICATION_INTERCEPTED = "com.friday.node.NOTIFICATION_INTERCEPTED"
    const val INACTIVITY_DIGEST_RECEIVED = "com.friday.node.INACTIVITY_DIGEST_RECEIVED"
    const val APP_SWITCH_DETECTED = "com.friday.node.APP_SWITCH_DETECTED"
    const val LOCATION_CHANGED = "com.friday.node.LOCATION_CHANGED"

    private val flow = MutableSharedFlow<Intent>(extraBufferCapacity = 64, onBufferOverflow = BufferOverflow.DROP_OLDEST)

    fun post(intent: Intent) { flow.tryEmit(intent) }

    /** Deliver matching events on the main thread (like a receiver) until [scope] ends. */
    fun subscribe(scope: CoroutineScope, actions: Set<String>, handler: (Intent) -> Unit): Job =
        scope.launch(Dispatchers.Main) { flow.filter { it.action in actions }.collect { handler(it) } }
}
