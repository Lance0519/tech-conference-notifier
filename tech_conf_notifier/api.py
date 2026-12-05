from __future__ import annotations

import logging
import re
import socket
import threading
import time
from datetime import datetime, date, timezone, timedelta
from pathlib import Path
from flask import Flask, jsonify, request, send_file, render_template, Response
from flask_cors import CORS
from typing import Dict, Any

from tech_conf_notifier.config import AppConfig
from tech_conf_notifier.database import Database, EventModel, BookmarkModel, NotificationHistoryModel
from tech_conf_notifier.engine import DiscoveryEngine
from tech_conf_notifier.models import Conference, MANDATORY_CATEGORIES, MANILA_TZ

logger = logging.getLogger("tech_conf_notifier.api")

BASE_DIR = Path(__file__).resolve().parent.parent
TEMPLATE_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"

app = Flask(
    __name__,
    template_folder=str(TEMPLATE_DIR),
    static_folder=str(STATIC_DIR),
    static_url_path="/static"
)
CORS(app, resources={r"/api/*": {"origins": ["http://localhost:*", "http://127.0.0.1:*"]}})

engine = DiscoveryEngine()
db = Database.get_instance()
_LAST_SYNC_TS = 0.0
_SYNC_MIN_INTERVAL_SECONDS = 15.0
_SYNC_LOCK = threading.Lock()


@app.after_request
def _add_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self'; object-src 'none'; base-uri 'self'",
    )
    return response


def _escape_ics_text(value: str) -> str:
    """Escape text for RFC 5545 iCalendar properties and strip raw CR/LF."""
    cleaned = (value or "").replace("\r\n", "\n").replace("\r", "\n")
    cleaned = cleaned.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    return cleaned.replace("\n", "\\n")


@app.route("/", methods=["GET"])
def index():
    """Serve the Mobile Web PWA index page."""
    return render_template("index.html")


@app.route("/manifest.json", methods=["GET"])
def manifest():
    """Serve the Web App Manifest."""
    return send_file(STATIC_DIR / "manifest.json", mimetype="application/manifest+json")


@app.route("/sw.js", methods=["GET"])
def service_worker():
    """Serve the root Service Worker script."""
    return send_file(STATIC_DIR / "sw.js", mimetype="application/javascript")


@app.route("/download/apk", methods=["GET"])
@app.route("/api/download/apk", methods=["GET"])
def download_apk():
    """Serve the compiled standalone Android APK directly to mobile downloaders."""
    apk_path = BASE_DIR / "TechConfNotifier.apk"
    if not apk_path.exists():
        apk_path = BASE_DIR / "android_app" / "app" / "build" / "outputs" / "apk" / "debug" / "app-debug.apk"

    if apk_path.exists():
        return send_file(
            str(apk_path),
            as_attachment=True,
            download_name="TechConfNotifier.apk",
            mimetype="application/vnd.android.package-archive"
        )
    return jsonify({"status": "error", "message": "APK file not found on server"}), 404


@app.route("/api/events", methods=["GET"])
def get_events():
    """Retrieve upcoming conferences matching mobile query filters."""
    category = request.args.get("category")
    format_filter = request.args.get("format")
    country = "Philippines" if engine._is_ph_only_mode() else (request.args.get("country") or "Philippines")
    search_query = request.args.get("search")
    student_friendly_param = request.args.get("student_friendly")
    raw_days = request.args.get("days", "180")
    try:
        days_lookahead = int(raw_days)
    except (TypeError, ValueError):
        return jsonify({"status": "error", "message": "Invalid 'days' query parameter"}), 400
    days_lookahead = max(1, min(days_lookahead, 3650))

    events = db.get_upcoming_events(
        days_lookahead=days_lookahead,
        category=category,
        format_filter=format_filter,
        country=country,
        search_query=search_query
    )

    if student_friendly_param and student_friendly_param.lower() in ("true", "1", "yes"):
        events = [e for e in events if e.is_student_friendly or "Students" in e.target_audiences]

    bookmarked_ids = set(db.get_bookmarked_event_ids())
    response_data = []
    for e in events:
        d = e.to_dict()
        d["is_bookmarked"] = e.id in bookmarked_ids
        response_data.append(d)

    return jsonify({
        "status": "success",
        "total": len(response_data),
        "events": response_data
    })


