from __future__ import annotations

import json
import logging
import time
import urllib.request
from datetime import date, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from tech_conf_notifier.classifier import EventClassifier
from tech_conf_notifier.fetchers.base import BaseFetcher
from tech_conf_notifier.models import Conference, MANILA_TZ, is_philippines_location

logger = logging.getLogger("tech_conf_notifier.fetchers.ph_live")

_MAX_RESPONSE_BYTES = 5 * 1024 * 1024  # 5 MB cap


def _is_safe_http_url(url: str) -> bool:
    """Validate that a URL uses http/https with a non-empty host."""
    try:
        parsed = urlparse((url or "").strip())
        return parsed.scheme.lower() in ("http", "https") and bool(parsed.netloc)
    except Exception:
        return False


class _JsonLdExtractor(HTMLParser):
    """Linear-time HTML parser extracting <script type='application/ld+json'> blocks."""

    def __init__(self) -> None:
        super().__init__()
        self._in_json_ld = False
        self._buf: List[str] = []
        self.blocks: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[tuple[str, Optional[str]]]) -> None:
        if tag.lower() == "script":
            attr_map = {k.lower(): (v or "").lower() for k, v in attrs}
            if attr_map.get("type") == "application/ld+json":
                self._in_json_ld = True
                self._buf = []

    def handle_data(self, data: str) -> None:
        if self._in_json_ld:
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script" and self._in_json_ld:
            self.blocks.append("".join(self._buf))
            self._in_json_ld = False
            self._buf = []


def _extract_json_ld_blocks(html_text: str) -> List[str]:
    parser = _JsonLdExtractor()
    parser.feed(html_text)
    parser.close()
    return parser.blocks


