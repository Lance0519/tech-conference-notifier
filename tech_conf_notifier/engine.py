from __future__ import annotations

import logging
from dataclasses import replace
from datetime import date, datetime, timedelta
from typing import List, Dict, Any, Optional

from tech_conf_notifier.config import AppConfig
from tech_conf_notifier.database import Database
from tech_conf_notifier.fetchers import (
    ConfsTechFetcher, CCFDeadlinesFetcher, CustomJsonFetcher, RegionalPHFetcher, PhilippinesLiveFetcher
)
from tech_conf_notifier.models import Conference, MANILA_TZ
from tech_conf_notifier.notifiers import (
    DesktopToastNotifier, DiscordNotifier, TelegramNotifier, EmailNotifier, DigestNotifier
)
from tech_conf_notifier.verification import EventVerifier, is_safe_public_http_url

logger = logging.getLogger("tech_conf_notifier.engine")


class DiscoveryEngine:
    """
    Central Coordinator for the IT/Tech Conference Discovery and Notification Pipeline.
    Manages multi-source fetching, deduplication, database storage, and notification dispatch.
    """

    def __init__(self, config: Optional[AppConfig] = None, db_path: str = "tech_conferences.db"):
        self.config = config or AppConfig.load()
        self.db = Database.get_instance(db_path)
        ph_only = self._is_ph_only_mode()
        self.fetchers = [
            PhilippinesLiveFetcher(cache_ttl_hours=self.config.cache_ttl_hours),
            RegionalPHFetcher(),
            ConfsTechFetcher(cache_ttl_hours=self.config.cache_ttl_hours, ph_only=ph_only),
            CustomJsonFetcher(json_path=self.config.custom_conferences_file),
        ]
        if self.config.include_academic:
            self.fetchers.append(CCFDeadlinesFetcher(cache_ttl_hours=self.config.cache_ttl_hours))
        self._init_notifiers()

    def _normalized_country_targets(self) -> List[str]:
        raw = self.config.country_filter
        if isinstance(raw, str):
            raw_list = [raw]
        else:
            raw_list = list(raw or [])
        return [str(c).strip().lower() for c in raw_list if str(c).strip()]

    def _is_ph_only_mode(self) -> bool:
        """Return True when country_filter restricts discovery exclusively to the Philippines."""
        targets = self._normalized_country_targets()
        return bool(targets) and all(t in ("philippines", "ph", "phl") for t in targets)

    def _matches_config_filters(self, conf: Conference, today: date) -> bool:
        """Apply config-level country, format, keyword, and minimum-notice filters."""
        targets = self._normalized_country_targets()
        if targets:
            if self._is_ph_only_mode():
                if not conf.is_philippines:
                    return False
            else:
                conf_country = (conf.country or "").strip().lower()
                matched = any(
                    (t in ("philippines", "ph", "phl") and conf.is_philippines) or (t == conf_country)
                    for t in targets
                )
                if not matched:
                    return False

        fmt_filter = (self.config.format_filter or "all").strip().lower()
        if fmt_filter not in ("", "all"):
            if fmt_filter == "online":
                if not conf.is_online:
                    return False
            elif conf.format != fmt_filter:
                return False

        cleaned_keywords = [str(kw).strip().lower() for kw in (self.config.keywords or []) if str(kw).strip()]
        if cleaned_keywords:
            haystack = f"{conf.name} {conf.description} {conf.category}".lower()
            if not any(kw in haystack for kw in cleaned_keywords):
                return False

        if self.config.min_days_notice > 0:
            if (conf.start_date - today).days < self.config.min_days_notice:
                return False

        return True

    def _init_notifiers(self):
        self.notifiers = []

        # Desktop
        if self.config.notifiers.desktop.enabled:
            self.notifiers.append(DesktopToastNotifier(
                max_toasts=self.config.notifiers.desktop.max_toasts
            ))

        # Discord
        if self.config.notifiers.discord.enabled and self.config.notifiers.discord.webhook_url:
            self.notifiers.append(DiscordNotifier(
                webhook_url=self.config.notifiers.discord.webhook_url,
                mention_role=self.config.notifiers.discord.mention_role
            ))

        # Telegram
        if self.config.notifiers.telegram.enabled and self.config.notifiers.telegram.bot_token and self.config.notifiers.telegram.chat_id:
            self.notifiers.append(TelegramNotifier(
                bot_token=self.config.notifiers.telegram.bot_token,
                chat_id=self.config.notifiers.telegram.chat_id
            ))

        # Email
        if self.config.notifiers.email.enabled and self.config.notifiers.email.sender_email and self.config.notifiers.email.recipient_email:
            self.notifiers.append(EmailNotifier(
                smtp_server=self.config.notifiers.email.smtp_server,
                smtp_port=self.config.notifiers.email.smtp_port,
                sender_email=self.config.notifiers.email.sender_email,
                sender_password=self.config.notifiers.email.sender_password,
                recipient_email=self.config.notifiers.email.recipient_email,
                use_tls=self.config.notifiers.email.use_tls
            ))

        # Digest
        if self.config.notifiers.digest.enabled:
            self.notifiers.append(DigestNotifier(
                output_html=self.config.notifiers.digest.output_html,
                output_markdown=self.config.notifiers.digest.output_markdown
            ))

    def run_discovery(self) -> List[Conference]:
        """
        Executes an end-to-end event discovery, verification, and deduplication run.
        Returns the unified list of upcoming conferences.
        """
        today = datetime.now(MANILA_TZ).date()
        end_date = today + timedelta(days=self.config.days_lookahead)

        raw_events: List[Conference] = []
        for fetcher in self.fetchers:
            try:
                events = fetcher.fetch(start_date=today, end_date=end_date, topics=self.config.topics)
                logger.info(f"Fetcher {fetcher.name} discovered {len(events)} events")
                raw_events.extend(events)
            except Exception as e:
                logger.error(f"Error in fetcher {fetcher.name}: {e}")

        # Apply strict config filters, sanitize, and deduplicate
        clustered_events: List[Conference] = []
        for candidate in raw_events:
            candidate = EventVerifier.sanitize_sentinels(candidate)
            if not self._matches_config_filters(candidate, today):
                continue
            matched = False
            for idx, existing in enumerate(clustered_events):
                if EventVerifier.are_duplicates(existing, candidate):
                    clustered_events[idx] = EventVerifier.merge_events(existing, candidate)
                    matched = True
                    break
            if not matched:
                clustered_events.append(candidate)

        # Purge stale international events from SQLite when operating in Philippines-only mode
        if self._is_ph_only_mode():
            purged = self.db.purge_non_philippines_events()
            if purged:
                logger.info(f"Purged {purged} non-Philippines events from database")

        # Sort: Philippines first, then chronologically by start date
        def sort_key(c: Conference):
            is_ph_priority = 0 if c.is_philippines else 1
            return (is_ph_priority, c.start_date)

        clustered_events.sort(key=sort_key)

        # Persist to database
        for conf in clustered_events:
            self.db.upsert_conference(conf)

        logger.info(f"Total unified upcoming conferences: {len(clustered_events)}")
        return clustered_events

    def process_and_notify(self) -> Dict[str, Any]:
        """
        Performs full discovery, evaluates notification triggers, dispatches alerts,
        and generates digest files.
        """
        conferences = self.run_discovery()
        dead_ids = self.db.get_dead_link_event_ids()
        conferences = [
            c for c in conferences
            if c.verification_status != "dead_link" and c.id not in dead_ids
        ]
        if self._is_ph_only_mode():
            conferences = [c for c in conferences if c.is_philippines]
        today = datetime.now(MANILA_TZ).date()

        pending_triggers: List[tuple[Conference, str]] = []
        milestones = sorted(set(self.config.remind_days_before or [7, 1]), reverse=True)
        if 0 not in milestones:
            milestones.append(0)

        for conf in conferences:
            # Trigger 1: Newly discovered event
            if not self.db.is_notified(conf.id, "initial", "global"):
                pending_triggers.append((conf, "initial"))
                continue

            # Trigger 2: Milestone reminders
            d_until = conf.days_until
            for milestone in milestones:
                if d_until == milestone:
                    m_key = f"reminder_{milestone}d"
                    if not self.db.is_notified(conf.id, m_key, "global"):
                        pending_triggers.append((conf, m_key))
                        break

            # Trigger 3: CFP Deadlines (e.g. 14, 7, 3, 1 days before CFP close)
            if conf.cfp_deadline:
                cfp_days = (conf.cfp_deadline - today).days
                for cfp_milestone in [14, 7, 3, 1]:
                    if cfp_days == cfp_milestone:
                        c_key = f"cfp_{cfp_milestone}d"
                        if not self.db.is_notified(conf.id, c_key, "global"):
                            pending_triggers.append((conf, c_key))
                            break

        alerts_to_send: List[Conference] = [c for c, _ in pending_triggers]

        # Dispatch alerts first, then record delivery status
        dispatch_results = {}
        any_alert_channel_succeeded = False
        for notifier in self.notifiers:
            if notifier.name == "digest":
                res = notifier.notify(conferences)
            else:
                res = notifier.notify(alerts_to_send) if alerts_to_send else True
                if res and alerts_to_send:
                    any_alert_channel_succeeded = True
            dispatch_results[notifier.name] = res

        if pending_triggers:
            status_val = "success" if (any_alert_channel_succeeded or not any(n.name != "digest" for n in self.notifiers)) else "failed"
            for conf, trig_key in pending_triggers:
                self.db.record_notification(conf.id, trig_key, "global", status_val)

        return {
            "total_conferences": len(conferences),
            "alerts_sent": len(alerts_to_send),
            "dispatches": dispatch_results
        }

    def verify_all_urls(self, timeout: int = 6) -> Dict[str, Any]:
        """
        Actively verifies that all upcoming conferences have live, reachable official URLs.
        Updates status to 'verified' or 'dead_link'.
        """
        country = "Philippines" if self._is_ph_only_mode() else None
        conferences = self.db.get_upcoming_events(days_lookahead=365, country=country, exclude_dead_links=False)
        results = {"total": len(conferences), "verified": 0, "dead": 0, "details": []}

        for c in conferences:
            if not c.url or not c.url.startswith("http"):
                updated = replace(c, verification_status="dead_link")
                self.db.upsert_conference(updated, allow_verification_override=True)
                results["dead"] += 1
                results["details"].append({"name": c.name, "url": c.url, "status": "missing_url", "code": None})
                continue

            is_alive, final_url, status_code = EventVerifier.verify_url_health(c.url, timeout=timeout)
            if is_alive:
                new_url = final_url if (final_url and final_url != c.url and is_safe_public_http_url(final_url)) else c.url
                updated = replace(c, verification_status="verified", url=new_url)
                self.db.upsert_conference(updated, allow_verification_override=True)
                results["verified"] += 1
                results["details"].append({"name": updated.name, "url": updated.url, "status": "ok", "code": status_code})
            else:
                updated = replace(c, verification_status="dead_link")
                self.db.upsert_conference(updated, allow_verification_override=True)
                results["dead"] += 1
                results["details"].append({"name": c.name, "url": c.url, "status": "dead", "code": status_code})

        return results
