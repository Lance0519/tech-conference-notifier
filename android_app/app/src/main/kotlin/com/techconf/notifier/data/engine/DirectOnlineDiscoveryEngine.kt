package com.techconf.notifier.data.engine

import android.content.Context
import android.util.Log
import com.techconf.notifier.data.local.LocalConferenceStore
import com.techconf.notifier.data.model.Conference
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.net.HttpURLConnection
import java.net.URI
import java.net.URL
import java.security.MessageDigest
import java.text.SimpleDateFormat
import java.util.Calendar
import java.util.Locale
import java.util.TimeZone

class DirectOnlineDiscoveryEngine(private val context: Context) {

    private val localStore = LocalConferenceStore.getInstance(context)

    companion object {
        private const val TAG = "DirectDiscoveryEngine"
        private const val BASE_FEED_URL = "https://raw.githubusercontent.com/tech-conferences/conference-data/main/conferences/%d/%s.json"
        private const val DEV_EVENTS_PH_URL = "https://dev.events/AS/PH"
        private const val GDG_PH_API_URL = "https://gdg.community.dev/api/search/event?q=Philippines&status=Live"
        private const val MAX_RESPONSE_BYTES = 5 * 1024 * 1024

        private val SENTINEL_VALUES = setOf("", "not announced", "unknown", "tba", "n/a", "null")

        private val PHILIPPINE_CITIES_AND_HUBS = listOf(
            "manila", "metro manila", "quezon city", "makati", "taguig", "bgc",
            "bonifacio global city", "pasay", "pasig", "mandaluyong", "ortigas",
            "alabang", "muntinlupa", "paranaque", "parañaque", "san juan, metro manila",
            "san juan city", "caloocan", "marikina", "las pinas", "las piñas", "valenzuela",
            "cebu", "lapu-lapu", "mandaue", "davao", "iloilo", "bacolod",
            "baguio", "tagaytay", "clark freeport", "clark, pampanga", "angeles city",
            "angeles, pampanga", "pampanga", "subic", "olongapo", "cagayan de oro",
            "zamboanga", "dumaguete", "bohol", "tagbilaran", "boracay", "palawan",
            "puerto princesa", "cavite", "santa rosa, laguna", "laguna, philippines",
            "batangas", "lipa", "bulacan", "naga city", "legazpi", "tacloban",
            "general santos", "butuan", "cotabato", "philippines", "pilipinas"
        )

        private val PH_HUB_REGEX = Regex(
            """(?<!\w)(${PHILIPPINE_CITIES_AND_HUBS.joinToString("|") { Regex.escape(it) }})(?!\w)""",
            RegexOption.IGNORE_CASE
        )

        private val CYBER_REGEX = Regex("""\b(cyber\w*|security|infosec|hacking|zero trust)\b""", RegexOption.IGNORE_CASE)
        private val AI_REGEX = Regex("""\b(ai|artificial intelligence|gemini|machine learning|llm|deep learning)\b""", RegexOption.IGNORE_CASE)
        private val CLOUD_REGEX = Regex("""\b(cloud|aws|kubernetes|k8s|devops|docker)\b""", RegexOption.IGNORE_CASE)
        private val WEB_MOBILE_REGEX = Regex("""\b(android|flutter|web|react|mobile|frontend)\b""", RegexOption.IGNORE_CASE)
        private val DATA_REGEX = Regex("""\b(data science|analytics|sql|big data)\b""", RegexOption.IGNORE_CASE)
        private val INFO_SYS_REGEX = Regex("""\b(fintech|bfsi|erp|information systems)\b""", RegexOption.IGNORE_CASE)
        private val STARTUP_REGEX = Regex("""\b(hackathon|startup|innovation|entrepreneur\w*)\b""", RegexOption.IGNORE_CASE)

        // Open-source conference topics mapped to our 16 mandatory IT/CS categories
        private val TOPICS_MAP = mapOf(
            "general" to "Information Technology",
            "security" to "Cybersecurity",
            "devops" to "Cloud Computing and DevOps",
            "data" to "Data Science and Analytics",
            "python" to "Software Engineering",
            "javascript" to "Web and Mobile Development",
            "android" to "Web and Mobile Development",
            "ios" to "Web and Mobile Development",
            "mobile" to "Web and Mobile Development",
            "golang" to "Software Engineering",
            "rust" to "Software Engineering",
            "iot" to "Robotics and Internet of Things",
            "networking" to "Networking and Telecommunications",
            "leadership" to "Technology Entrepreneurship and Innovation"
        )

        fun isSafeHttpUrl(url: String?): Boolean {
            val raw = url?.trim() ?: return false
            return try {
                val uri = URI(raw)
                val scheme = uri.scheme?.lowercase(Locale.US)
                scheme in listOf("http", "https") && !uri.host.isNullOrBlank()
            } catch (_: Exception) {
                false
            }
        }

        private fun JSONObject.optCleanString(key: String, default: String = ""): String {
            if (!has(key) || isNull(key)) return default
            val raw = optString(key, "").trim()
            return if (raw.isEmpty() || raw.equals("null", ignoreCase = true)) default else raw
        }

        private fun JSONObject.optCleanNullableString(key: String): String? {
            if (!has(key) || isNull(key)) return null
            val raw = optString(key, "").trim()
            return if (raw.isEmpty() || raw.equals("null", ignoreCase = true)) null else raw
        }

        fun extractJsonLdBlocks(html: String): List<String> {
            val blocks = mutableListOf<String>()
            val lowerHtml = html.lowercase(Locale.US)
            var searchFrom = 0
            while (true) {
                val startTag = lowerHtml.indexOf("<script", searchFrom)
                if (startTag < 0) break
                val tagClose = lowerHtml.indexOf(">", startTag)
                if (tagClose < 0) break
                val attrs = lowerHtml.substring(startTag, tagClose)
                val endTag = lowerHtml.indexOf("</script>", tagClose + 1)
                if (endTag < 0) break
                if (attrs.contains("application/ld+json")) {
                    blocks.add(html.substring(tagClose + 1, endTag).trim())
                }
                searchFrom = endTag + 9
            }
            return blocks
        }

        fun isPhilippinesLocation(
            country: String?,
            city: String? = null,
            location: String? = null,
            isoCountry: String? = null
        ): Boolean {
            val countryClean = country?.trim()?.lowercase(Locale.US) ?: ""
            if (countryClean.isNotEmpty() && countryClean !in SENTINEL_VALUES) {
                return countryClean.contains("philippines") ||
                    countryClean.contains("pilipinas") ||
                    countryClean == "ph" ||
                    countryClean == "phl"
            }

            if (isoCountry?.trim()?.uppercase(Locale.US) in listOf("PH", "PHL")) {
                return true
            }

            for (candidate in listOf(location, city)) {
                val valClean = candidate?.trim()?.lowercase(Locale.US) ?: ""
                if (valClean.isEmpty() || valClean in SENTINEL_VALUES) continue
                if (valClean.contains("los angeles")) continue
                if (valClean.contains("(ph)") || PH_HUB_REGEX.containsMatchIn(valClean)) {
                    return true
                }
            }

            return false
        }

        fun currentManilaDateString(): String {
            val sdf = SimpleDateFormat("yyyy-MM-dd", Locale.US)
            sdf.timeZone = TimeZone.getTimeZone("Asia/Manila")
            return sdf.format(Calendar.getInstance(TimeZone.getTimeZone("Asia/Manila")).time)
        }

        fun isUpcomingOrOngoing(
            startDate: String,
            endDate: String? = null,
            todayStr: String = currentManilaDateString()
        ): Boolean {
            val start = startDate.trim().take(10)
            if (!Regex("""\d{4}-\d{2}-\d{2}""").matches(start)) return false
            val end = endDate?.trim()?.take(10)?.takeIf { Regex("""\d{4}-\d{2}-\d{2}""").matches(it) } ?: start
            val effectiveEnd = if (end < start) start else end
            return effectiveEnd >= todayStr
        }

        fun inferCategory(text: String): String {
            return when {
                CYBER_REGEX.containsMatchIn(text) -> "Cybersecurity"
                AI_REGEX.containsMatchIn(text) -> "Artificial Intelligence and Machine Learning"
                CLOUD_REGEX.containsMatchIn(text) -> "Cloud Computing and DevOps"
                WEB_MOBILE_REGEX.containsMatchIn(text) -> "Web and Mobile Development"
                DATA_REGEX.containsMatchIn(text) -> "Data Science and Analytics"
                INFO_SYS_REGEX.containsMatchIn(text) -> "Information Systems"
                STARTUP_REGEX.containsMatchIn(text) -> "Technology Entrepreneurship and Innovation"
                else -> "Software Engineering"
            }
        }

        fun formatDateRange(startDate: String, endDate: String?): String {
            val manilaTz = TimeZone.getTimeZone("Asia/Manila")
            val parser = SimpleDateFormat("yyyy-MM-dd", Locale.US).apply { timeZone = manilaTz }
            val start = runCatching { parser.parse(startDate.take(10)) }.getOrNull() ?: return startDate
            val end = endDate?.takeIf { it.isNotBlank() }?.let { runCatching { parser.parse(it.take(10)) }.getOrNull() }
            val fullFmt = SimpleDateFormat("MMM dd, yyyy", Locale.US).apply { timeZone = manilaTz }
            if (end == null || end == start) return fullFmt.format(start)

            val sCal = Calendar.getInstance(manilaTz).apply { time = start }
            val eCal = Calendar.getInstance(manilaTz).apply { time = end }
            return if (sCal.get(Calendar.YEAR) == eCal.get(Calendar.YEAR) && sCal.get(Calendar.MONTH) == eCal.get(Calendar.MONTH)) {
                val monthDay = SimpleDateFormat("MMM dd", Locale.US).apply { timeZone = manilaTz }
                val dayYear = SimpleDateFormat("dd, yyyy", Locale.US).apply { timeZone = manilaTz }
                "${monthDay.format(start)}-${dayYear.format(end)}"
            } else if (sCal.get(Calendar.YEAR) == eCal.get(Calendar.YEAR)) {
                val monthDay = SimpleDateFormat("MMM dd", Locale.US).apply { timeZone = manilaTz }
                "${monthDay.format(start)} - ${fullFmt.format(end)}"
            } else {
                "${fullFmt.format(start)} - ${fullFmt.format(end)}"
            }
        }

        fun updateConferenceTiming(conf: Conference): Conference {
            val manilaTz = TimeZone.getTimeZone("Asia/Manila")
            val sdf = SimpleDateFormat("yyyy-MM-dd", Locale.US).apply { timeZone = manilaTz }
            val now = Calendar.getInstance(manilaTz).apply {
                set(Calendar.HOUR_OF_DAY, 0)
                set(Calendar.MINUTE, 0)
                set(Calendar.SECOND, 0)
                set(Calendar.MILLISECOND, 0)
            }

            val confStart = runCatching { sdf.parse(conf.startDate.take(10)) }.getOrNull()
            val daysUntil = if (confStart != null) {
                val diffMs = confStart.time - now.timeInMillis
                (diffMs / (1000 * 60 * 60 * 24)).toInt()
            } else {
                conf.daysUntil
            }

            val statusLabel = when {
                daysUntil < 0 -> "Happening Now (Ongoing)"
                daysUntil == 0 -> "Starts TODAY!"
                daysUntil == 1 -> "Starts TOMORROW!"
                daysUntil in 2..7 -> "Starts in $daysUntil days (This Week)"
                daysUntil in 8..14 -> "Starts in $daysUntil days (Next Week)"
                daysUntil in 15..30 -> "Starts in $daysUntil days (~1 month)"
                else -> "Starts in $daysUntil days"
            }

            val formatted = conf.formattedDate.ifBlank { formatDateRange(conf.startDate, conf.endDate) }
            return conf.copy(
                daysUntil = daysUntil,
                statusLabel = statusLabel,
                formattedDate = formatted
            )
        }

        fun generateClusterId(name: String, startDate: String, url: String = ""): String {
            val normName = name.lowercase(Locale.US)
                .replace(Regex("""\b20\d{2}\b"""), "")
                .replace(Regex("""[^\w\s]"""), "")
                .trim()
                .replace(Regex("""\s+"""), " ")
            val cleanUrl = url.lowercase(Locale.US)
                .replace(Regex("""^https?://(www\.)?"""), "")
                .substringBefore("?")
                .substringBefore("#")
                .trimEnd('/')
            val rawKey = "${normName}_${startDate}_$cleanUrl"
            val digest = MessageDigest.getInstance("SHA-256").digest(rawKey.toByteArray(Charsets.UTF_8))
            return digest.joinToString("") { "%02x".format(it) }.take(16)
        }
    }

