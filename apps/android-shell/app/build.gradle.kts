import com.android.build.api.variant.BuildConfigField
import java.security.KeyStore
import java.security.MessageDigest

plugins {
    alias(libs.plugins.android.application)
}

// Debug-only local server, for example -PalbumHavenDevOrigin=http://10.0.2.2:5000.
val devOrigin = providers.gradleProperty("albumHavenDevOrigin").getOrElse("")

// Debug-only, and only when given: the PEM certificate of the throwaway CA that signed a test
// server's certificate (the emulator's real-server cases, scripts/ci/android-real-server-e2e.sh).
// That one debug build alone trusts it, through the network security config generated below;
// release builds never do (scripts/ci/check-release-network-security.sh).
val testServerCa = providers.gradleProperty("albumHavenTestServerCa").orNull?.let(::file)
require(testServerCa == null || devOrigin.startsWith("https://")) {
    "albumHavenTestServerCa is for an https albumHavenDevOrigin"
}

/** Writes the network security config, its CA resource and the manifest line that names them. */
abstract class TestServerTrust : DefaultTask() {
    @get:InputFile abstract val certificate: RegularFileProperty
    @get:OutputDirectory abstract val resources: DirectoryProperty
    @get:OutputFile abstract val manifest: RegularFileProperty

    @TaskAction
    fun generate() {
        val res = resources.get().asFile.apply { deleteRecursively() }
        certificate.get().asFile.copyTo(res.resolve("raw/album_haven_test_server_ca.pem").apply { parentFile.mkdirs() })
        res.resolve("xml/album_haven_test_server_network.xml").apply { parentFile.mkdirs() }.writeText(
            """
            <?xml version="1.0" encoding="utf-8"?>
            <network-security-config>
                <base-config cleartextTrafficPermitted="false">
                    <trust-anchors>
                        <certificates src="system" />
                        <certificates src="@raw/album_haven_test_server_ca" />
                    </trust-anchors>
                </base-config>
            </network-security-config>
            """.trimIndent(),
        )
        manifest.get().asFile.writeText(
            """
            <?xml version="1.0" encoding="utf-8"?>
            <manifest xmlns:android="http://schemas.android.com/apk/res/android">
                <application android:networkSecurityConfig="@xml/album_haven_test_server_network" />
            </manifest>
            """.trimIndent(),
        )
    }
}

val testServerTrust = testServerCa?.let { ca ->
    tasks.register<TestServerTrust>("generateTestServerTrust") {
        certificate.set(ca)
        resources.set(layout.buildDirectory.dir("generated/testServerTrust/res"))
        manifest.set(layout.buildDirectory.file("generated/testServerTrust/AndroidManifest.xml"))
    }
}

// Release builds trust their channel's release signing certificate (SHA-256 of the DER certificate,
// 64 lowercase hex). Without one the build offers no updates. Debug builds trust the debug key.
val releaseCertificates = mapOf(
    "stable" to providers.gradleProperty("albumHavenStableCertificateSha256").getOrElse(""),
    "sandbox" to providers.gradleProperty("albumHavenSandboxCertificateSha256").getOrElse(""),
)

// Promotion assigns these; local builds keep the defaults below.
val versionCodeOverride = providers.gradleProperty("albumHavenVersionCode").map(String::toInt)
val versionNameOverride = providers.gradleProperty("albumHavenVersionName")

fun certificateSha256(storeFile: File?, storePassword: String?, alias: String?): String {
    if (storeFile == null || !storeFile.isFile || storePassword == null || alias == null) return ""
    val store = KeyStore.getInstance(storeFile, storePassword.toCharArray())
    val certificate = store.getCertificate(alias) ?: return ""
    return MessageDigest.getInstance("SHA-256").digest(certificate.encoded).joinToString("") { "%02x".format(it) }
}

