import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta, tzinfo
from typing import List, Optional

import icalendar
import recurring_ical_events
import requests

LOOKAHEAD_DAYS = 7


class CalendarService:
    """
    Upcoming events from one or more iCal feeds (Google Calendar "secret address in iCal format").
    The URLs work as passwords: they are never logged nor stored. The expanded events of the last
    successful fetch are kept in memory and in a small JSON file so a restart still has data.
    """

    def __init__(self, urls: List[str], timezone: Optional[tzinfo] = None, state_file: str = ""):
        self.urls = [u.strip() for u in urls if u and u.strip()]
        self.timezone = timezone
        self.state_file = state_file
        self._lock = threading.Lock()
        self.events: List[dict] = []
        self.fetched_at: float = 0.0   # time of the last successful fetch
        self.names: List[str] = [""] * len(self.urls)   # calendar names, as sent by the feeds
        self._load()

    def _load(self):
        if not self.state_file or not os.path.exists(self.state_file):
            return
        try:
            with open(self.state_file, "r") as f:
                saved = json.load(f)
            self.events = saved.get("events", [])
            names = saved.get("names", [])
            if len(names) == len(self.urls):
                self.names = names
            self.fetched_at = float(saved.get("fetched_at", 0))
        except Exception as e:
            logging.warning(f"CalendarService: could not load stored events: {e}")

    def _save(self):
        if not self.state_file:
            return
        try:
            os.makedirs(os.path.dirname(self.state_file), exist_ok=True)
            tmp = self.state_file + ".tmp"
            # Event titles are private: readable by the owner only
            with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
                json.dump({"events": self.events, "fetched_at": self.fetched_at, "names": self.names}, f)
            os.replace(tmp, self.state_file)
        except Exception as e:
            logging.warning(f"CalendarService: could not save events: {e}")

    def parse(self, ics: str, now: datetime, source: int = 0) -> List[dict]:
        """
        Expands one iCal feed (recurring events included) into timed events that overlap the next
        LOOKAHEAD_DAYS days. All-day and cancelled events are ignored.
        """
        calendar = icalendar.Calendar.from_ical(ics)
        if source < len(self.names):
            self.names[source] = str(calendar.get("X-WR-CALNAME", "")).strip()
        found = []
        for ev in recurring_ical_events.of(calendar).between(now, now + timedelta(days=LOOKAHEAD_DAYS)):
            start = ev["DTSTART"].dt
            if not isinstance(start, datetime) or str(ev.get("STATUS", "")).upper() == "CANCELLED":
                continue
            if "DTEND" in ev:
                end = ev["DTEND"].dt
            else:
                end = start + (ev["DURATION"].dt if "DURATION" in ev else timedelta(0))
            # Times without a zone are local; astimezone() on a naive value assumes the machine's zone
            if self.timezone is not None and start.tzinfo is None:
                start, end = start.replace(tzinfo=self.timezone), end.replace(tzinfo=self.timezone)
            found.append({
                "title": str(ev.get("SUMMARY", "")).strip() or "(sem título)",
                "start": start.timestamp(),
                "end": end.timestamp(),
                "source": source,   # position of the feed in the URL list
            })
        return found

    def fetch(self) -> bool:
        """Downloads every feed. Returns True on success; on any failure the stored events are kept."""
        if not self.urls:
            return False
        now = datetime.now(self.timezone).astimezone(self.timezone)
        events = []
        for number, url in enumerate(self.urls, 1):
            try:
                resp = requests.get(url, timeout=15)
                resp.raise_for_status()
                events += self.parse(resp.content.decode("utf-8"), now, number - 1)
            except Exception as e:
                # The exception text may carry the secret URL, so only its type and HTTP status are logged
                status = getattr(getattr(e, "response", None), "status_code", None)
                logging.warning(f"CalendarService: fetch of calendar {number} failed: "
                                f"{type(e).__name__}{f' (HTTP {status})' if status else ''}")
                return False
        with self._lock:
            self.events = sorted(events, key=lambda ev: (ev["start"], ev["end"]))
            self.fetched_at = time.time()
        self._save()
        return True

    def upcoming(self, now: Optional[float] = None, soon_seconds: float = 900,
                 window_seconds: float = 86400, limit: int = 3):
        """
        Returns (events, fetched_at): up to limit events in progress or starting within window_seconds,
        ordered as: about to start (within soon_seconds), in progress, later.
        """
        now = time.time() if now is None else now
        with self._lock:
            events, fetched_at = list(self.events), self.fetched_at
        future = [e for e in events if e["start"] > now]
        soon = [e for e in future if e["start"] - now <= soon_seconds]
        current = [e for e in events if e["start"] <= now < e["end"]][::-1]   # most recently started first
        later = [e for e in future if soon_seconds < e["start"] - now <= window_seconds]
        return (soon + current + later)[:max(1, limit)], fetched_at
