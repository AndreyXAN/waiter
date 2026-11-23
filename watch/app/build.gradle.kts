import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

// Ключ подписи лежит вне репозитория (keystore.properties рядом с этим проектом).
// Без него сборка подписывается отладочным ключом: ставится так же, но обновление
// поверх версии с другим ключом не встанет — придётся сначала удалить приложение с часов.
val keyProps = Properties().apply {
    val f = rootProject.file("keystore.properties")
    if (f.exists()) f.inputStream().use { load(it) }
}

android {
    namespace = "ru.waiter.watch"
    compileSdk = 34

    defaultConfig {
        applicationId = "ru.waiter.watch"
        minSdk = 30          // Wear OS 3 и новее: Pixel Watch 1–4, Galaxy Watch 4 и новее
        targetSdk = 34
        versionCode = 7
        versionName = "7"
    }

    signingConfigs {
        if (keyProps.containsKey("storeFile")) {
            create("waiter") {
                storeFile = rootProject.file(keyProps.getProperty("storeFile"))
                storePassword = keyProps.getProperty("storePassword")
                keyAlias = keyProps.getProperty("keyAlias")
                keyPassword = keyProps.getProperty("keyPassword")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.findByName("waiter") ?: signingConfigs.getByName("debug")
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    implementation("com.google.zxing:core:3.5.3")       // QR для входа: официант сканирует его телефоном
}
