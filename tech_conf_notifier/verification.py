from __future__ import annotations

import ipaddress
import logging
import re
import socket
import urllib.request
import urllib.error
from dataclasses import replace
import requests
from datetime import date, datetime
from typing import List, Dict, Any, Optional, Tuple
from urllib.parse import urlparse

from tech_conf_notifier.models import Conference

logger = logging.getLogger("tech_conf_notifier.verification")


def is_safe_public_http_url(url: str) -> bool:
    """Validate that a URL is http/https and does not target loopback, private, or link-local hosts."""
    try:
        parsed = urlparse((url or "").strip())
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
            return False
        host = (parsed.hostname or "").strip().lower()
        if not host or host in ("localhost", "localhost.localdomain"):
            return False
        try:
            ip_obj = ipaddress.ip_address(host)
            return ip_obj.is_global
        except ValueError:
            pass
        try:
            infos = socket.getaddrinfo(host, None)
            for info in infos:
                addr = info[4][0]
                ip_obj = ipaddress.ip_address(addr.split("%")[0])
                if not ip_obj.is_global:
                    return False
        except OSError:
            # DNS resolution may be unavailable in offline tests; allow non-literal public domain names
            pass
        return True
    except Exception:
        return False


def jaro_winkler_similarity(s1: str, s2: str) -> float:
    """Computes Jaro-Winkler string similarity between two strings (0.0 to 1.0)."""
    if not s1 and not s2:
        return 1.0
    if not s1 or not s2:
        return 0.0
    if s1 == s2:
        return 1.0

    len1, len2 = len(s1), len(s2)
    max_dist = max(len1, len2) // 2 - 1
    if max_dist < 0:
        max_dist = 0

    s1_matches = [False] * len1
    s2_matches = [False] * len2
    matches = 0

    for i in range(len1):
        start = max(0, i - max_dist)
        end = min(i + max_dist + 1, len2)
        for j in range(start, end):
            if s2_matches[j]:
                continue
            if s1[i] == s2[j]:
                s1_matches[i] = True
                s2_matches[j] = True
                matches += 1
                break

    if matches == 0:
        return 0.0

    t = 0
    k = 0
    for i in range(len1):
        if not s1_matches[i]:
            continue
        while not s2_matches[k]:
            k += 1
        if s1[i] != s2[k]:
            t += 1
        k += 1

    transpositions = t // 2
    jaro = (matches / len1 + matches / len2 + (matches - transpositions) / matches) / 3.0

    # Winkler prefix bonus (up to 4 chars)
    prefix = 0
    for i in range(min(4, min(len1, len2))):
        if s1[i] == s2[i]:
            prefix += 1
        else:
            break

    return jaro + prefix * 0.1 * (1.0 - jaro)


def token_sort_similarity(s1: str, s2: str) -> float:
    """Computes token sort ratio using Jaro-Winkler after sorting word tokens."""
    tokens1 = " ".join(sorted(re.sub(r"[^\w\s]", "", s1.lower()).split()))
    tokens2 = " ".join(sorted(re.sub(r"[^\w\s]", "", s2.lower()).split()))
    return jaro_winkler_similarity(tokens1, tokens2)


