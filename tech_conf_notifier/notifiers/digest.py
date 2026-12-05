from __future__ import annotations

import html
import logging
from datetime import datetime
from pathlib import Path
from typing import List
from urllib.parse import urlparse

from tech_conf_notifier.models import Conference, MANILA_TZ
from tech_conf_notifier.notifiers.base import BaseNotifier

logger = logging.getLogger("tech_conf_notifier.notifiers.digest")


def _safe_http_url(url: str) -> str:
    """Return url only if it uses an http/https scheme with a host; otherwise '#'."""
    raw = (url or "").strip()
    try:
        parsed = urlparse(raw)
        if parsed.scheme.lower() in ("http", "https") and parsed.netloc:
            return raw
    except Exception:
        pass
    return "#"


def _safe_md_text(text: str) -> str:
    """Escape pipe and newline characters so Markdown tables cannot break."""
    return (text or "").replace("|", "\\|").replace("\r", " ").replace("\n", " ")


class DigestNotifier(BaseNotifier):
    """Generates local standalone HTML and Markdown digest reports."""

    def __init__(self, output_html: str = "upcoming_conferences.html", output_markdown: str = "upcoming_conferences.md"):
        self.output_html = output_html
        self.output_markdown = output_markdown

    @property
    def name(self) -> str:
        return "digest"

    def notify(self, conferences: List[Conference]) -> bool:
        try:
            live_confs = [c for c in conferences if c.verification_status != "dead_link"]
            self._write_markdown(live_confs)
            self._write_html(live_confs)
            return True
        except Exception as e:
            logger.error(f"Failed to generate digest files: {e}")
            return False

    def test_notification(self) -> bool:
        sample = [Conference(
            name="Sample Philippines Tech Summit 2026",
            category="Information Technology",
            start_date=datetime.now(MANILA_TZ).date(),
            city="Manila",
            country="Philippines",
            url="https://example.com"
        )]
        return self.notify(sample)

    def _write_markdown(self, conferences: List[Conference]) -> None:
        now_str = datetime.now(MANILA_TZ).strftime("%B %d, %Y %I:%M %p")
        lines = [
            "# 🇵🇭 Upcoming Philippines IT, Computer Science & Technology Conferences",
            f"*Generated on {now_str}*\n",
            "> 🎓 **Student & Learner Info:** Many Philippine tech conferences offer student discounts, academic tracks, and volunteer slots — check each event's official website for eligibility.\n",
            "| Event Name | Category | Date | Location | Format | Status | Official Link |",
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |"
        ]

        for c in conferences:
            flag = "🇵🇭 " if c.is_philippines else ""
            fmt = _safe_md_text(c.format.capitalize())
            student_tag = " 🎓 *(Student-Friendly)*" if c.is_student_friendly else ""
            safe_url = _safe_http_url(c.url)
            lines.append(
                f"| **{_safe_md_text(c.name)}**{student_tag} | {_safe_md_text(c.category)} | {_safe_md_text(c.formatted_date_range)} | {flag}{_safe_md_text(c.location_str)} | {fmt} | {_safe_md_text(c.status_label)} | [Visit Site]({safe_url}) |"
            )

        md_path = Path(self.output_markdown)
        md_path.parent.mkdir(parents=True, exist_ok=True)
        with open(md_path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

    def _write_html(self, conferences: List[Conference]) -> None:
        now_str = datetime.now(MANILA_TZ).strftime("%B %d, %Y %I:%M %p")
        cards_parts: List[str] = []

        for c in conferences:
            flag = "🇵🇭 " if c.is_philippines else "🌐 "
            badge_color = "#3b82f6"
            if c.category in ("Artificial Intelligence and Machine Learning", "Data Science and Analytics"):
                badge_color = "#8b5cf6"
            elif c.category == "Cybersecurity":
                badge_color = "#ef4444"
            elif c.category == "Cloud Computing and DevOps":
                badge_color = "#06b6d4"

            esc_cat = html.escape(c.category, quote=True)
            esc_country = html.escape(c.country, quote=True)
            esc_status = html.escape(c.status_label, quote=True)
            esc_name = html.escape(c.name, quote=True)
            esc_dates = html.escape(c.formatted_date_range, quote=True)
            esc_loc = html.escape(c.location_str, quote=True)
            esc_org = html.escape(c.organizer, quote=True)
            esc_desc = html.escape(c.description, quote=True) if c.description != "Not available" else ""
            esc_url = html.escape(_safe_http_url(c.url), quote=True)
            esc_elig = html.escape(c.eligibility, quote=True)

            cfp_html = f"<div class='cfp'>📝 CFP: {c.cfp_deadline.strftime('%b %d, %Y')}</div>" if c.cfp_deadline else ""
            fee_html = f"<span class='fee'>{html.escape(c.fee_amount, quote=True)}</span>" if c.fee_amount != "Not announced" else ""
            student_badge = "<span class='badge' style='background:#10b98122; color:#10b981; border:1px solid #10b98144;'>🎓 Student Friendly</span>" if c.is_student_friendly else ""

            cards_parts.append(f"""
            <div class="card" data-category="{esc_cat}" data-country="{esc_country}">
                <div class="card-header">
                    <span class="badge" style="background:{badge_color}22; color:{badge_color}; border:1px solid {badge_color}44;">{esc_cat}</span>
                    {student_badge}
                    <span class="status">{esc_status}</span>
                </div>
                <h3>{esc_name}</h3>
                <div class="meta">
                    <div>📅 {esc_dates}</div>
                    <div>📍 {flag}{esc_loc}</div>
                    <div>🎓 Eligibility: {esc_elig}</div>
                    <div>🏢 {esc_org}</div>
                </div>
                <p class="desc">{esc_desc}</p>
                <div class="card-footer">
                    {cfp_html}
                    {fee_html}
                    <a href="{esc_url}" target="_blank" rel="noopener noreferrer" class="btn">View Official Website &rarr;</a>
                </div>
            </div>
            """)
        cards_html = "".join(cards_parts)

        html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Upcoming Philippines IT & Tech Conferences</title>
    <style>
        :root {{
            --bg: #0f172a;
            --surface: #1e293b;
            --border: #334155;
            --text: #f8fafc;
            --text-muted: #94a3b8;
            --accent: #38bdf8;
        }}
        body {{
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
            background: var(--bg);
            color: var(--text);
            margin: 0;
            padding: 24px;
        }}
        .container {{
            max-width: 1200px;
            margin: 0 auto;
        }}
        header {{
            text-align: center;
            margin-bottom: 32px;
        }}
        h1 {{
            color: var(--accent);
            margin-bottom: 8px;
        }}
        .search-bar {{
            display: flex;
            gap: 12px;
            margin-bottom: 24px;
        }}
        input[type="text"] {{
            flex: 1;
            padding: 12px 16px;
            border-radius: 8px;
            border: 1px solid var(--border);
            background: var(--surface);
            color: var(--text);
            font-size: 16px;
        }}
        .grid {{
            display: grid;
            grid-template-columns: repeat(auto-fill, minmax(350px, 1fr));
            gap: 20px;
        }}
        .card {{
            background: var(--surface);
            border: 1px solid var(--border);
            border-radius: 12px;
            padding: 20px;
            display: flex;
            flex-direction: column;
            justify-content: space-between;
        }}
        .card-header {{
            display: flex;
            justify-content: space-between;
            align-items: center;
            margin-bottom: 12px;
        }}
        .badge {{
            font-size: 12px;
            font-weight: 600;
            padding: 4px 10px;
            border-radius: 9999px;
        }}
        .status {{
            font-size: 12px;
            font-weight: 600;
            color: #10b981;
        }}
        h3 {{
            margin: 0 0 12px 0;
            font-size: 18px;
        }}
        .meta {{
            color: var(--text-muted);
            font-size: 14px;
            display: flex;
            flex-direction: column;
            gap: 6px;
            margin-bottom: 12px;
        }}
        .desc {{
            font-size: 13px;
            color: var(--text-muted);
            line-height: 1.5;
            margin-bottom: 16px;
            flex-grow: 1;
        }}
        .card-footer {{
            display: flex;
            justify-content: space-between;
            align-items: center;
            border-top: 1px solid var(--border);
            padding-top: 12px;
        }}
        .btn {{
            background: var(--accent);
            color: #0f172a;
            padding: 8px 16px;
            border-radius: 6px;
            text-decoration: none;
            font-weight: 600;
            font-size: 13px;
        }}
        .cfp {{
            font-size: 12px;
            color: #f59e0b;
        }}
        .fee {{
            font-size: 12px;
            color: var(--text-muted);
        }}
    </style>
</head>
<body>
    <div class="container">
        <header>
            <div style="display:flex; justify-content:center; align-items:center; gap:12px; margin-bottom:8px;">
                <img src="static/logo.jpg" alt="Logo" style="width:48px; height:48px; border-radius:12px; border:2px solid var(--accent); object-fit:cover;">
                <h1 style="margin:0;">🇵🇭 Upcoming Philippines IT, Computer Science & Tech Conferences</h1>
            </div>
            <p style="color:var(--text-muted);">Philippines-only discovery &bull; Last updated {now_str}</p>
        </header>
        <div style="background:rgba(16,185,129,0.12); border:1px solid rgba(16,185,129,0.3); border-radius:12px; padding:14px 20px; margin-bottom:24px; display:flex; align-items:center; gap:14px;">
            <span style="font-size:26px;">🎓</span>
            <div>
                <strong style="color:#10b981; font-size:15px;">Student &amp; Learner Info:</strong>
                <span style="color:#cbd5e1; font-size:14px;"> Many Philippine tech conferences offer student discount passes, academic tracks, and volunteer perks &mdash; check each event&apos;s official website for eligibility.</span>
            </div>
        </div>
        <div class="search-bar">
            <input type="text" id="searchInput" placeholder="Search Philippine conferences, topics, or cities..." onkeyup="filterCards()">
        </div>
        <div class="grid" id="cardGrid">
            {cards_html}
        </div>
    </div>
    <script>
        function filterCards() {{
            const query = document.getElementById('searchInput').value.toLowerCase();
            const cards = document.querySelectorAll('.card');
            cards.forEach(card => {{
                const text = card.innerText.toLowerCase();
                card.style.display = text.includes(query) ? 'flex' : 'none';
            }});
        }}
    </script>
</body>
</html>
        """
        html_path = Path(self.output_html)
        html_path.parent.mkdir(parents=True, exist_ok=True)
        with open(html_path, "w", encoding="utf-8") as f:
            f.write(html_doc)
