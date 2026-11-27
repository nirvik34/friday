plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.compose)
}

android {
    namespace = "com.friday.node"
    compileSdk {
        version = release(36) {
            minorApiLevel = 1
        }
    }

    defaultConfig {
        applicationId = "com.friday.node"
        minSdk = 26
        targetSdk = 36
        versionCode = 1 
        versionName = "1.0"

        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"

        // Optional public relay (ngrok) for off-Wi-Fi use. No secrets are built into the APK:
        // each phone gets its own key by pairing with the hub (http://<hub>:8000/pair).
        val ngrokUrl = providers.gradleProperty("FRIDAY_NGROK_URL").getOrElse("")
        buildConfigField("String", "FRIDAY_NGROK_URL", "\"$ngrokUrl\"")
    }

    buildTypes {
        release {
            // Debug builds run Compose much slower; sign release with the debug key so it can be
            // sideloaded for demos. shortcut: replace with a real keystore before publishing.
            signingConfig = signingConfigs.getByName("debug")
            isMinifyEnabled = false
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_11
        targetCompatibility = JavaVersion.VERSION_11
    }
    buildFeatures {
        compose = true
        buildConfig = true
    }
}

dependencies {
    implementation(libs.androidx.core.ktx)
    implementation(libs.androidx.appcompat)
    implementation(libs.androidx.lifecycle.runtime.ktx)
    implementation(libs.androidx.activity.compose)
    implementation(platform(libs.androidx.compose.bom))
    implementation(libs.androidx.compose.ui)
    implementation(libs.androidx.compose.ui.graphics)
    implementation(libs.androidx.compose.ui.tooling.preview)
    implementation(libs.androidx.compose.material3)
    implementation(libs.androidx.compose.icons.extended)
    implementation(libs.androidx.health.connect)
    testImplementation(libs.junit)
    // Real org.json for JVM unit tests (the Android one is a stub off-device)
    testImplementation("org.json:json:20240303")
    androidTestImplementation(libs.androidx.junit)
    androidTestImplementation(libs.androidx.espresso.core)
    androidTestImplementation(platform(libs.androidx.compose.bom))
    androidTestImplementation(libs.androidx.compose.ui.test.junit4)
    debugImplementation(libs.androidx.compose.ui.tooling)
    debugImplementation(libs.androidx.compose.ui.test.manifest)
    implementation("com.squareup.okhttp3:okhttp:4.12.0")

    // On-device LLM (Gemma 3 1B int4) — all text generation runs on the phone
    implementation("com.google.mediapipe:tasks-genai:0.10.35")

    // Pairing QR scan via Google's code scanner: no camera permission, the scanner UI is Google's
    implementation("com.google.android.gms:play-services-code-scanner:16.1.0")
}