    /**
     * Executes direct online discovery over Wi-Fi / cellular for Philippines-only conferences.
     * Fetches live Philippine sources (dev.events/AS/PH, GDG Philippines Bevy API) and
     * Philippines-filtered confs.tech feeds, drops past and international events, and caches locally.
     */
    suspend fun discoverLiveConferences(): List<Conference> = withContext(Dispatchers.IO) {
        val manilaCal = Calendar.getInstance(TimeZone.getTimeZone("Asia/Manila"))
        val currentYear = manilaCal.get(Calendar.YEAR)
        val todayStr = currentManilaDateString()
        val yearsToFetch = listOf(currentYear, currentYear + 1)
        val discoveredConfs = mutableListOf<Conference>()

        currentCoroutineContext().ensureActive()
        discoveredConfs.addAll(fetchDevEventsPh(todayStr))

        currentCoroutineContext().ensureActive()
        discoveredConfs.addAll(fetchGdgPh(todayStr))

        for (year in yearsToFetch) {
            for ((topic, category) in TOPICS_MAP) {
                currentCoroutineContext().ensureActive()
                try {
                    val feedUrl = String.format(Locale.US, BASE_FEED_URL, year, topic)
                    val jsonStr = downloadUrl(feedUrl) ?: continue
                    val array = JSONArray(jsonStr)
                    for (i in 0 until array.length()) {
                        val item = array.getJSONObject(i)
                        val conf = parseConfsTechItem(item, category, todayStr)
                        if (conf != null) {
                            discoveredConfs.add(conf)
                        }
                    }
                } catch (e: CancellationException) {
                    throw e
                } catch (_: Exception) {
                    // Skip individual feed failures silently
                }
            }
        }

        // Load existing/seed conferences, strictly restricted to upcoming Philippines events
        val baseConfs = (localStore.getCachedConferences().ifEmpty {
            localStore.getPrepackagedSeedConferences()
        }).filter { it.isPhilippines && isUpcomingOrOngoing(it.startDate, it.endDate, todayStr) }

        // Deduplicate & merge while preserving richer seed/cached metadata and bookmark IDs
        val mergedMap = LinkedHashMap<String, Conference>()
        for (c in baseConfs) {
            mergedMap[normalizeEventKey(c.name, c.startDate)] = c
        }
        for (c in discoveredConfs) {
            if (c.isPhilippines && isUpcomingOrOngoing(c.startDate, c.endDate, todayStr)) {
                val key = normalizeEventKey(c.name, c.startDate)
                val existing = mergedMap[key]
                mergedMap[key] = if (existing != null) mergeConferences(existing, c) else c
            }
        }

        val updatedList = mergedMap.values
            .filter { it.isPhilippines && isUpcomingOrOngoing(it.startDate, it.endDate, todayStr) }
            .map { updateConferenceTiming(it) }
            .sortedBy { it.startDate }

        localStore.cacheConferences(updatedList)
        Log.i(TAG, "Direct PH-only discovery completed: ${updatedList.size} upcoming PH conferences active.")

        updatedList
    }

