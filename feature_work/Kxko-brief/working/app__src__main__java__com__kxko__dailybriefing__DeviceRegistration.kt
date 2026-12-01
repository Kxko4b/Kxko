package com.kxko.dailybriefing

import android.content.Context
import java.net.HttpURLConnection
import java.net.URL
import kotlin.concurrent.thread

/** Stores the FCM token locally and registers it only after an owner signs in. */
object DeviceRegistration {
    private const val ENDPOINT = "https://ggewdpazpeoielbqrcgm.supabase.co/functions/v1/register-kxko-device"
    private const val PREFS = "kxko_phone_push"
    private const val TOKEN = "fcm_token"

    fun saveToken(context: Context, token: String) {
        if (token.length in 20..4096) context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .edit().putString(TOKEN, token).apply()
    }

    fun sync(context: Context, accessToken: String, apiKey: String) {
        val token = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString(TOKEN, null) ?: return
        if (accessToken.isBlank() || apiKey.isBlank()) return
        request("POST", token, accessToken, apiKey)
    }

    fun unregister(context: Context, accessToken: String, apiKey: String) {
        val token = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString(TOKEN, null) ?: return
        if (accessToken.isBlank() || apiKey.isBlank()) return
        request("DELETE", token, accessToken, apiKey)
    }

    private fun request(method: String, token: String, accessToken: String, apiKey: String) {
        thread(name = "kxko-device-registration") {
            var connection: HttpURLConnection? = null
            try {
                connection = URL(ENDPOINT).openConnection() as HttpURLConnection
                connection.requestMethod = method
                connection.setRequestProperty("Content-Type", "application/json")
                connection.setRequestProperty("apikey", apiKey)
                connection.setRequestProperty("Authorization", "Bearer $accessToken")
                connection.connectTimeout = 8000
                connection.readTimeout = 8000
                connection.doOutput = method == "POST"
                if (method == "POST") {
                    val escaped = token.replace("\\", "\\\\").replace("\"", "\\\"")
                    connection.outputStream.use { it.write("{\"token\":\"$escaped\"}".toByteArray(Charsets.UTF_8)) }
                } else {
                    connection.setRequestProperty("X-Phone-Token", token)
                }
                connection.responseCode
            } catch (_: Exception) {
                // Offline registration is retried next time the owner opens the app.
            } finally {
                connection?.disconnect()
            }
        }
    }
}
