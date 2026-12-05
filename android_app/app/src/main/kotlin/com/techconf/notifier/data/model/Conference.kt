package com.techconf.notifier.data.model

import org.json.JSONArray
import org.json.JSONObject
import java.io.Serializable

val MANDATORY_CATEGORIES = listOf(
    "Computer Science",
    "Information Technology",
    "Software Engineering",
    "Artificial Intelligence and Machine Learning",
    "Data Science and Analytics",
    "Cybersecurity",
    "Networking and Telecommunications",
    "Cloud Computing and DevOps",
    "Web and Mobile Development",
    "Game Development",
    "Robotics and Internet of Things",
    "Information Systems",
    "Database Management",
    "Computer Engineering",
    "Emerging Technologies",
    "Technology Entrepreneurship and Innovation"
)

data class Conference(
    val id: String,
    val name: String,
    val category: String = "Information Technology",
    val source: String = "unknown",
    val startDate: String, // YYYY-MM-DD
    val endDate: String? = null,
    val url: String = "",
    val normalizedName: String = "",
    val seriesSlug: String? = null,
    val subcategory: String? = null,
    val secondaryCategories: List<String> = emptyList(),
    val description: String = "Not available",
    val organizer: String = "Not announced",
    val startTime: String? = "Not announced",
    val timezone: String = "Asia/Manila",
    val location: String = "Not announced",
    val city: String = "Not announced",
    val country: String = "Not announced",
    val isoCountry: String? = null,
    val geographicTier: String = "international", // local_ph, sea_asean, international
    val format: String = "in_person", // in_person, virtual, hybrid
    val eventType: String = "conference", // conference, convention, summit, workshop, hackathon, meetup
    val registrationUrl: String? = null,
    val registrationDeadline: String? = null,
    val cfpDeadline: String? = null,
    val cfpUrl: String? = null,
    val feeType: String = "unknown", // free, paid, unknown
    val feeAmount: String = "Not announced",
    val status: String = "scheduled", // scheduled, ongoing, postponed, rescheduled, cancelled, completed
    val verificationStatus: String = "unverified", // verified, provisional, unverified, dead_link
    val confidenceScore: Double = 0.5,
    val targetAudiences: List<String> = listOf("Developers", "Students"),
    val eligibility: String = "Open to Students & Professionals (Student-Friendly)",
    val isStudentFriendly: Boolean = true,
    val locationStr: String = "",
    val formattedDate: String = "",
    val daysUntil: Int = 0,
    val statusLabel: String = "",
    val isOnline: Boolean = false,
    val isPhilippines: Boolean = false,
    val isFree: Boolean = false,
    val hasCfpOpen: Boolean = false,
    val isBookmarked: Boolean = false
) : Serializable {

    val isUrgent: Boolean
        get() = daysUntil in 0..3

    val isThisWeek: Boolean
        get() = daysUntil in 0..7

    val displayCountdownBadge: String
        get() = when {
            status == "cancelled" -> "CANCELLED"
            status == "postponed" -> "POSTPONED"
            statusLabel.contains("Ongoing", ignoreCase = true) -> "Ongoing"
            daysUntil < 0 -> "Completed"
            daysUntil == 0 -> "TODAY!"
            daysUntil == 1 -> "Tomorrow"
            daysUntil <= 7 -> "In $daysUntil Days"
            daysUntil <= 30 -> "In $daysUntil Days"
            else -> "In ${daysUntil / 30} Mo"
        }

    val displayFormatLabel: String
        get() = when (format.lowercase()) {
            "virtual" -> "Virtual / Online"
            "hybrid" -> "Hybrid"
            else -> "In-Person"
        }

    fun toJson(): JSONObject {
        val obj = JSONObject()
        obj.put("id", id)
        obj.put("name", name)
        obj.put("category", category)
        obj.put("source", source)
        obj.put("start_date", startDate)
        obj.put("end_date", endDate ?: JSONObject.NULL)
        obj.put("url", url)
        obj.put("normalized_name", normalizedName)
        obj.put("series_slug", seriesSlug ?: JSONObject.NULL)
        obj.put("subcategory", subcategory ?: JSONObject.NULL)
        obj.put("secondary_categories", JSONArray(secondaryCategories))
        obj.put("description", description)
        obj.put("organizer", organizer)
        obj.put("start_time", startTime ?: JSONObject.NULL)
        obj.put("timezone", timezone)
        obj.put("location", location)
        obj.put("city", city)
        obj.put("country", country)
        obj.put("iso_country", isoCountry ?: JSONObject.NULL)
        obj.put("geographic_tier", geographicTier)
        obj.put("format", format)
        obj.put("event_type", eventType)
        obj.put("registration_url", registrationUrl ?: JSONObject.NULL)
        obj.put("registration_deadline", registrationDeadline ?: JSONObject.NULL)
        obj.put("cfp_deadline", cfpDeadline ?: JSONObject.NULL)
        obj.put("cfp_url", cfpUrl ?: JSONObject.NULL)
        obj.put("fee_type", feeType)
        obj.put("fee_amount", feeAmount)
        obj.put("status", status)
        obj.put("verification_status", verificationStatus)
        obj.put("confidence_score", confidenceScore)
        obj.put("target_audiences", JSONArray(targetAudiences))
        obj.put("eligibility", eligibility)
        obj.put("is_student_friendly", isStudentFriendly)
        obj.put("location_str", locationStr)
        obj.put("formatted_date", formattedDate)
        obj.put("days_until", daysUntil)
        obj.put("status_label", statusLabel)
        obj.put("is_online", isOnline)
        obj.put("is_philippines", isPhilippines)
        obj.put("is_free", isFree)
        obj.put("has_cfp_open", hasCfpOpen)
        obj.put("is_bookmarked", isBookmarked)
        return obj
    }

    companion object {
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

        fun fromJson(json: JSONObject): Conference {
            val secCats = mutableListOf<String>()
            val secCatsArr = json.optJSONArray("secondary_categories")
            if (secCatsArr != null) {
                for (i in 0 until secCatsArr.length()) {
                    val v = secCatsArr.optString(i, "").trim()
                    if (v.isNotEmpty() && !v.equals("null", ignoreCase = true)) {
                        secCats.add(v)
                    }
                }
            }

            val audiences = mutableListOf<String>()
            val audArr = json.optJSONArray("target_audiences")
            if (audArr != null) {
                for (i in 0 until audArr.length()) {
                    val v = audArr.optString(i, "").trim()
                    if (v.isNotEmpty() && !v.equals("null", ignoreCase = true)) {
                        audiences.add(v)
                    }
                }
            }
            if (audiences.isEmpty()) {
                audiences.add("Developers")
                audiences.add("Students")
            }

            val isStudentVal = json.optBoolean("is_student_friendly", true)
            val eligVal = json.optCleanString("eligibility", "Open to Students & Professionals (Student-Friendly)")
            if (isStudentVal && !audiences.contains("Students")) {
                audiences.add("Students")
            }

            val formatVal = json.optCleanString("format", "in_person")
            val isOnlineVal = json.optBoolean("is_online", formatVal in listOf("virtual", "hybrid"))
            val geoTier = json.optCleanString("geographic_tier", "international")
            val isPhVal = json.optBoolean("is_philippines", geoTier == "local_ph")

            return Conference(
                id = json.optCleanString("id"),
                name = json.optCleanString("name", "Unnamed Conference"),
                category = json.optCleanString("category", "Information Technology"),
                source = json.optCleanString("source", "unknown"),
                startDate = json.optCleanString("start_date"),
                endDate = json.optCleanNullableString("end_date"),
                url = json.optCleanString("url"),
                normalizedName = json.optCleanString("normalized_name"),
                seriesSlug = json.optCleanNullableString("series_slug"),
                subcategory = json.optCleanNullableString("subcategory"),
                secondaryCategories = secCats,
                description = json.optCleanString("description", "Not available"),
                organizer = json.optCleanString("organizer", "Not announced"),
                startTime = json.optCleanNullableString("start_time") ?: "Not announced",
                timezone = json.optCleanString("timezone", "Asia/Manila"),
                location = json.optCleanString("location", "Not announced"),
                city = json.optCleanString("city", "Not announced"),
                country = json.optCleanString("country", "Not announced"),
                isoCountry = json.optCleanNullableString("iso_country"),
                geographicTier = geoTier,
                format = formatVal,
                eventType = json.optCleanString("event_type", "conference"),
                registrationUrl = json.optCleanNullableString("registration_url"),
                registrationDeadline = json.optCleanNullableString("registration_deadline"),
                cfpDeadline = json.optCleanNullableString("cfp_deadline"),
                cfpUrl = json.optCleanNullableString("cfp_url"),
                feeType = json.optCleanString("fee_type", "unknown"),
                feeAmount = json.optCleanString("fee_amount", "Not announced"),
                status = json.optCleanString("status", "scheduled"),
                verificationStatus = json.optCleanString("verification_status", "unverified"),
                confidenceScore = json.optDouble("confidence_score", 0.5),
                targetAudiences = audiences,
                eligibility = eligVal,
                isStudentFriendly = isStudentVal,
                locationStr = json.optCleanString("location_str"),
                formattedDate = json.optCleanString("formatted_date"),
                daysUntil = json.optInt("days_until", 0),
                statusLabel = json.optCleanString("status_label"),
                isOnline = isOnlineVal,
                isPhilippines = isPhVal,
                isFree = json.optBoolean("is_free", false),
                hasCfpOpen = json.optBoolean("has_cfp_open", false),
                isBookmarked = json.optBoolean("is_bookmarked", false)
            )
        }
    }
}

data class CategorySummary(
    val name: String,
    val count: Int
)

data class NotificationHistoryRecord(
    val id: Int,
    val eventId: String,
    val triggerType: String,
    val channel: String,
    val sentAt: String,
    val status: String
)

data class AlertSettings(
    val remind7d: Boolean = true,
    val remind3d: Boolean = true,
    val remind1d: Boolean = true,
    val remind0d: Boolean = true,
    val cfpAlerts: Boolean = true,
    val localPhOnly: Boolean = true,
    val syncIntervalHours: Int = 12
)