android {
    namespace = "org.albumhaven.shell"
    compileSdk = 36

    defaultConfig {
        minSdk = 29
        targetSdk = 36
        versionCode = versionCodeOverride.getOrElse(1)
        versionName = versionNameOverride.getOrElse("0.11.4")
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
    }

    buildFeatures {
        buildConfig = true
        resValues = true
    }

    flavorDimensions += "channel"
    productFlavors {
        create("stable") {
            dimension = "channel"
            applicationId = "org.albumhaven.app"
            buildConfigField("String", "CHANNEL", "\"stable\"")
            resValue("string", "app_name", "Album Haven")
        }
        create("sandbox") {
            dimension = "channel"
            applicationId = "org.albumhaven.app.sandbox"
            buildConfigField("String", "CHANNEL", "\"sandbox\"")
            resValue("string", "app_name", "Album Haven Sandbox")
        }
    }

    buildTypes {
        debug {
            buildConfigField("String", "DEV_ORIGIN", "\"$devOrigin\"")
            manifestPlaceholders["cleartextTraffic"] = devOrigin.startsWith("http://")
        }
        release {
            buildConfigField("String", "DEV_ORIGIN", "\"\"")
            manifestPlaceholders["cleartextTraffic"] = false
            isMinifyEnabled = false
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

androidComponents {
    onVariants { variant ->
        val certificate = if (variant.buildType == "debug") {
            val debug = android.signingConfigs.getByName("debug")
            certificateSha256(debug.storeFile, debug.storePassword, debug.keyAlias).also { computed ->
                // A debug build without a certificate has no updater (CI run 50998958598 compiled none
                // though the debug key existed): say which input was missing.
                if (computed.isEmpty()) {
                    val file = debug.storeFile
                    logger.warn(
                        "${variant.name} has no update certificate: storeFile=$file isFile=${file?.isFile} " +
                            "storePassword set=${debug.storePassword != null} keyAlias=${debug.keyAlias} " +
                            "java=${System.getProperty("java.version")}",
                    )
                }
            }
        } else {
            releaseCertificates.getValue(checkNotNull(variant.flavorName))
        }
        require(certificate.isEmpty() || Regex("^[0-9a-f]{64}$").matches(certificate)) {
            "Update certificate must be 64 lowercase hexadecimal characters"
        }
        variant.buildConfigFields?.put(
            "UPDATE_CERTIFICATE_SHA256",
            BuildConfigField("String", "\"$certificate\"", "Signing certificate an update must carry"),
        )
        if (testServerTrust != null && variant.buildType == "debug") {
            variant.sources.res?.addGeneratedSourceDirectory(testServerTrust, TestServerTrust::resources)
            variant.sources.manifests.addGeneratedManifestFile(testServerTrust, TestServerTrust::manifest)
        }
    }
}

dependencies {
    implementation(project(":playback-engine"))
    implementation(libs.androidx.activity)
    implementation(libs.androidx.core)
    implementation(libs.androidx.webkit)
    // The WebView hands a page's passkey requests to these.
    implementation(libs.androidx.credentials)
    implementation(libs.androidx.credentials.play)
    constraints {
        // The Play services library brings a Fragment too old for ComponentActivity's result callbacks.
        implementation(libs.androidx.fragment)
    }
    implementation(libs.media3.session)
    implementation(libs.okhttp)

    testImplementation(libs.junit)
    testImplementation(testFixtures(project(":playback-engine")))
    testImplementation(libs.json)
    testImplementation(libs.okhttp.mockwebserver)

    // The fake streaming server and the synthetic signal the owner-reported device cases play.
    androidTestImplementation(testFixtures(project(":playback-engine")))
    androidTestImplementation(libs.okhttp.mockwebserver)
    androidTestImplementation(libs.androidx.test.core)
    androidTestImplementation(libs.androidx.test.ext)
    androidTestImplementation(libs.androidx.test.rules)
    androidTestImplementation(libs.androidx.test.runner)
    androidTestImplementation(libs.androidx.test.uiautomator)
}