    private fun mergeConferences(existing: Conference, fresh: Conference): Conference {
        return fresh.copy(
            id = existing.id.ifBlank { fresh.id },
            organizer = if (fresh.organizer != "Not announced") fresh.organizer else existing.organizer,
            description = if (fresh.description != "Not available") fresh.description else existing.description,
            feeType = if (fresh.feeType != "unknown") fresh.feeType else existing.feeType,
            feeAmount = if (fresh.feeAmount != "Not announced") fresh.feeAmount else existing.feeAmount,
            formattedDate = fresh.formattedDate.ifBlank { existing.formattedDate },
            cfpUrl = fresh.cfpUrl ?: existing.cfpUrl,
            cfpDeadline = fresh.cfpDeadline ?: existing.cfpDeadline,
            hasCfpOpen = fresh.hasCfpOpen || existing.hasCfpOpen,
            isBookmarked = existing.isBookmarked
        )
    }

    private fun fetchDevEventsPh(todayStr: String): List<Conference> {
        val list = mutableListOf<Conference>()
        val html = downloadUrl(DEV_EVENTS_PH_URL) ?: return list
        for (rawBlock in extractJsonLdBlocks(html)) {
            try {
                val parsedItems = when {
                    rawBlock.startsWith("[") -> {
                        val arr = JSONArray(rawBlock)
                        (0 until arr.length()).mapNotNull { arr.optJSONObject(it) }
                    }
                    rawBlock.startsWith("{") -> listOf(JSONObject(rawBlock))
                    else -> emptyList()
                }
                for (item in parsedItems) {
                    val type = item.optCleanString("@type")
                    if (type !in listOf("Event", "EducationEvent", "BusinessEvent")) continue

                    // dev.events/AS/PH injects sponsored online courses with missing location
                    val locObj = item.optJSONObject("location") ?: continue
                    val locName = locObj.optCleanString("name")
                    val addrObj = locObj.optJSONObject("address")
                    val city = addrObj?.optCleanString("addressLocality").orEmpty()
                    val region = addrObj?.optCleanString("addressRegion").orEmpty()
                    val addrCountry = when (val rawCountry = addrObj?.opt("addressCountry")) {
                        is JSONObject -> rawCountry.optCleanString("name")
                        is String -> rawCountry.trim().takeUnless { it.equals("null", ignoreCase = true) }.orEmpty()
                        else -> ""
                    }
                    val combinedLoc = listOf(locName, region).filter { it.isNotEmpty() }.joinToString(", ")

                    if (!isPhilippinesLocation(addrCountry.ifEmpty { null }, city, combinedLoc)) continue

                    val name = item.optCleanString("name")
                    val url = item.optCleanString("url")
                    val startDate = item.optCleanString("startDate").take(10)
                    val endDate = item.optCleanString("endDate").take(10).ifEmpty { startDate }
                    if (name.isEmpty() || !isSafeHttpUrl(url) || !isUpcomingOrOngoing(startDate, endDate, todayStr)) continue

                    val desc = item.optCleanString("description", "Not available")
                    val descForCat = if (desc == "Not available") "" else desc
                    val attendance = item.optCleanString("eventAttendanceMode")
                    val format = when {
                        attendance.contains("MixedEventAttendanceMode") -> "hybrid"
                        attendance.contains("OnlineEventAttendanceMode") -> "virtual"
                        else -> "in_person"
                    }
                    val displayCity = city.ifEmpty { locName.substringBefore(",").trim().ifEmpty { "Manila" } }
                    val locStr = "🇵🇭 $displayCity, Philippines"

                    list.add(
                        Conference(
                            id = generateClusterId(name, startDate, url),
                            name = name,
                            category = inferCategory("$name $descForCat"),
                            source = "ph_live",
                            startDate = startDate,
                            endDate = endDate,
                            url = url,
                            description = desc,
                            city = displayCity,
                            country = "Philippines",
                            isoCountry = "PH",
                            location = locName.ifEmpty { "$displayCity, Philippines" },
                            locationStr = locStr,
                            formattedDate = formatDateRange(startDate, endDate),
                            format = format,
                            isOnline = format in listOf("virtual", "hybrid"),
                            isPhilippines = true,
                            geographicTier = "local_ph",
                            targetAudiences = listOf("Developers", "Students"),
                            eligibility = "Open to Students & Professionals (Student-Friendly)",
                            isStudentFriendly = true,
                            verificationStatus = "verified",
                            status = "scheduled"
                        )
                    )
                }
            } catch (_: Exception) {
                // Ignore malformed JSON-LD block
            }
        }
        return list
    }

