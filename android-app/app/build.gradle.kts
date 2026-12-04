import java.time.LocalDateTime
import java.time.format.DateTimeFormatter

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

val buildNow: LocalDateTime = LocalDateTime.now()
val buildTimeStr: String = buildNow.format(DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm"))
val buildTagStr: String = "v1.1.0-b4-" + buildNow.format(DateTimeFormatter.ofPattern("MMddHHmm"))

android {
    namespace = "com.seeed.xiaohid"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.seeed.xiaohid"
        minSdk = 26
        targetSdk = 34
        versionCode = 4
        versionName = "1.1.0"
        buildConfigField("String", "BUILD_TIME", "\"$buildTimeStr\"")
        buildConfigField("String", "BUILD_TAG", "\"$buildTagStr\"")
    }

    buildTypes {
        release {
            isMinifyEnabled = false
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
    buildFeatures {
        viewBinding = true
        buildConfig = true
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.12.0")
    implementation("androidx.appcompat:appcompat:1.6.1")
    implementation("com.google.android.material:material:1.11.0")
    implementation("androidx.constraintlayout:constraintlayout:2.1.4")
}
