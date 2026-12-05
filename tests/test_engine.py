from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from unittest.mock import MagicMock

from tech_conf_notifier.config import AppConfig
from tech_conf_notifier.database import Database
from tech_conf_notifier.engine import DiscoveryEngine
from tech_conf_notifier.models import Conference


class _StubFetcher:
    def __init__(self, name: str, events: list[Conference]):
        self.name = name
        self._events = events

    def fetch(self, start_date: date, end_date: date, topics=None):
        return list(self._events)


class TestDiscoveryEnginePhOnly:
    """Verify DiscoveryEngine enforces Philippines-only filtering and DB purging."""

    def test_engine_drops_international_and_purges_stale_rows(
        self, isolated_db: Database, mock_manila_today: date, tmp_path: Path
    ):
        # Pre-seed stale international event in DB
        stale_intl = Conference(
            name="Stale Berlin Tech Conf",
            category="Software Engineering",
            start_date=mock_manila_today + timedelta(days=10),
            city="Berlin",
            country="Germany",
            url="https://berlin.example.com",
        )
        isolated_db.upsert_conference(stale_intl)

        cfg = AppConfig(
            country_filter=["Philippines"],
            include_academic=False,
            days_lookahead=180,
        )
        cfg.notifiers.desktop.enabled = False
        cfg.notifiers.digest.enabled = False

        engine = DiscoveryEngine(config=cfg, db_path=str(isolated_db.db_path))
        assert not any(f.name == "ccf-deadlines" for f in engine.fetchers)

        ph_event = Conference(
            name="Manila Cloud Summit",
            category="Cloud Computing and DevOps",
            start_date=mock_manila_today + timedelta(days=12),
            city="Taguig",
            country="Philippines",
            format="in_person",
            url="https://manilacloud.ph",
        )
        sg_event = Conference(
            name="Singapore Cloud Expo",
            category="Cloud Computing and DevOps",
            start_date=mock_manila_today + timedelta(days=12),
            city="Singapore",
            country="Singapore",
            format="in_person",
            url="https://sgcloud.sg",
        )
        engine.fetchers = [_StubFetcher("stub", [ph_event, sg_event])]

        discovered = engine.run_discovery()
        assert len(discovered) == 1
        assert discovered[0].name == "Manila Cloud Summit"
        assert discovered[0].is_philippines is True

        stored = isolated_db.get_upcoming_events(days_lookahead=180)
        assert len(stored) == 1
        assert stored[0].name == "Manila Cloud Summit"

    def test_engine_respects_format_and_keyword_filters(
        self, isolated_db: Database, mock_manila_today: date
    ):
        cfg = AppConfig(
            country_filter=["Philippines"],
            format_filter="in_person",
            keywords=["security"],
            include_academic=False,
        )
        cfg.notifiers.desktop.enabled = False
        cfg.notifiers.digest.enabled = False

        engine = DiscoveryEngine(config=cfg, db_path=str(isolated_db.db_path))
        c1 = Conference(
            name="PhilSec Manila",
            category="Cybersecurity",
            start_date=mock_manila_today + timedelta(days=10),
            city="Pasay",
            country="Philippines",
            format="in_person",
            url="https://philsec.ph",
        )
        c2 = Conference(
            name="Virtual Security Webinar PH",
            category="Cybersecurity",
            start_date=mock_manila_today + timedelta(days=11),
            city="Manila",
            country="Philippines",
            format="virtual",
            url="https://vsec.ph",
        )
        c3 = Conference(
            name="Python PH Meetup",
            category="Software Engineering",
            start_date=mock_manila_today + timedelta(days=12),
            city="Makati",
            country="Philippines",
            format="in_person",
            url="https://python.ph",
        )
        engine.fetchers = [_StubFetcher("stub", [c1, c2, c3])]

        discovered = engine.run_discovery()
        assert [c.name for c in discovered] == ["PhilSec Manila"]