@app.route("/api/events/<event_id>", methods=["GET"])
def get_event_detail(event_id: str):
    """Retrieve detailed information for a single conference."""
    with db.session_scope() as session:
        r = session.query(EventModel).filter_by(id=event_id).first()
        if not r or r.verification_status == "dead_link":
            return jsonify({"status": "error", "message": "Event not found"}), 404
        if engine._is_ph_only_mode() and r.geographic_tier != "local_ph":
            return jsonify({"status": "error", "message": "Event not found"}), 404

        bookmarked = event_id in db.get_bookmarked_event_ids()
        data = r.to_conference().to_dict()
        data["is_bookmarked"] = bookmarked
        return jsonify({"status": "success", "event": data})


@app.route("/api/categories", methods=["GET"])
def get_categories():
    """Retrieve the 16 mandatory IT/CS categories with real-time event counts."""
    country = "Philippines" if engine._is_ph_only_mode() else None
    events = db.get_upcoming_events(days_lookahead=180, country=country)
    cat_counts = {cat: 0 for cat in MANDATORY_CATEGORIES}
    for e in events:
        if e.category in cat_counts:
            cat_counts[e.category] += 1

    items = [{"name": cat, "count": cat_counts[cat]} for cat in MANDATORY_CATEGORIES]
    return jsonify({
        "status": "success",
        "categories": items
    })


@app.route("/api/bookmarks", methods=["GET"])
def get_bookmarks():
    """Retrieve list of user's saved/bookmarked events."""
    bookmarked_ids = set(db.get_bookmarked_event_ids())
    country = "Philippines" if engine._is_ph_only_mode() else None
    events = db.get_upcoming_events(days_lookahead=365, country=country)
    saved = [e.to_dict() for e in events if e.id in bookmarked_ids]
    for s in saved:
        s["is_bookmarked"] = True

    return jsonify({
        "status": "success",
        "total": len(saved),
        "events": saved
    })


@app.route("/api/bookmarks/<event_id>", methods=["POST"])
def toggle_bookmark(event_id: str):
    """Toggle bookmark for an event."""
    with db.session_scope() as session:
        if not session.query(EventModel.id).filter_by(id=event_id).first():
            return jsonify({"status": "error", "message": "Event not found"}), 404
    is_saved = db.toggle_bookmark(event_id)
    return jsonify({
        "status": "success",
        "event_id": event_id,
        "is_bookmarked": is_saved
    })


@app.route("/api/sync", methods=["POST"])
def trigger_sync():
    """Trigger an immediate background discovery run."""
    global _LAST_SYNC_TS
    if not _SYNC_LOCK.acquire(blocking=False):
        return jsonify({"status": "error", "message": "A discovery sync is already in progress."}), 409
    try:
        now = time.monotonic()
        if not app.config.get("TESTING") and (now - _LAST_SYNC_TS) < _SYNC_MIN_INTERVAL_SECONDS:
            return jsonify({"status": "error", "message": "Sync rate limit active; please wait a moment."}), 429
        _LAST_SYNC_TS = now
        result = engine.process_and_notify()
        return jsonify({
            "status": "success",
            "message": "Discovery run completed successfully",
            "result": result
        })
    except Exception as e:
        logger.error(f"Sync failed: {e}", exc_info=True)
        return jsonify({"status": "error", "message": "Discovery sync failed"}), 500
    finally:
        _SYNC_LOCK.release()


