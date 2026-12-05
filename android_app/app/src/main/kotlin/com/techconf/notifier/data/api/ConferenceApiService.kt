package com.techconf.notifier.data.api

import android.content.Context
import android.util.Log
import com.techconf.notifier.data.engine.DirectOnlineDiscoveryEngine
import com.techconf.notifier.data.local.LocalConferenceStore
import com.techconf.notifier.data.model.CategorySummary
import com.techconf.notifier.data.model.Conference
import com.techconf.notifier.data.model.MANDATORY_CATEGORIES
import com.techconf.notifier.data.model.NotificationHistoryRecord
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder

class ConferenceApiService(private val context: Context) {

    private val localStore = LocalConferenceStore.getInstance(context)

    var baseUrl: String
        get() = localStore.getBaseUrl()
        set(value) = localStore.setBaseUrl(value)

    companion object {
        private const val TAG = "ConferenceApiService"
        private const val CONNECT_TIMEOUT_MS = 8000
        private const val READ_TIMEOUT_MS = 12000
        private const val MAX_RESPONSE_BYTES = 5 * 1024 * 1024

        @Volatile
        private var instance: ConferenceApiService? = null

        fun getInstance(context: Context): ConferenceApiService {
            return instance ?: synchronized(this) {
                instance ?: ConferenceApiService(context.applicationContext).also { instance = it }
            }
        }
    }

    private fun isStandaloneMode(currentBase: String = baseUrl.trim()): Boolean {
        return currentBase.isEmpty() || currentBase.equals("standalone", ignoreCase = true)
    }