    private fun fetchGdgPh(todayStr: String): List<Conference> {
        val list = mutableListOf<Conference>()
        val raw = downloadUrl(GDG_PH_API_URL) ?: return list
        return try {
            val root = JSONObject(raw)
            val results = root.optJSONArray("results") ?: return list
            for (i in 0 until results.length()) {
                val item = results.optJSONObject(i) ?: continue
                if (!item.optCleanString("chapter_country_code").equals("PH", ignoreCase = true)) {
                    continue
                }

                val name = item.optCleanString("title")
                val url = item.optCleanString("url")
                val startIso = item.optCleanString("start_date_iso").ifEmpty { item.optCleanString("start_date") }
                val endIso = item.optCleanString("end_date_iso").ifEmpty { item.optCleanString("end_date") }
                val startDate = startIso.take(10)
                val endDate = endIso.take(10).ifEmpty { startDate }
                if (name.isEmpty() || !isSafeHttpUrl(url) || !isUpcomingOrOngoing(startDate, endDate, todayStr)) continue

                val chapterCity = item.optCleanString("chapter_city")
                val chapterLoc = item.optCleanString("chapter_location")
                val chapterTitle = item.optCleanString("chapter_title", "GDG Philippines")
                val locCity = chapterLoc.substringBefore(",").trim()
                val titleCity = if (chapterTitle.contains("philippines", ignoreCase = true) && chapterTitle.contains("-")) {
                    chapterTitle.substringAfterLast("-").substringBefore(",").trim()
                } else ""
                val displayCity = when {
                    chapterCity.isNotEmpty() && isPhilippinesLocation(null, chapterCity) -> chapterCity
                    locCity.isNotEmpty() && isPhilippinesLocation(null, locCity) -> locCity
                    titleCity.isNotEmpty() && !titleCity.equals("philippines", ignoreCase = true) -> titleCity
                    else -> "Philippines"
                }

                val desc = item.optCleanString("description_short", "Not available")
                val descForCat = if (desc == "Not available") "" else desc
                val virtualType = item.optCleanString("virtual_event_type").lowercase(Locale.US)
                val format = if (virtualType.isNotEmpty() && virtualType !in listOf("none", "false", "in_person", "offline")) {
                    if (chapterLoc.isNotEmpty()) "hybrid" else "virtual"
                } else {
                    "in_person"
                }

                val eventTypeTitle = item.optCleanString("event_type_title")
                val isFree = eventTypeTitle.contains("free", ignoreCase = true)

                list.add(
                    Conference(
                        id = generateClusterId(name, startDate, url),
                        name = name,
                        category = inferCategory("$name $descForCat"),
                        source = "ph_live",
                        startDate = startDate,
                        endDate = endDate,
                        url = url,
                        description = desc,
                        organizer = chapterTitle,
                        city = displayCity,
                        country = "Philippines",
                        isoCountry = "PH",
                        location = chapterLoc.ifEmpty { "$displayCity, Philippines" },
                        locationStr = "🇵🇭 $displayCity, Philippines",
                        formattedDate = formatDateRange(startDate, endDate),
                        format = format,
                        isOnline = format in listOf("virtual", "hybrid"),
                        isPhilippines = true,
                        geographicTier = "local_ph",
                        feeType = if (isFree) "free" else "unknown",
                        feeAmount = if (isFree) "Free (Registration required)" else "Not announced",
                        isFree = isFree,
                        targetAudiences = listOf("Developers", "Students"),
                        eligibility = "Open to Students & Professionals (Student-Friendly)",
                        isStudentFriendly = true,
                        verificationStatus = "verified",
                        status = "scheduled"
                    )
                )
            }
            list
        } catch (_: Exception) {
            list
        }
    }

