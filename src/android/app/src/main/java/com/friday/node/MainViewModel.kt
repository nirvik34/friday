package com.friday.node

import android.accessibilityservice.AccessibilityService
import android.content.BroadcastReceiver
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.net.Uri
import android.os.Build
import android.os.Bundle
import androidx.lifecycle.lifecycleScope
import android.provider.Settings
import android.text.TextUtils
import android.util.Log
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.filled.Home
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.animation.Crossfade
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.tween
import androidx.compose.animation.core.RepeatMode
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Info
import androidx.compose.material.icons.filled.Notifications
import androidx.compose.material.icons.filled.Star
import androidx.compose.material.icons.filled.Mic
import androidx.compose.material.icons.filled.Warning
import androidx.compose.material.icons.filled.Build
import androidx.compose.material.icons.filled.Phone
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Delete
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.drawscope.Stroke
import com.friday.node.data.local.RoomDatabase
import com.friday.node.data.remote.WebSocketManager
import com.friday.node.data.remote.VoiceAssistantManager
import com.friday.node.data.remote.VoiceState
import com.friday.node.service.FRIDAYForegroundService
import com.friday.node.utils.BatteryOptimizer
import com.friday.node.utils.LocalFallbackEngine
import com.friday.node.config.OnboardingConfigManager
import com.friday.node.data.remote.OnboardingService
import com.friday.node.onboarding.viewmodel.OnboardingViewModel
import com.friday.node.onboarding.viewmodel.OnboardingViewModelFactory
import com.friday.node.onboarding.ui.screens.OnboardingScreen
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import androidx.compose.ui.res.stringResource
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import org.json.JSONObject
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.lifecycle.ViewModel

/** All of MainActivity's screen state (moved out of the Activity so it survives configuration changes). */
class MainViewModel : ViewModel() {
    val showProactiveOverlay = mutableStateOf(false)
    val assistantState = mutableStateOf(VoiceState.IDLE)
    val transcriptText = mutableStateOf("")
    val assistantResponse = mutableStateOf("")
    val errorMessage = mutableStateOf("")
    val connectionStatus = mutableStateOf("Searching for Hub...")
    val isConnected = mutableStateOf(false)
    val stressScore = mutableStateOf(0)
    val appSwitchesCount = mutableStateOf(0)
    val averageTypingCadenceMs = mutableStateOf(0L)
    val notificationsCount = mutableStateOf(0)
    val bufferedEventsCount = mutableStateOf(0)
    val recentApp = mutableStateOf("None")
    val lastNotification = mutableStateOf("No notifications yet")
    val wellbeingPrompt = mutableStateOf("FRIDAY ready. Baseline tracking active.")
    var lastPromptUpdateTimeMs = 0L
    val isGhostMode = mutableStateOf(false)
    val activeActionCard = mutableStateOf<JSONObject?>(null)
    val isMemoryMomentDismissed = mutableStateOf(false)
    val userName = mutableStateOf("")
    val userRole = mutableStateOf("")
    val productivityPercentage = mutableStateOf("Learning...")
    val peakFocusTime = mutableStateOf("Learning...")
    val stressSpikeTime = mutableStateOf("None")
    val focusPercentage = mutableStateOf("Learning...")
    val focusImprovementPercent = mutableStateOf("0%")
    val confidencePercentage = mutableStateOf("Learning...")
    val memoryMatchPercentage = mutableStateOf("Learning...")
    var sessionStartTimeMs = System.currentTimeMillis()
    val focusTimeDisplay = mutableStateOf("0s")
    val locationState = mutableStateOf("home")
    val isLaptopConnected = mutableStateOf(false)
    val attentionTasks = mutableStateListOf<JSONObject>()
    val timelineEvents = mutableStateListOf<TimelineEvent>()
    val activityIntensities = mutableStateListOf<Float>().apply { repeat(16) { add(0.02f) } }
    val recentLaptopSites = mutableStateListOf<Triple<String, String, String>>()
    val lastDeviceSwitchSite = mutableStateOf<String?>(null)
    val activeTaskName = mutableStateOf("")
    val activeTaskSteps = mutableStateListOf<Pair<String, String>>()
    val hubIp = mutableStateOf("")
    val pairingPin = mutableStateOf("")
    val pairingStatus = mutableStateOf("Not paired yet.")
    val hubPort = mutableStateOf("8000")
    val isFocusModeActive = mutableStateOf(false)
    val isReduceInterruptActive = mutableStateOf(false)
    val localMemories = mutableStateListOf(
        "User prefers working in dark mode on mobile and desktop.",
        "Typically starts evening wind-down around 9:30 PM.",
        "Likes to focus on coding during morning hours (9 AM - 12 PM).",
        "Prefers minimal notifications during high-focus sessions.",
        "VS Code is the primary development workspace."
    )
    val localDevices = mutableStateListOf("Galaxy S26" to "ACTIVE", "Work Laptop" to "ACTIVE")
    val showMemoriesDialog = mutableStateOf(false)
    val showDevicesDialog = mutableStateOf(false)
    val showExplainStressDialog = mutableStateOf(false)
    val showClearMemoriesConfirmDialog = mutableStateOf(false)
    val showDisconnectDevicesConfirmDialog = mutableStateOf(false)
    val isAccessibilityGranted = mutableStateOf(false)
    val isNotificationAccessGranted = mutableStateOf(false)
    val isPostNotificationGranted = mutableStateOf(false)
}