    /**
     * Fetch conferences with optional filters: category, format, country, search query, days lookahead.
     * Operates 100% independently over Wi-Fi without needing a PC server, while supporting
     * custom self-hosted backends if configured.
     */
    suspend fun getEvents(
        category: String? = null,
        format: String? = null,
        country: String? = null,
        search: String? = null,
        days: Int = 180
    ): Result<List<Conference>> = withContext(Dispatchers.IO) {
        val currentBase = baseUrl.trim()
        val isStandalone = isStandaloneMode(currentBase)
        val enforcedCountry = "Philippines"
        val todayStr = DirectOnlineDiscoveryEngine.currentManilaDateString()

        var list: List<Conference> = emptyList()

        // 1. Try custom backend if not in standalone mode
        if (!isStandalone) {
            try {
                val queryParams = mutableListOf<String>()
                queryParams.add("days=$days")
                queryParams.add("country=${URLEncoder.encode(enforcedCountry, "UTF-8")}")
                category?.let { if (it.isNotBlank()) queryParams.add("category=${URLEncoder.encode(it, "UTF-8")}") }
                format?.let { if (it.isNotBlank()) queryParams.add("format=${URLEncoder.encode(it, "UTF-8")}") }
                search?.let { if (it.isNotBlank()) queryParams.add("search=${URLEncoder.encode(it, "UTF-8")}") }

                val urlString = "$currentBase/api/events?${queryParams.joinToString("&")}"
                val responseString = executeGet(urlString)
                val json = JSONObject(responseString)
                val eventsArray = json.getJSONArray("events")
                val serverList = mutableListOf<Conference>()
                val bookmarkedIds = localStore.getSavedBookmarks().map { it.id }.toSet()

                for (i in 0 until eventsArray.length()) {
                    val parsed = Conference.fromJson(eventsArray.getJSONObject(i))
                    if (parsed.isPhilippines && DirectOnlineDiscoveryEngine.isUpcomingOrOngoing(parsed.startDate, parsed.endDate, todayStr)) {
                        val timed = DirectOnlineDiscoveryEngine.updateConferenceTiming(parsed)
                        serverList.add(timed.copy(isBookmarked = bookmarkedIds.contains(timed.id)))
                    }
                }

                // Only overwrite local offline cache on unfiltered fetches
                if (category.isNullOrBlank() && format.isNullOrBlank() && search.isNullOrBlank()) {
                    localStore.cacheConferences(serverList)
                }
                list = serverList
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                Log.w(TAG, "Custom backend failed: ${e.message}, falling back to Direct Wi-Fi Discovery...")
            }
        }

        // 2. Direct Online Discovery over Wi-Fi (Standalone Mode or Backend unreachable)
        if (list.isEmpty()) {
            try {
                val cached = localStore.getCachedConferences()
                if (cached.isEmpty()) {
                    val seed = localStore.getPrepackagedSeedConferences()
                    if (seed.isNotEmpty()) {
                        localStore.cacheConferences(seed)
                        list = seed
                    }
                } else {
                    list = cached
                }

                val directEngine = DirectOnlineDiscoveryEngine(context)
                val liveConfs = directEngine.discoverLiveConferences()
                if (liveConfs.isNotEmpty()) {
                    list = liveConfs
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                Log.w(TAG, "Direct discovery encountered network error, falling back to local cache: ${e.message}")
            }
        }

        // 3. Fallback to local cache if offline
        if (list.isEmpty()) {
            list = localStore.getCachedConferences().ifEmpty {
                localStore.getPrepackagedSeedConferences()
            }
        }

        // 4. Recompute Manila-timezone timing and enforce Philippines-only + upcoming/ongoing filters
        var filtered = list
            .filter { it.isPhilippines && DirectOnlineDiscoveryEngine.isUpcomingOrOngoing(it.startDate, it.endDate, todayStr) }
            .map { DirectOnlineDiscoveryEngine.updateConferenceTiming(it) }
            .filter { it.daysUntil <= days }

        if (!category.isNullOrBlank()) {
            filtered = filtered.filter { it.category.equals(category, ignoreCase = true) }
        }
        if (!format.isNullOrBlank()) {
            filtered = filtered.filter { it.format.equals(format, ignoreCase = true) }
        }
        if (!search.isNullOrBlank()) {
            val q = search.lowercase()
            filtered = filtered.filter {
                it.name.lowercase().contains(q) ||
                    it.locationStr.lowercase().contains(q) ||
                    it.category.lowercase().contains(q)
            }
        }

        val bookmarkedIds = localStore.getSavedBookmarks().map { it.id }.toSet()
        val finalEvents = filtered.map { it.copy(isBookmarked = bookmarkedIds.contains(it.id)) }

        Result.success(finalEvents)
    }

    /**
     * Retrieve single conference details by ID.
     */
    suspend fun getEventDetail(eventId: String): Result<Conference> = withContext(Dispatchers.IO) {
        val currentBase = baseUrl.trim()
        if (!isStandaloneMode(currentBase)) {
            try {
                val safeId = URLEncoder.encode(eventId, "UTF-8")
                val urlString = "$currentBase/api/events/$safeId"
                val responseString = executeGet(urlString)
                val json = JSONObject(responseString)
                val conf = Conference.fromJson(json.getJSONObject("event"))
                if (conf.isPhilippines) {
                    return@withContext Result.success(
                        DirectOnlineDiscoveryEngine.updateConferenceTiming(conf)
                            .copy(isBookmarked = localStore.isEventBookmarked(eventId))
                    )
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                Log.w(TAG, "getEventDetail network fallback: ${e.message}")
            }
        }

        val localConf = localStore.getCachedConferences().firstOrNull { it.id == eventId && it.isPhilippines }
            ?: localStore.getSavedBookmarks().firstOrNull { it.id == eventId && it.isPhilippines }
        if (localConf != null) {
            Result.success(DirectOnlineDiscoveryEngine.updateConferenceTiming(localConf))
        } else {
            Result.failure(NoSuchElementException("Event not found"))
        }
    }

    /**
     * Retrieve 16 IT/CS categories with upcoming Philippines event counts.
     */
    suspend fun getCategories(): Result<List<CategorySummary>> = withContext(Dispatchers.IO) {
        val currentBase = baseUrl.trim()
        if (!isStandaloneMode(currentBase)) {
            try {
                val urlString = "$currentBase/api/categories"
                val responseString = executeGet(urlString)
                val json = JSONObject(responseString)
                val arr = json.getJSONArray("categories")
                val list = mutableListOf<CategorySummary>()
                for (i in 0 until arr.length()) {
                    val item = arr.getJSONObject(i)
                    list.add(
                        CategorySummary(
                            name = item.getString("name"),
                            count = item.optInt("count", 0)
                        )
                    )
                }
                return@withContext Result.success(list)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                Log.w(TAG, "getCategories network failed, falling back to local counts: ${e.message}")
            }
        }

        val todayStr = DirectOnlineDiscoveryEngine.currentManilaDateString()
        val cached = localStore.getCachedConferences().filter {
            it.isPhilippines && DirectOnlineDiscoveryEngine.isUpcomingOrOngoing(it.startDate, it.endDate, todayStr)
        }
        val counts = mutableMapOf<String, Int>()
        MANDATORY_CATEGORIES.forEach { counts[it] = 0 }
        cached.forEach { conf ->
            if (counts.containsKey(conf.category)) {
                counts[conf.category] = (counts[conf.category] ?: 0) + 1
            }
        }
        val summaries = MANDATORY_CATEGORIES.map {
            CategorySummary(name = it, count = counts[it] ?: 0)
        }
        Result.success(summaries)
    }

    /**
     * Retrieve user bookmarks with offline fallback.
     */
    suspend fun getBookmarks(): Result<List<Conference>> = withContext(Dispatchers.IO) {
        val currentBase = baseUrl.trim()
        if (isStandaloneMode(currentBase)) {
            return@withContext Result.success(
                localStore.getSavedBookmarks().filter { it.isPhilippines }
                    .map { DirectOnlineDiscoveryEngine.updateConferenceTiming(it) }
            )
        }

        try {
            val urlString = "$currentBase/api/bookmarks"
            val responseString = executeGet(urlString)
            val json = JSONObject(responseString)
            val arr = json.getJSONArray("events")
            val serverList = mutableListOf<Conference>()
            for (i in 0 until arr.length()) {
                val conf = Conference.fromJson(arr.getJSONObject(i))
                if (conf.isPhilippines) {
                    serverList.add(DirectOnlineDiscoveryEngine.updateConferenceTiming(conf).copy(isBookmarked = true))
                }
            }
            val localList = localStore.getSavedBookmarks().filter { it.isPhilippines }
            val combinedMap = LinkedHashMap<String, Conference>()
            localList.forEach { combinedMap[it.id] = DirectOnlineDiscoveryEngine.updateConferenceTiming(it) }
            serverList.forEach { combinedMap[it.id] = it }
            val merged = combinedMap.values.toList()
            localStore.saveBookmarks(merged)
            Result.success(merged)
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Log.w(TAG, "getBookmarks network failed, using local offline bookmarks: ${e.message}")
            Result.success(
                localStore.getSavedBookmarks().filter { it.isPhilippines }
                    .map { DirectOnlineDiscoveryEngine.updateConferenceTiming(it) }
            )
        }
    }

    /**
     * Toggle bookmark state for an event.
     */
    suspend fun toggleBookmark(conference: Conference): Result<Boolean> = withContext(Dispatchers.IO) {
        val isNowLocalSaved = localStore.toggleLocalBookmark(conference)
        val currentBase = baseUrl.trim()
        if (!isStandaloneMode(currentBase)) {
            try {
                val safeId = URLEncoder.encode(conference.id, "UTF-8")
                val urlString = "$currentBase/api/bookmarks/$safeId"
                executePost(urlString, "")
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                Log.w(TAG, "Server bookmark sync queued locally: ${e.message}")
            }
        }
        Result.success(isNowLocalSaved)
    }

    /**
     * Trigger background discovery run. Runs direct Wi-Fi discovery in standalone mode.
     */
    suspend fun triggerSync(): Result<String> = withContext(Dispatchers.IO) {
        val currentBase = baseUrl.trim()
        if (!isStandaloneMode(currentBase)) {
            try {
                val urlString = "$currentBase/api/sync"
                val response = executePost(urlString, "")
                val json = JSONObject(response)
                return@withContext Result.success(json.optString("message", "Discovery run completed"))
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                Log.w(TAG, "Backend sync failed: ${e.message}, falling back to Direct Wi-Fi discovery...")
            }
        }

        try {
            val directEngine = DirectOnlineDiscoveryEngine(context)
            val updated = directEngine.discoverLiveConferences()
            Result.success("Direct Wi-Fi discovery synced ${updated.size} PH conferences successfully")
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Log.e(TAG, "triggerSync failed: ${e.message}")
            Result.failure(e)
        }
    }

    /**
     * Fetch recent notification records.
     */
    suspend fun getNotifications(): Result<List<NotificationHistoryRecord>> = withContext(Dispatchers.IO) {
        val currentBase = baseUrl.trim()
        if (isStandaloneMode(currentBase)) {
            return@withContext Result.success(emptyList())
        }

        try {
            val urlString = "$currentBase/api/notifications"
            val responseString = executeGet(urlString)
            val json = JSONObject(responseString)
            val arr = json.getJSONArray("notifications")
            val list = mutableListOf<NotificationHistoryRecord>()
            for (i in 0 until arr.length()) {
                val item = arr.getJSONObject(i)
                list.add(
                    NotificationHistoryRecord(
                        id = item.optInt("id", 0),
                        eventId = item.optString("event_id", ""),
                        triggerType = item.optString("trigger_type", "reminder"),
                        channel = item.optString("channel", "mobile_push"),
                        sentAt = item.optString("sent_at", ""),
                        status = item.optString("status", "sent")
                    )
                )
            }
            Result.success(list)
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Log.w(TAG, "getNotifications network failed: ${e.message}")
            Result.failure(e)
        }
    }

    private fun readBoundedStream(conn: HttpURLConnection): String {
        val responseCode = conn.responseCode
        val stream = if (responseCode in 200..299) conn.inputStream else conn.errorStream
        val body = if (stream != null) {
            val out = ByteArrayOutputStream()
            val buf = ByteArray(8192)
            var total = 0
            stream.use { s ->
                while (true) {
                    val read = s.read(buf)
                    if (read == -1) break
                    total += read
                    if (total > MAX_RESPONSE_BYTES) {
                        throw RuntimeException("Response exceeded $MAX_RESPONSE_BYTES bytes")
                    }
                    out.write(buf, 0, read)
                }
            }
            out.toString("UTF-8")
        } else ""

        if (responseCode in 200..299) {
            return body
        }
        throw RuntimeException("HTTP $responseCode: $body")
    }

    // HTTP Helper GET
    private fun executeGet(urlString: String): String {
        val url = URL(urlString)
        val conn = url.openConnection() as HttpURLConnection
        return try {
            conn.requestMethod = "GET"
            conn.connectTimeout = CONNECT_TIMEOUT_MS
            conn.readTimeout = READ_TIMEOUT_MS
            conn.setRequestProperty("Accept", "application/json")
            conn.setRequestProperty("User-Agent", "TechConfNotifier-Android/2.0")
            readBoundedStream(conn)
        } finally {
            conn.disconnect()
        }
    }

    // HTTP Helper POST
    private fun executePost(urlString: String, payload: String): String {
        val url = URL(urlString)
        val conn = url.openConnection() as HttpURLConnection
        return try {
            conn.requestMethod = "POST"
            conn.connectTimeout = CONNECT_TIMEOUT_MS
            conn.readTimeout = READ_TIMEOUT_MS
            conn.setRequestProperty("Content-Type", "application/json")
            conn.setRequestProperty("Accept", "application/json")
            conn.setRequestProperty("User-Agent", "TechConfNotifier-Android/2.0")
            conn.doOutput = true

            if (payload.isNotEmpty()) {
                conn.outputStream.bufferedWriter().use { it.write(payload) }
            }
            readBoundedStream(conn)
        } finally {
            conn.disconnect()
        }
    }
}