    private fun parseConfsTechItem(item: JSONObject, defaultCategory: String, todayStr: String): Conference? {
        val name = item.optCleanString("name")
        val startDate = item.optCleanString("startDate")
        val url = item.optCleanString("url")
        if (name.isEmpty() || startDate.isEmpty() || !isSafeHttpUrl(url)) return null

        val endDate = item.optCleanString("endDate").ifEmpty { startDate }
        if (!isUpcomingOrOngoing(startDate, endDate, todayStr)) return null

        val city = item.optCleanString("city")
        val country = item.optCleanString("country")
        if (!isPhilippinesLocation(country, city)) return null

        val online = item.optBoolean("online", false)
        val cfpUrl = item.optCleanNullableString("cfpUrl")?.takeIf { isSafeHttpUrl(it) }
        val cfpEndDate = item.optCleanNullableString("cfpEndDate")

        val format = when {
            online && (city.isNotEmpty() || country.isNotEmpty()) -> "hybrid"
            online -> "virtual"
            else -> "in_person"
        }

        val displayCity = city.ifEmpty { "Manila" }
        val locStr = "🇵🇭 $displayCity, Philippines"

        return Conference(
            id = generateClusterId(name, startDate, url),
            name = name,
            category = defaultCategory,
            source = "confs.tech",
            startDate = startDate,
            endDate = endDate,
            url = url,
            city = displayCity,
            country = "Philippines",
            isoCountry = "PH",
            location = "$displayCity, Philippines",
            locationStr = locStr,
            formattedDate = formatDateRange(startDate, endDate),
            format = format,
            isOnline = format in listOf("virtual", "hybrid"),
            isPhilippines = true,
            geographicTier = "local_ph",
            cfpUrl = cfpUrl,
            cfpDeadline = cfpEndDate,
            hasCfpOpen = !cfpEndDate.isNullOrBlank(),
            targetAudiences = listOf("Developers", "Students"),
            eligibility = "Open to Students & Professionals (Student-Friendly)",
            isStudentFriendly = true,
            verificationStatus = "verified",
            status = "scheduled"
        )
    }

    private fun normalizeEventKey(name: String, startDate: String): String {
        val cleanName = name.lowercase(Locale.US).replace(Regex("[^a-z0-9]"), "")
        return "${cleanName}_$startDate"
    }

    private fun downloadUrl(urlString: String): String? {
        var conn: HttpURLConnection? = null
        return try {
            val url = URL(urlString)
            conn = (url.openConnection() as HttpURLConnection).apply {
                connectTimeout = 8000
                readTimeout = 10000
                requestMethod = "GET"
                setRequestProperty("User-Agent", "TechConfNotifier-Android/2.0")
            }
            if (conn.responseCode == 200) {
                val out = ByteArrayOutputStream()
                val buf = ByteArray(8192)
                var total = 0
                conn.inputStream.use { stream ->
                    while (true) {
                        val read = stream.read(buf)
                        if (read == -1) break
                        total += read
                        if (total > MAX_RESPONSE_BYTES) return null
                        out.write(buf, 0, read)
                    }
                }
                out.toString("UTF-8")
            } else {
                null
            }
        } catch (_: Exception) {
            null
        } finally {
            conn?.disconnect()
        }
    }
}
