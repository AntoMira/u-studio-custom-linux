import json
import logging
import os
import threading
import time
from typing import Dict, List, Optional

import requests

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

API_URL = "https://economia.awesomeapi.com.br/json/last/{pairs}"


class RatesService:
    """
    Currency / crypto quotes from the free AwesomeAPI (no key). Pairs look like "USD-BRL".
    The last successful quote is kept in memory and in a small JSON file so a restart still has data.
    """

    def __init__(self, pairs: List[str], state_file: str = ""):
        self.pairs = [p.strip().upper() for p in pairs if p and p.strip()]
        self.state_file = state_file
        self._lock = threading.Lock()
        self.quotes: Dict[str, dict] = {}
        self.fetched_at: float = 0.0   # time of the last successful fetch
        self._load()

    def _load(self):
        if not self.state_file or not os.path.exists(self.state_file):
            return
        try:
            with open(self.state_file, "r") as f:
                saved = json.load(f)
            self.quotes = saved.get("quotes", {})
            self.fetched_at = float(saved.get("fetched_at", 0))
        except Exception as e:
            logging.warning(f"RatesService: could not load stored quotes: {e}")

    def _save(self):
        if not self.state_file:
            return
        try:
            os.makedirs(os.path.dirname(self.state_file), exist_ok=True)
            tmp = self.state_file + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"quotes": self.quotes, "fetched_at": self.fetched_at}, f)
            os.replace(tmp, self.state_file)
        except Exception as e:
            logging.warning(f"RatesService: could not save quotes: {e}")

    def fetch(self) -> bool:
        """Queries the API. Returns True on success; on failure the stored quotes are kept untouched."""
        if not self.pairs:
            return False
        try:
            resp = requests.get(API_URL.format(pairs=",".join(self.pairs)), timeout=8)
            resp.raise_for_status()
            data = resp.json()
            quotes = {}
            for pair in self.pairs:
                item = data.get(pair.replace("-", ""))
                if not item:
                    continue
                quotes[pair] = {
                    "bid": float(item["bid"]),
                    "pct": float(item.get("pctChange") or 0),
                    "high": float(item["high"]) if item.get("high") else None,
                    "low": float(item["low"]) if item.get("low") else None,
                }
            if not quotes:
                return False
            with self._lock:
                self.quotes.update(quotes)
                self.fetched_at = time.time()
            self._save()
            return True
        except Exception as e:
            logging.warning(f"RatesService: fetch failed: {e}")
            return False

    def snapshot(self):
        with self._lock:
            return dict(self.quotes), self.fetched_at