@app.route("/api/notifications", methods=["GET"])
def get_notifications():
    """Retrieve recent notifications sent."""
    with db.session_scope() as session:
        rows = session.query(NotificationHistoryModel).order_by(
            NotificationHistoryModel.sent_at.desc()
        ).limit(30).all()

        results = []
        for r in rows:
            results.append({
                "id": r.id,
                "event_id": r.event_id,
                "trigger_type": r.trigger_type,
                "channel": r.channel,
                "sent_at": r.sent_at.isoformat() if r.sent_at else None,
                "status": r.status
            })
        return jsonify({"status": "success", "notifications": results})


@app.route("/api/calendar/<event_id>.ics", methods=["GET"])
def get_calendar_ics(event_id: str):
    """Generate standard iCalendar file for mobile calendar apps."""
    with db.session_scope() as session:
        r = session.query(EventModel).filter_by(id=event_id).first()
        if not r or r.verification_status == "dead_link":
            return "Event not found", 404
        if engine._is_ph_only_mode() and r.geographic_tier != "local_ph":
            return "Event not found", 404

        s_str = r.start_date.strftime("%Y%m%d")
        e_date = r.end_date or r.start_date
        # RFC 5545 DTEND;VALUE=DATE is exclusive
        e_str = (e_date + timedelta(days=1)).strftime("%Y%m%d")

        safe_summary = _escape_ics_text(r.name)
        safe_desc = _escape_ics_text(f"{r.description}\n\nLink: {r.url}")
        safe_loc = _escape_ics_text(f"{r.location}, {r.city}, {r.country}")
        safe_url = _escape_ics_text(r.url)
        safe_filename = re.sub(r"[^A-Za-z0-9_-]", "", r.id) or "event"

        ics_content = f"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Tech Conference Notifier//EN
BEGIN:VEVENT
UID:{safe_filename}@techconfnotifier.org
DTSTAMP:{datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")}
DTSTART;VALUE=DATE:{s_str}
DTEND;VALUE=DATE:{e_str}
SUMMARY:{safe_summary}
DESCRIPTION:{safe_desc}
LOCATION:{safe_loc}
URL:{safe_url}
STATUS:CONFIRMED
END:VEVENT
END:VCALENDAR"""

        return Response(
            ics_content,
            mimetype="text/calendar",
            headers={"Content-Disposition": f'attachment; filename="{safe_filename}.ics"'}
        )


def get_local_ip() -> str:
    """Detect LAN IPv4 address for mobile access."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"


def start_server(host: str = "0.0.0.0", port: int = 5000, debug: bool = False):
    """Start the mobile backend server."""
    if debug and host not in ("127.0.0.1", "localhost", "::1"):
        logger.warning("Refusing debug=True on non-loopback host; disabling Flask debug mode.")
        debug = False
    local_ip = get_local_ip()
    print("=" * 68)
    print("  TECH CONFERENCES & CONVENTIONS NOTIFIER - MOBILE APP & REST API")
    print("=" * 68)
    print(f"  Local Access:      http://localhost:{port}")
    print(f"  Mobile LAN Access: http://{local_ip}:{port}")
    print("=" * 68)
    print("  Mobile Setup:")
    print(f"  1. Ensure your phone is connected to the same Wi-Fi network.")
    print(f"  2. Open http://{local_ip}:{port} on your mobile browser (Safari/Chrome).")
    print(f"  3. Tap 'Share' or '...' -> 'Add to Home Screen' to install PWA.")
    print("=" * 68 + "\n")
    logger.info(f"Starting Mobile API Backend on http://{host}:{port}")
    # Populate initial cache if empty for active country mode
    country_check = "Philippines" if engine._is_ph_only_mode() else None
    if len(db.get_upcoming_events(days_lookahead=365, country=country_check)) == 0:
        logger.info("Initializing conference catalog...")
        engine.run_discovery()
    app.run(host=host, port=port, debug=debug)


if __name__ == "__main__":
    start_server()