def _parse_iso_date(raw: Any) -> Optional[date]:
    """Parse an ISO date or timezone-aware datetime into an Asia/Manila date."""
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    if len(s) < 10:
        return None
    if len(s) > 10 and ("T" in s or "t" in s):
        try:
            iso = s[:-1] + "+00:00" if s.endswith(("Z", "z")) else s
            dt = datetime.fromisoformat(iso)
            if dt.tzinfo is not None:
                return dt.astimezone(MANILA_TZ).date()
            return dt.date()
        except ValueError:
            pass
    try:
        return datetime.strptime(s[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _extract_dev_events_location(loc_raw: Any) -> tuple[str, str, str]:
    """Extract (city, country, location_label) from a schema.org Event location field."""
    if isinstance(loc_raw, list):
        for entry in loc_raw:
            if isinstance(entry, dict) and entry.get("address"):
                loc_raw = entry
                break
        else:
            loc_raw = loc_raw[0] if loc_raw else None

    if isinstance(loc_raw, str):
        text = loc_raw.strip()
        city = text.split(",")[0].strip() if "," in text else text
        return city or "Not announced", "", text or "Not announced"

    if not isinstance(loc_raw, dict):
        return "Not announced", "", "Not announced"

    loc_name = str(loc_raw.get("name") or "").strip()
    addr = loc_raw.get("address")
    city = ""
    region = ""
    country = ""
    if isinstance(addr, dict):
        city = str(addr.get("addressLocality") or "").strip()
        region = str(addr.get("addressRegion") or "").strip()
        raw_country = addr.get("addressCountry")
        if isinstance(raw_country, dict):
            country = str(raw_country.get("name") or "").strip()
        elif isinstance(raw_country, str):
            country = raw_country.strip()
        # Only fall back to addressRegion as country when it explicitly names the Philippines
        if not country and region.lower() in ("philippines", "pilipinas", "ph", "phl"):
            country = region
    elif isinstance(addr, str):
        country = addr.strip()

    if not city and loc_name:
        city = loc_name.split(",")[0].strip()

    combined_label = loc_name or ", ".join(p for p in (city, region, country) if p) or "Not announced"
    return (
        city or "Not announced",
        country,
        combined_label,
    )


def _derive_gdg_city(item: Dict[str, Any]) -> str:
    """Derive a clean Philippine city from GDG Bevy event metadata."""
    chapter_loc = str(item.get("chapter_location") or "").strip()
    chapter_city = str(item.get("chapter_city") or "").strip()
    chapter_title = str(item.get("chapter_title") or "").strip()

    # Check chapter_location city part first if it explicitly carries (PH)
    if chapter_loc:
        loc_city = chapter_loc.split(",")[0].strip()
        if loc_city and is_philippines_location(None, loc_city, None, None):
            return loc_city

    # Check chapter_city strictly on its own (without chapter_location) to reject Bevy geocoding quirks
    if chapter_city and is_philippines_location(None, chapter_city, None, None):
        return chapter_city

    # Fallback to parsing chapter_title (e.g. "... - Cagayan de Oro City, Philippines")
    if "philippines" in chapter_title.lower() and "-" in chapter_title:
        tail = chapter_title.rsplit("-", 1)[-1].split(",")[0].strip()
        if tail and tail.lower() != "philippines":
            return tail

    return "Not announced"


class PhilippinesLiveFetcher(BaseFetcher):
    """
    Live fetcher for upcoming Philippines tech conferences and community events.
    Queries dev.events (Philippines) JSON-LD and the GDG Philippines Bevy API.
    """

    DEV_EVENTS_PH_URL = "https://dev.events/AS/PH"
    GDG_PH_API_URL = "https://gdg.community.dev/api/search/event?q=Philippines&status=Live"

    def __init__(self, cache_dir: str | Path = ".cache/ph_live", cache_ttl_hours: int = 12):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.cache_ttl_seconds = cache_ttl_hours * 3600

    @property
    def name(self) -> str:
        return "ph_live"

    def _get_cached_or_download(
        self,
        url: str,
        cache_filename: str,
        accept: str,
        expect_json: bool = False,
    ) -> Optional[str]:
        cache_file = self.cache_dir / cache_filename
        if cache_file.exists():
            age = time.time() - cache_file.stat().st_mtime
            if age < self.cache_ttl_seconds:
                try:
                    return cache_file.read_text(encoding="utf-8")
                except Exception as e:
                    logger.warning(f"Error reading cache {cache_file}: {e}")

        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0 (compatible; TechConferenceNotifier/2.0)",
                    "Accept": accept,
                },
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                if resp.status == 200:
                    raw_bytes = resp.read(_MAX_RESPONSE_BYTES + 1)
                    if len(raw_bytes) > _MAX_RESPONSE_BYTES:
                        logger.warning(f"Response from {url} exceeded {_MAX_RESPONSE_BYTES} byte limit; skipping")
                        return None
                    raw_text = raw_bytes.decode("utf-8", errors="replace")
                    if expect_json:
                        json.loads(raw_text)
                    cache_file.write_text(raw_text, encoding="utf-8")
                    return raw_text
        except Exception as e:
            logger.debug(f"Failed to fetch {url}: {e}")

        if cache_file.exists():
            try:
                return cache_file.read_text(encoding="utf-8")
            except Exception:
                pass
        return None

    def _fetch_dev_events_ph(self, start_date: date, end_date: date) -> List[Conference]:
        html = self._get_cached_or_download(
            self.DEV_EVENTS_PH_URL,
            "dev_events_ph.html",
            "text/html,application/xhtml+xml",
        )
        if not html:
            return []

        events: List[Conference] = []
        for raw_block in _extract_json_ld_blocks(html):
            try:
                data = json.loads(raw_block.strip())
            except json.JSONDecodeError:
                continue

            items = data if isinstance(data, list) else [data]
            for item in items:
                if not isinstance(item, dict):
                    continue
                if item.get("@type") not in ("Event", "EducationEvent", "BusinessEvent"):
                    continue

                # dev.events/AS/PH injects sponsored online courses with location=None; reject non-PH
                loc_raw = item.get("location")
                if not loc_raw:
                    continue
                city, country, loc_label = _extract_dev_events_location(loc_raw)
                if not is_philippines_location(country or None, city, None, loc_label):
                    continue

                conf_start = _parse_iso_date(item.get("startDate"))
                if not conf_start:
                    continue
                conf_end = _parse_iso_date(item.get("endDate")) or conf_start
                if conf_end < start_date or conf_start > end_date:
                    continue

                name = str(item.get("name") or "").strip()[:250]
                url = str(item.get("url") or "").strip()
                if not name or not _is_safe_http_url(url):
                    continue

                description = str(item.get("description") or "Not available").strip()
                desc_for_cls = "" if description == "Not available" else description
                is_tech, _ = EventClassifier.is_tech_event(name, desc_for_cls)
                if not is_tech:
                    continue

                attendance = str(item.get("eventAttendanceMode") or "")
                if "MixedEventAttendanceMode" in attendance:
                    fmt = "hybrid"
                elif "OnlineEventAttendanceMode" in attendance:
                    fmt = "virtual"
                else:
                    fmt = "in_person"

                primary_cat, sec_cats, conf_score = EventClassifier.classify(name, desc_for_cls)
                audiences = EventClassifier.detect_audiences(name, desc_for_cls)

                events.append(
                    Conference(
                        name=name,
                        category=primary_cat,
                        secondary_categories=sec_cats,
                        confidence_score=max(conf_score, 0.92),
                        target_audiences=audiences,
                        source=self.name,
                        start_date=conf_start,
                        end_date=conf_end,
                        city=city,
                        country="Philippines",
                        iso_country="PH",
                        location=loc_label,
                        format=fmt,
                        url=url,
                        description=description,
                        verification_status="verified",
                        sources=[{"source_name": "dev.events (PH)", "url": url}],
                    )
                )
        return events

    def _fetch_gdg_ph(self, start_date: date, end_date: date) -> List[Conference]:
        events: List[Conference] = []
        next_url: Optional[str] = self.GDG_PH_API_URL
        page_num = 1
        max_pages = 5

        while next_url and page_num <= max_pages:
            cache_name = "gdg_ph.json" if page_num == 1 else f"gdg_ph_p{page_num}.json"
            raw_json = self._get_cached_or_download(
                next_url,
                cache_name,
                "application/json",
                expect_json=True,
            )
            if not raw_json:
                break

            try:
                payload = json.loads(raw_json)
            except json.JSONDecodeError:
                break

            results = payload.get("results", []) if isinstance(payload, dict) else []
            if not isinstance(results, list):
                break

            for item in results:
                if not isinstance(item, dict):
                    continue
                if str(item.get("chapter_country_code") or "").strip().upper() != "PH":
                    continue

                conf_start = _parse_iso_date(item.get("start_date_iso") or item.get("start_date"))
                if not conf_start:
                    continue
                conf_end = _parse_iso_date(item.get("end_date_iso") or item.get("end_date")) or conf_start
                if conf_end < start_date or conf_start > end_date:
                    continue

                name = str(item.get("title") or "").strip()[:250]
                url = str(item.get("url") or "").strip()
                if not name or not _is_safe_http_url(url):
                    continue

                description = str(item.get("description_short") or "Not available").strip()
                desc_for_cls = "" if description == "Not available" else description
                is_tech, _ = EventClassifier.is_tech_event(name, desc_for_cls)
                if not is_tech:
                    continue

                city = _derive_gdg_city(item)
                chapter_loc = str(item.get("chapter_location") or "").strip()
                organizer = str(item.get("chapter_title") or "GDG Philippines").strip()

                virtual_type = str(item.get("virtual_event_type") or "").strip().lower()
                if virtual_type and virtual_type not in ("none", "false", "in_person", "offline"):
                    fmt = "hybrid" if chapter_loc else "virtual"
                else:
                    fmt = "in_person"

                event_type_title = str(item.get("event_type_title") or "").strip()
                is_free = "free" in event_type_title.lower()

                primary_cat, sec_cats, conf_score = EventClassifier.classify(name, desc_for_cls)
                audiences = EventClassifier.detect_audiences(name, desc_for_cls)

                events.append(
                    Conference(
                        name=name,
                        category=primary_cat,
                        secondary_categories=sec_cats,
                        confidence_score=max(conf_score, 0.95),
                        target_audiences=audiences,
                        source=self.name,
                        start_date=conf_start,
                        end_date=conf_end,
                        city=city,
                        country="Philippines",
                        iso_country="PH",
                        location=chapter_loc or (f"{city}, Philippines" if city != "Not announced" else "Philippines"),
                        format=fmt,
                        organizer=organizer,
                        url=url,
                        description=description,
                        fee_type="free" if is_free else "unknown",
                        fee_amount="Free (Registration required)" if is_free else "Not announced",
                        verification_status="verified",
                        sources=[{"source_name": "GDG Philippines", "url": url}],
                    )
                )

            links = payload.get("links") if isinstance(payload, dict) else None
            cand_next = links.get("next") if isinstance(links, dict) else None
            next_url = cand_next if isinstance(cand_next, str) and _is_safe_http_url(cand_next) else None
            page_num += 1

        return events

    def fetch(self, start_date: date, end_date: date, topics: List[str] | None = None) -> List[Conference]:
        conferences: List[Conference] = []
        seen_ids = set()

        for loader in (self._fetch_dev_events_ph, self._fetch_gdg_ph):
            try:
                for conf in loader(start_date, end_date):
                    if conf.id not in seen_ids:
                        seen_ids.add(conf.id)
                        conferences.append(conf)
            except Exception as e:
                logger.warning(f"PH live source error in {loader.__name__}: {e}")

        return conferences
