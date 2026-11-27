package com.friday.node.data.remote

import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.media.MediaRecorder
import android.os.Build
import android.util.Log
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString.Companion.toByteString
import org.json.JSONObject
import java.io.File
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.launch

enum class VoiceState {
    IDLE,
    RECORDING,
    TRANSCRIBING,
    RESPONDING,
    ERROR
}

class VoiceAssistantManager(context: Context) {
    // Application context: background answers must not keep the Activity alive after it closes
    private val context: Context = context.applicationContext
    // Owned scope so cancel() really stops an answer that is still being generated
    private val scope = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.SupervisorJob() + kotlinx.coroutines.Dispatchers.Default)
    private val TAG = "FRIDAY_VoiceAssistant"
    
    var state = VoiceState.IDLE
        private set
        
    var lastTranscript = ""
        private set
        
    var lastResponse = ""
        private set
        
    var lastError = ""
        private set

    // Callbacks for UI updates
    var onStateChanged: ((VoiceState) -> Unit)? = null
    var onResultReceived: ((transcript: String, response: String) -> Unit)? = null
    var onErrorOccurred: ((String) -> Unit)? = null
    /** Text so far while the on-device LLM is still writing the answer. */
    var onPartialResponse: ((String) -> Unit)? = null

    // On-device speech-to-text: no audio upload, no ffmpeg/whisper round trip on the hub
    private var recognizer: SpeechRecognizer? = null
    private val onDeviceSttAvailable: Boolean
        get() = Build.VERSION.SDK_INT >= Build.VERSION_CODES.S &&
                SpeechRecognizer.isOnDeviceRecognitionAvailable(context)

    private var mediaRecorder: MediaRecorder? = null
    private var audioFile: File? = null
    private var webSocket: WebSocket? = null
    
    private val client = OkHttpClient.Builder()
        .readTimeout(30, TimeUnit.SECONDS)
        .writeTimeout(30, TimeUnit.SECONDS)
        .connectTimeout(10, TimeUnit.SECONDS)
        .build()

    fun startRecording() {
        if (state != VoiceState.IDLE) return
        
        lastError = ""
        lastTranscript = ""
        lastResponse = ""

        if (onDeviceSttAvailable) {
            startOnDeviceRecognition()
            return
        }

        // Fallback: record audio and let whisper.cpp on the hub transcribe it
        // 1. Prepare file
        audioFile = File(context.cacheDir, "friday_voice_temp.aac")
        if (audioFile?.exists() == true) {
            audioFile?.delete()
        }

        // 2. Initialize MediaRecorder
        try {
            val recorder = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                MediaRecorder(context)
            } else {
                @Suppress("DEPRECATION")
                MediaRecorder()
            }
            
            recorder.apply {
                setAudioSource(MediaRecorder.AudioSource.MIC)
                setOutputFormat(MediaRecorder.OutputFormat.MPEG_4)
                setAudioEncoder(MediaRecorder.AudioEncoder.AAC)
                setAudioSamplingRate(16000)
                setAudioChannels(1)
                setOutputFile(audioFile!!.absolutePath)
                prepare()
                start()
            }
            mediaRecorder = recorder
            updateState(VoiceState.RECORDING)
            Log.i(TAG, "Audio recording started: ${audioFile!!.absolutePath}")
        } catch (e: Exception) {
            Log.e(TAG, "Failed to start MediaRecorder: ${e.message}", e)
            handleFailure("Microphone initialization failed: ${e.localizedMessage}")
        }
    }

    fun stopRecordingAndTranscribe() {
        if (state != VoiceState.RECORDING) return

        recognizer?.let {
            // Final result arrives in onResults()
            updateState(VoiceState.TRANSCRIBING)
            it.stopListening()
            return
        }
        
        // Stop recording
        try {
            mediaRecorder?.apply {
                stop()
                release()
            }
            mediaRecorder = null
            Log.i(TAG, "Audio recording stopped successfully.")
        } catch (e: Exception) {
            Log.e(TAG, "Failed to stop MediaRecorder: ${e.message}", e)
            mediaRecorder = null
        }

        val file = audioFile
        if (file == null || !file.exists() || file.length() == 0L) {
            handleFailure("Audio recording was empty.")
            return
        }

        // Connect and send
        updateState(VoiceState.TRANSCRIBING)
        connectAndStreamAudio(file)
    }

    fun sendTextQuery(queryText: String) {
        if (state != VoiceState.IDLE) return
        
        lastError = ""
        lastTranscript = ""
        lastResponse = ""
        runTextQuery(queryText)
    }

    /** Must run on the main thread (SpeechRecognizer requirement). */
    private fun startOnDeviceRecognition() {
        val r = SpeechRecognizer.createOnDeviceSpeechRecognizer(context)
        r.setRecognitionListener(object : RecognitionListener {
            override fun onResults(results: Bundle?) {
                val text = results?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)?.firstOrNull().orEmpty()
                releaseRecognizer()
                if (text.isBlank()) handleFailure("I didn't catch that. Try again.") else runTextQuery(text)
            }
            override fun onPartialResults(partialResults: Bundle?) {
                partialResults?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
                    ?.firstOrNull()?.let { lastTranscript = it }
            }
            override fun onError(error: Int) {
                releaseRecognizer()
                handleFailure(
                    if (error == SpeechRecognizer.ERROR_NO_MATCH || error == SpeechRecognizer.ERROR_SPEECH_TIMEOUT)
                        "I didn't catch that. Try again." else "Speech recognition error ($error)."
                )
            }
            override fun onReadyForSpeech(params: Bundle?) {}
            override fun onBeginningOfSpeech() {}
            override fun onRmsChanged(rmsdB: Float) {}
            override fun onBufferReceived(buffer: ByteArray?) {}
            override fun onEndOfSpeech() { if (state == VoiceState.RECORDING) updateState(VoiceState.TRANSCRIBING) }
            override fun onEvent(eventType: Int, params: Bundle?) {}
        })
        recognizer = r
        r.startListening(Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
            putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, true)
        })
        updateState(VoiceState.RECORDING)
        Log.i(TAG, "On-device speech recognition started.")
    }

    private fun releaseRecognizer() {
        recognizer?.destroy()
        recognizer = null
    }

    private fun runTextQuery(queryText: String) {
        updateState(VoiceState.TRANSCRIBING)
        // Crisis help must not depend on the hub, a stale connection or a failing socket
        if (com.friday.node.rules.LocalRules.detectCrisis(queryText)) {
            answerLocally(queryText)
            return
        }

        val voiceUrl = WebSocketManager.getInstance().getVoiceWebSocketUrl()
        if (voiceUrl == null || !WebSocketManager.getInstance().isConnected()) {
            answerLocally(queryText) // no hub: crisis check, commands and answers all run on the phone
            return
        }

        Log.i(TAG, "Connecting to voice socket for text query: $voiceUrl")
        val request = Request.Builder()
            .url(voiceUrl)
            .header("ngrok-skip-browser-warning", "true")
            .build()
        
        webSocket = client.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                Log.i(TAG, "Voice WebSocket connection opened for text query.")
                
                // 1. Send start control message specifying format text
                val ts = System.currentTimeMillis()
                val startMsg = JSONObject().apply {
                    put("type", "voice_start")
                    put("format", "text")
                    put("ts", ts)
                }.also { signVoiceStart(it, ts) }
                webSocket.send(startMsg.toString())
                
                // 2. Send end control message carrying the text query
                val endMsg = JSONObject().apply {
                    put("type", "voice_end")
                    put("text", queryText)
                }
                webSocket.send(endMsg.toString())
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                Log.i(TAG, "Received text query response: $text")
                try {
                    val json = JSONObject(text)
                    val type = json.optString("type", "")
                    if (type == "VOICE_TRANSCRIPTION") {
                        val error = json.optString("error", "")
                        if (error.isNotEmpty()) {
                            answerLocally(queryText) // hub couldn't answer: the phone can
                        } else {
                            deliverResult(json)
                        }
                    } else if (type == "VOICE_ERROR") {
                        answerLocally(queryText)
                    }
                } catch (e: Exception) {
                    Log.e(TAG, "Failed to parse message: ${e.message}")
                    handleFailure("Invalid backend format.")
                } finally {
                    webSocket?.close(1000, "Normal closure")
                }
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                Log.e(TAG, "Voice WebSocket failure: ${t.message}", t)
                answerLocally(queryText) // "connected" can be stale: fall back to the phone
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                Log.i(TAG, "Voice WebSocket closed: $code / $reason")
            }
        })
    }

    private fun connectAndStreamAudio(file: File) {
        val voiceUrl = WebSocketManager.getInstance().getVoiceWebSocketUrl()
        if (voiceUrl == null) {
            handleFailure("Not connected to FRIDAY Hub. Check network.")
            return
        }

        Log.i(TAG, "Connecting to voice socket: $voiceUrl")
        val request = Request.Builder()
            .url(voiceUrl)
            .header("ngrok-skip-browser-warning", "true")
            .build()
        
        webSocket = client.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                Log.i(TAG, "Voice WebSocket connection opened.")
                
                // 1. Send start control message
                val ts = System.currentTimeMillis()
                val startMsg = JSONObject().apply {
                    put("type", "voice_start")
                    put("format", "aac")
                    put("ts", ts)
                }.also { signVoiceStart(it, ts) }
                webSocket.send(startMsg.toString())
                
                // 2. Read file bytes and send binary
                try {
                    val bytes = file.readBytes()
                    Log.i(TAG, "Streaming audio payload size: ${bytes.size} bytes")
                    webSocket.send(bytes.toByteString())
                } catch (e: Exception) {
                    Log.e(TAG, "Failed to read/send audio bytes: ${e.message}")
                    webSocket.close(1011, "Failed to read audio file")
                    handleFailure("Failed to send audio data.")
                    return
                }

                // 3. Send end control message
                val endMsg = JSONObject().apply {
                    put("type", "voice_end")
                }
                webSocket.send(endMsg.toString())
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                Log.i(TAG, "Received voice response: $text")
                try {
                    val json = JSONObject(text)
                    val type = json.optString("type", "")
                    if (type == "VOICE_TRANSCRIPTION") {
                        val error = json.optString("error", "")
                        if (error.isNotEmpty()) {
                            handleFailure("Transcription error: $error")
                        } else {
                            deliverResult(json)
                        }
                    } else if (type == "VOICE_ERROR") {
                        val error = json.optString("error", "")
                        handleFailure("Hub error: $error")
                    }
                } catch (e: Exception) {
                    Log.e(TAG, "Failed to parse message: ${e.message}")
                    handleFailure("Invalid backend format.")
                } finally {
                    webSocket?.close(1000, "Normal closure")
                }
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                Log.e(TAG, "Voice WebSocket failure: ${t.message}", t)
                handleFailure("Failed to connect to Voice Engine: ${t.message}")
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                Log.i(TAG, "Voice WebSocket closed: $code / $reason")
            }
        })
    }

    fun cancel() {
        scope.coroutineContext[kotlinx.coroutines.Job]?.children?.forEach { it.cancel() }
        releaseRecognizer()
        try {
            mediaRecorder?.apply {
                stop()
                release()
            }
        } catch (e: Exception) {}
        mediaRecorder = null
        
        webSocket?.close(1000, "Canceled by user")
        webSocket = null
        
        updateState(VoiceState.IDLE)
    }

    private val mainHandler = android.os.Handler(android.os.Looper.getMainLooper())

    private fun onMain(block: () -> Unit) {
        if (android.os.Looper.myLooper() == android.os.Looper.getMainLooper()) block() else mainHandler.post(block)
    }

    private fun updateState(newState: VoiceState) {
        state = newState
        onMain { onStateChanged?.invoke(newState) }
    }

    private fun handleFailure(msg: String) {
        lastError = msg
        updateState(VoiceState.ERROR)
        onMain { onErrorOccurred?.invoke(msg) }
    }

    /** voice_start is signed with this device's own key over "voice_start:<device_id>:<ts>". */
    private fun signVoiceStart(msg: JSONObject, ts: Long) {
        val paired = PairingManager.current(context) ?: return // unpaired: the hub replies Unauthorized
        msg.put("device_id", paired.deviceId)
        msg.put("sig", PairingCrypto.sign(paired.secret, "voice_start:${paired.deviceId}:$ts"))
    }

    /**
     * Shows the hub's answer, or — for open-ended questions — generates it with the
     * on-device LLM from the prompt the hub prepared. The hub's text is the fallback
     * when no model is installed.
     */
    private fun deliverResult(json: JSONObject) {
        lastTranscript = json.optString("text", "")
        val hubText = json.optString("response", "")
        val localPrompt = json.optString("local_llm_prompt", "")
        if (localPrompt.isEmpty()) {
            finish(hubText)
            return
        }
        scope.launch {
            finish(streamAnswer(localPrompt, hubText))
        }
    }

    private fun finish(reply: String) {
        lastResponse = reply
        updateState(VoiceState.RESPONDING)
        val transcript = lastTranscript
        onMain { onResultReceived?.invoke(transcript, reply) }
    }

    /** Gemma within its budget; on timeout keep what it already wrote, else the rule text. */
    private suspend fun streamAnswer(prompt: String, fallback: String): String {
        // Never load the model inside a query's budget; this one uses what's loaded (or the rules)
        com.friday.node.utils.LocalFallbackEngine.initializeInBackground(context)
        val partialSoFar = java.util.concurrent.atomic.AtomicReference("")
        val delivered = java.util.concurrent.atomic.AtomicBoolean(false)
        val full = com.friday.node.utils.LocalFallbackEngine.answer(prompt) { partial ->
            // A timed-out run keeps generating in the background: don't let it overwrite the final answer
            if (!delivered.get()) { partialSoFar.set(partial); onMain { if (!delivered.get()) onPartialResponse?.invoke(partial) } }
        }
        delivered.set(true)
        return full ?: partialSoFar.get().trim().takeIf { it.isNotEmpty() }?.let { "$it…" } ?: fallback
    }

    private fun answerLocally(query: String) {
        lastTranscript = query
        scope.launch {
            val rules = com.friday.node.rules.LocalRules
            val reply = if (rules.detectCrisis(query)) {
                WebSocketManager.getInstance().postCrisisNotification(context, rules.CRISIS_MESSAGE)
                rules.CRISIS_MESSAGE
            } else when (rules.focusIntent(query)) {
                true, false -> {
                    val on = rules.focusIntent(query) == true
                    // Only claim it if FRIDAY's notification listener (which applies it) is enabled
                    if (!androidx.core.app.NotificationManagerCompat.getEnabledListenerPackages(context).contains(context.packageName)) {
                        "I can't change notifications because FRIDAY's notification access is off. Turn it on in your phone's notification access settings."
                    } else {
                        setFocusMode(on)
                        if (on) "Switching your phone to priority-only notifications. Say 'end focus' to turn it off."
                        else "Focus mode is off; all notifications are back on."
                    }
                }
                null -> streamAnswer(
                    "You are FRIDAY, a warm, concise assistant on the user's phone. Answer in 1 or 2 short " +
                        "sentences. Never claim you performed an action.\n\nUser: $query",
                    if (com.friday.node.utils.LocalFallbackEngine.isModelLoaded)
                        "I can't reach your hub and the on-device model didn't answer in time. I can still turn focus mode on or off."
                    else
                        "I can't reach your hub and no on-device model is installed yet. I can still turn focus mode on or off."
                )
            }
            finish(reply)
        }
    }

    /** Same broadcast the hub's FOCUS_MODE command triggers; the notification listener applies it. */
    private fun setFocusMode(enabled: Boolean) {
        com.friday.node.AppEvents.post(Intent(com.friday.node.AppEvents.FOCUS_MODE).apply {
            setPackage(context.packageName)
            putExtra("enabled", enabled)
        })
    }
}
