package com.kxko.dailybriefing

import android.Manifest
import android.annotation.SuppressLint
import android.app.AlertDialog
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.view.View
import android.view.Window
import android.webkit.CookieManager
import android.webkit.GeolocationPermissions
import android.webkit.ValueCallback
import android.webkit.JavascriptInterface
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.content.ContextCompat
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import com.google.firebase.messaging.FirebaseMessaging

/**
 * Lightweight Android host for the V2 web app.
 * Android owns system integration; V2 owns the complete application interface.
 */
class MainActivity : ComponentActivity() {

    /** Called only by the update-check button injected into the trusted V2 Settings page. */
    inner class UpdateBridge {
        @JavascriptInterface
        fun checkForUpdates() {
            runOnUiThread {
                if (::updater.isInitialized && !isFinishing && !isDestroyed) {
                    updater.check(force = true)
                }
            }
        }
    }

    /** Narrow bridge for registering this device after the V2 owner has signed in. */
    inner class PhonePushBridge {
        @JavascriptInterface
        fun registerDevice(accessToken: String, publishableKey: String) {
            if (accessToken.length !in 20..8192 || publishableKey.length !in 10..512) return
            DeviceRegistration.sync(this@MainActivity, accessToken, publishableKey)
        }

        @JavascriptInterface
        fun unregisterDevice(accessToken: String, publishableKey: String) {
            if (accessToken.length !in 20..8192 || publishableKey.length !in 10..512) return
            DeviceRegistration.unregister(this@MainActivity, accessToken, publishableKey)
        }
    }

    private var webView: WebView? = null
    private var fileChooserCallback: ValueCallback<Array<Uri>>? = null
    private var pendingGeoOrigin: String? = null
    private var pendingGeoCallback: GeolocationPermissions.Callback? = null
    private lateinit var updater: UpdateController