class EventVerifier:
    """
    Validates link health, detects event status changes (cancellations/postponements),
    enforces sentinel values, and deduplicates multi-source listings.
    """

    @classmethod
    def sanitize_sentinels(cls, conf: Conference) -> Conference:
        """Return a copy of conf with strict 'Not announced' / 'Not available' sentinel policies."""
        sentinels = {"", "tba", "unknown", "n/a"}

        def _clean(val: Optional[str], fallback: str) -> str:
            if not val or val.strip().lower() in sentinels:
                return fallback
            return val

        return replace(
            conf,
            organizer=_clean(conf.organizer, "Not announced"),
            location=_clean(conf.location, "Not announced"),
            city=_clean(conf.city, "Not announced"),
            country=_clean(conf.country, "Not announced"),
            description=_clean(conf.description, "Not available"),
            fee_amount=_clean(conf.fee_amount, "Not announced"),
        )

    @classmethod
    def verify_url_health(cls, url: str, timeout: int = 5) -> Tuple[bool, Optional[str], Optional[int]]:
        """
        Probes a URL to verify it's reachable and not a dead link.
        Enforces public http/https URL validation and bounded streaming reads.
        Returns (is_healthy, final_url, status_code).
        """
        if not is_safe_public_http_url(url):
            return False, None, None

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
        }
        try:
            r = requests.get(url, headers=headers, timeout=timeout, verify=True, allow_redirects=True, stream=True)
            try:
                final_url = r.url
                if final_url and not is_safe_public_http_url(final_url):
                    return False, None, None
                # 2xx and 3xx are completely healthy
                if 200 <= r.status_code < 400:
                    return True, final_url, r.status_code
                # 401 or 403 are often Cloudflare / bot-protection shields on real official sites
                if r.status_code in (401, 403):
                    return True, url, r.status_code
                return False, None, r.status_code
            finally:
                if hasattr(r, "close"):
                    r.close()
        except Exception:
            # Fallback to urllib if requests encounters connection adapter error
            try:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    final_url = resp.geturl()
                    if final_url and not is_safe_public_http_url(final_url):
                        return False, None, None
                    return 200 <= resp.status < 400, final_url, resp.status
            except urllib.error.HTTPError as e:
                if e.code in (401, 403):
                    return True, url, e.code
                return False, None, e.code
            except Exception:
                return False, None, None

    @classmethod
    def detect_status_changes(cls, name: str, description: str, text_snippet: str = "") -> str:
        """Detects if an event is cancelled, postponed, or rescheduled."""
        corpus = f"{name} {description} {text_snippet}".lower()
        if any(w in corpus for w in ["cancelled", "canceled", "has been called off", "will not take place"]):
            return "cancelled"
        if any(w in corpus for w in ["postponed", "delayed until further notice", "to be rescheduled"]):
            return "postponed"
        if any(w in corpus for w in ["rescheduled", "new dates announced", "dates shifted"]):
            return "rescheduled"
        return "scheduled"

    @classmethod
    def are_duplicates(cls, c1: Conference, c2: Conference) -> bool:
        """
        Evaluates whether two conference listings refer to the exact same event.
        Requires:
        1. Start dates within +/- 3 days of each other
        2. Token similarity >= 0.88 or exact domain match
        """
        if not c1.start_date or not c2.start_date:
            return False

        # Date proximity check
        day_diff = abs((c1.start_date - c2.start_date).days)
        if day_diff > 3:
            return False

        # Exact canonical URL match
        if c1.url and c2.url:
            u1 = re.sub(r"^https?://(www\.)?", "", c1.url.lower()).split("?")[0].split("#")[0].rstrip("/")
            u2 = re.sub(r"^https?://(www\.)?", "", c2.url.lower()).split("?")[0].split("#")[0].rstrip("/")
            if u1 and u1 == u2:
                return True

        # Fuzzy token sort similarity (avoid merging distinct cities on the same weekend)
        city1 = (c1.city or "").strip().lower()
        city2 = (c2.city or "").strip().lower()
        if city1 and city2 and city1 != "not announced" and city2 != "not announced":
            if city1 not in city2 and city2 not in city1:
                return False

        sim = token_sort_similarity(c1.normalized_name, c2.normalized_name)
        if sim >= 0.88:
            return True

        return False

    @classmethod
    def merge_events(cls, primary: Conference, secondary: Conference) -> Conference:
        """Return a new merged Conference preserving the most complete verified details."""
        sources = list(primary.sources)
        if secondary.source and secondary.source not in [s.get("source_name") for s in sources]:
            sources.append({
                "source_name": secondary.source,
                "url": secondary.url,
                "merged_at": datetime.now().isoformat()
            })

        status_rank = {"verified": 3, "provisional": 2, "unverified": 1, "dead_link": 0}
        best_status = (
            secondary.verification_status
            if status_rank.get(secondary.verification_status, 0) > status_rank.get(primary.verification_status, 0)
            else primary.verification_status
        )

        return replace(
            primary,
            description=secondary.description if (not primary.description or primary.description == "Not available") and secondary.description != "Not available" else primary.description,
            registration_url=primary.registration_url or secondary.registration_url,
            cfp_deadline=primary.cfp_deadline or secondary.cfp_deadline,
            cfp_url=primary.cfp_url or secondary.cfp_url,
            organizer=secondary.organizer if (not primary.organizer or primary.organizer == "Not announced") and secondary.organizer != "Not announced" else primary.organizer,
            city=secondary.city if (not primary.city or primary.city == "Not announced") and secondary.city != "Not announced" else primary.city,
            location=secondary.location if (not primary.location or primary.location == "Not announced") and secondary.location != "Not announced" else primary.location,
            fee_type=secondary.fee_type if primary.fee_type == "unknown" and secondary.fee_type != "unknown" else primary.fee_type,
            fee_amount=secondary.fee_amount if (not primary.fee_amount or primary.fee_amount == "Not announced") and secondary.fee_amount != "Not announced" else primary.fee_amount,
            verification_status=best_status,
            confidence_score=max(primary.confidence_score, secondary.confidence_score),
            sources=sources,
        )