    private val filePickerLauncher =
        registerForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris ->
            fileChooserCallback?.onReceiveValue(uris.toTypedArray())
            fileChooserCallback = null
        }

    private val locationPermissionLauncher =
        registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { result ->
            val granted = result[Manifest.permission.ACCESS_FINE_LOCATION] == true ||
                result[Manifest.permission.ACCESS_COARSE_LOCATION] == true
            pendingGeoCallback?.invoke(pendingGeoOrigin, granted, false)
            pendingGeoCallback = null
            pendingGeoOrigin = null
        }

    private val notificationPermissionLauncher =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { }

    override fun onCreate(savedInstanceState: Bundle?) {
        // Ask for no window title bar before the window is created. This removes the
        // "Kxko Daily Briefing" app-name bar on devices that draw one for this activity.
        requestWindowFeature(Window.FEATURE_NO_TITLE)
        super.onCreate(savedInstanceState)

        // Keep update checks running while the app is in the background (Android schedules these). 
        UpdateCheckWorker.schedule(this)

        // Start the always-armed cycling foreground service while the app is visible.
        // Mi Fitness can then trigger a ride without the user opening the Cycling screen.
        armCyclingDetectionIfReady()

        // Keep Android's status/navigation/gesture areas visible and reserve their insets.
        // This prevents the web app from drawing interactive controls underneath system UI.
        WindowCompat.setDecorFitsSystemWindows(window, false)
        window.statusBarColor = android.graphics.Color.rgb(11, 13, 12)
        window.navigationBarColor = android.graphics.Color.rgb(11, 13, 12)
        WindowCompat.getInsetsController(window, window.decorView).apply {
            isAppearanceLightStatusBars = false
            isAppearanceLightNavigationBars = false
        }
        window.setSoftInputMode(android.view.WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE)

        FirebaseMessaging.getInstance().subscribeToTopic("Kxko-Daily-Briefing")
        FirebaseMessaging.getInstance().token.addOnCompleteListener { task ->
            if (task.isSuccessful) DeviceRegistration.saveToken(this, task.result)
        }

        if (
            Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            notificationPermissionLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
        }

        val browser = createV2WebView()
        webView = browser
        setContentView(browser)

        ViewCompat.setOnApplyWindowInsetsListener(browser) { view, insets ->
            val safe = insets.getInsets(
                WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout()
            )
            val ime = insets.getInsets(WindowInsetsCompat.Type.ime())
            view.setPadding(
                safe.left,
                safe.top,
                safe.right,
                maxOf(safe.bottom, ime.bottom)
            )
            insets
        }
        ViewCompat.requestApplyInsets(browser)

        updater = UpdateController(this).apply {
            onUpdateAvailable = { update ->
                if (!isFinishing && !isDestroyed) {
                    AlertDialog.Builder(this@MainActivity)
                        .setTitle("Kxko update available")
                        .setMessage("Version ${update.versionName} is ready. Download it now?")
                        .setPositiveButton("Download & install") { _, _ -> startDownload() }
                        .setNegativeButton("Later") { _, _ -> dismiss() }
                        .setOnCancelListener { dismiss() }
                        .show()
                }
            }
            register()
            check(force = false)
        }

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                val page = webView
                if (page?.canGoBack() == true) {
                    page.goBack()
                } else {
                    isEnabled = false
                    onBackPressedDispatcher.onBackPressed()
                }
            }
        })
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun createV2WebView(): WebView {
        return WebView(this).apply {
            addJavascriptInterface(UpdateBridge(), "KxkoUpdater")
            addJavascriptInterface(PhonePushBridge(), "KxkoPhone")
            setBackgroundColor(android.graphics.Color.rgb(11, 13, 12))
            overScrollMode = View.OVER_SCROLL_NEVER
            isVerticalScrollBarEnabled = false
            isHorizontalScrollBarEnabled = false
            isScrollbarFadingEnabled = true

            settings.apply {
                javaScriptEnabled = true
                domStorageEnabled = true
                loadsImagesAutomatically = true
                javaScriptCanOpenWindowsAutomatically = false
                setSupportMultipleWindows(false)
                setSupportZoom(false)
                builtInZoomControls = false
                displayZoomControls = false
                mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
                allowFileAccess = false
                allowContentAccess = true
                cacheMode = WebSettings.LOAD_DEFAULT
                mediaPlaybackRequiresUserGesture = true
                userAgentString = userAgentString + " KxkoAndroid/V2"
            }

            CookieManager.getInstance().setAcceptCookie(true)
            CookieManager.getInstance().setAcceptThirdPartyCookies(this, false)

            webViewClient = object : WebViewClient() {
                override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                    val uri = request.url
                    if (uri.scheme == "https" && uri.host == V2_HOST) return false
                    return try {
                        startActivity(Intent(Intent.ACTION_VIEW, uri))
                        true
                    } catch (_: Exception) {
                        true
                    }
                }

                override fun onPageFinished(view: WebView?, url: String?) {
                    super.onPageFinished(view, url)
                    if (Uri.parse(url.orEmpty()).host == V2_HOST) {
                        MyFirebaseMessagingService.onPushWhileOpen = { isKxko ->
                            if (isKxko) webView?.evaluateJavascript("window.KB_OPEN_KXKO_ADMIN && window.KB_OPEN_KXKO_ADMIN()", null)
                            else webView?.reload()
                        }
                        MyFirebaseMessagingService.onTokenChanged = {
                            webView?.evaluateJavascript("window.KB_SYNC_PHONE_PUSH && window.KB_SYNC_PHONE_PUSH()", null)
                        }
                        view?.evaluateJavascript("window.KB_SYNC_PHONE_PUSH && window.KB_SYNC_PHONE_PUSH()", null)
                        if (intent?.getBooleanExtra("open_kxko_admin", false) == true) {
                            intent.removeExtra("open_kxko_admin")
                            view?.evaluateJavascript("window.KB_OPEN_KXKO_ADMIN && window.KB_OPEN_KXKO_ADMIN()", null)
                        }
                        // Native Android already provides the app context. Hide the redundant
                        // V2 title strip in the installed app and lift its bottom tab bar clear
                        // of Samsung's gesture/navigation area.
                        view?.evaluateJavascript(
                            """
                            (function () {
                              var id = 'kxko-android-layout-fix';
                              var style = document.getElementById(id);
                              if (!style) {
                                style = document.createElement('style');
                                style.id = id;
                                document.head.appendChild(style);
                              }
                              style.textContent = [
                                'header.top, .top { display: none !important; height: 0 !important; min-height: 0 !important; margin: 0 !important; padding: 0 !important; }',
                                '.shell { padding-top: 0 !important; }',
                                '.tabbar { bottom: calc(28px + env(safe-area-inset-bottom)) !important; }',
                                '.kxko-update-check { margin: 18px 0; width: 100%; padding: 13px 16px; border: 1px solid rgba(198,145,77,.45); border-radius: 12px; background: rgba(198,145,77,.10); color: inherit; font: inherit; font-weight: 600; text-align: center; }'
                              ].join('\\n');
                              var settings = document.getElementById('view-settings');
                              if (settings && !document.getElementById('kxko-manual-update-check')) {
                                var button = document.createElement('button');
                                button.id = 'kxko-manual-update-check';
                                button.className = 'kxko-update-check';
                                button.type = 'button';
                                button.textContent = 'Check for app updates';
                                button.addEventListener('click', function () {
                                  if (window.KxkoUpdater) window.KxkoUpdater.checkForUpdates();
                                });
                                settings.appendChild(button);
                              }
                            })();
                            """.trimIndent(),
                            null
                        )
                    }
                }
            }

            webChromeClient = object : WebChromeClient() {
                override fun onShowFileChooser(
                    webView: WebView?,
                    filePathCallback: ValueCallback<Array<Uri>>?,
                    fileChooserParams: FileChooserParams?
                ): Boolean {
                    fileChooserCallback?.onReceiveValue(null)
                    fileChooserCallback = filePathCallback
                    return try {
                        filePickerLauncher.launch(arrayOf("*/*"))
                        true
                    } catch (_: Exception) {
                        fileChooserCallback = null
                        false
                    }
                }

                override fun onGeolocationPermissionsShowPrompt(
                    origin: String?,
                    callback: GeolocationPermissions.Callback?
                ) {
                    val trustedOrigin = origin?.startsWith("https://$V2_HOST") == true
                    if (!trustedOrigin || callback == null) {
                        callback?.invoke(origin, false, false)
                        return
                    }

                    val fineGranted = ContextCompat.checkSelfPermission(
                        this@MainActivity, Manifest.permission.ACCESS_FINE_LOCATION
                    ) == PackageManager.PERMISSION_GRANTED
                    val coarseGranted = ContextCompat.checkSelfPermission(
                        this@MainActivity, Manifest.permission.ACCESS_COARSE_LOCATION
                    ) == PackageManager.PERMISSION_GRANTED

                    if (fineGranted || coarseGranted) {
                        callback.invoke(origin, true, false)
                    } else {
                        pendingGeoOrigin = origin
                        pendingGeoCallback = callback
                        locationPermissionLauncher.launch(
                            arrayOf(
                                Manifest.permission.ACCESS_FINE_LOCATION,
                                Manifest.permission.ACCESS_COARSE_LOCATION
                            )
                        )
                    }
                }
            }

            loadUrl(V2_URL)
        }
    }

    override fun onResume() {
        super.onResume()
        MyFirebaseMessagingService.onPushWhileOpen = { webView?.reload() }
        webView?.onResume()
        armCyclingDetectionIfReady()
        if (::updater.isInitialized) {
            updater.resumePendingInstall()
            updater.check(force = false)
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        if (intent.getBooleanExtra("open_kxko_admin", false)) {
            webView?.post {
                webView?.evaluateJavascript("window.KB_OPEN_KXKO_ADMIN && window.KB_OPEN_KXKO_ADMIN()", null)
            }
            intent.removeExtra("open_kxko_admin")
        }
    }

    private fun armCyclingDetectionIfReady() {
        val hasLocation = ContextCompat.checkSelfPermission(this, Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED ||
            ContextCompat.checkSelfPermission(this, Manifest.permission.ACCESS_COARSE_LOCATION) == PackageManager.PERMISSION_GRANTED
        if (!hasLocation || !WatchWorkoutNotificationListener.hasAccess(this)) return
        val intent = Intent(this, CyclingTrackerService::class.java).setAction(CyclingTrackerService.ACTION_ARM)
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) ContextCompat.startForegroundService(this, intent)
            else startService(intent)
        } catch (_: SecurityException) {
            // Android may deny location foreground-service startup if required permissions were revoked.
        }
    }

    override fun onPause() {
        MyFirebaseMessagingService.onPushWhileOpen = null
        webView?.onPause()
        super.onPause()
    }

    override fun onDestroy() {
        if (::updater.isInitialized) updater.unregister()
        fileChooserCallback?.onReceiveValue(null)
        fileChooserCallback = null
        pendingGeoCallback?.invoke(pendingGeoOrigin, false, false)
        pendingGeoCallback = null
        webView?.apply {
            stopLoading()
            loadUrl("about:blank")
            clearHistory()
            removeAllViews()
            destroy()
        }
        webView = null
        super.onDestroy()
    }

    companion object {
        private const val V2_HOST = "kxko4b.github.io"
        private const val V2_URL = "https://kxko4b.github.io/V2/"
    }
}
