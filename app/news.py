from dataclasses import dataclass
from datetime import datetime, timezone
import re
import threading
import time

try:
    import feedparser
except ImportError:
    feedparser = None

@dataclass
class NewsItem:
    title: str
    url: str
    source: str
    published: str
    materiality: str
    sentiment: str
    symbols: tuple = ()
    event_type: str = "GENERAL"

class NewsProvider:
    """Free RSS news layer with conservative company-name/symbol matching and event classification."""
    FEEDS = {
        "Google News Finance":
        "https://news.google.com/rss/search?q=Indian%20stock%20market&hl=en-IN&gl=IN&ceid=IN:en",
        "Economic Times Markets":
        "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms",
        "Moneycontrol Top News":
        "https://www.moneycontrol.com/rss/MCtopnews.xml",
        "Livemint Markets":
        "https://www.livemint.com/rss/markets",
        "Global Markets Overview":
        "https://news.google.com/rss/search?q=global+markets+OR+wall+street+OR+asia+markets&hl=en-IN&gl=IN&ceid=IN:en",
    }

    POSITIVE = ("growth","profit","upgrade","approval","wins","surge","order win",
                "strong results","beats","expansion")
    NEGATIVE = ("loss","downgrade","fraud","ban","fall","crisis","probe",
                "weak results","misses","default")

    def __init__(
        self,
        archive=None,
        resolver=None,
        classifier=None,
        cache_ttl_seconds=300.0,
        blocking_default=True,
    ):
        self.archive = archive
        self.resolver = resolver
        self.classifier = classifier
        self._cache_ttl_seconds = max(10.0, float(cache_ttl_seconds))
        self._blocking_default = bool(blocking_default)
        self._cache_lock = threading.RLock()
        self._cached_items = []
        self._cache_updated_at = 0.0
        self._refresh_in_flight = False
        self._worker_stop = threading.Event()
        self._worker_thread = None

    def _is_cache_fresh(self):
        with self._cache_lock:
            return self._cache_updated_at > 0.0 and (time.time() - self._cache_updated_at) < self._cache_ttl_seconds

    def get_cached_items(self, limit=20):
        with self._cache_lock:
            return list(self._cached_items[:limit])

    def start_background_worker(self, interval_seconds=None, limit=50):
        """Run periodic non-blocking RSS updates in a daemon thread."""
        interval = max(30.0, float(interval_seconds or self._cache_ttl_seconds))
        if self._worker_thread is not None and self._worker_thread.is_alive():
            return
        self._worker_stop.clear()

        def _loop():
            while not self._worker_stop.is_set():
                try:
                    self.fetch_sync(limit=limit, universe={})
                except Exception:
                    pass
                self._worker_stop.wait(interval)

        self._worker_thread = threading.Thread(target=_loop, name="NewsRSSWorker", daemon=True)
        self._worker_thread.start()

    def stop_background_worker(self):
        self._worker_stop.set()
        if self._worker_thread and self._worker_thread.is_alive():
            self._worker_thread.join(timeout=2.0)

    def trigger_background_refresh(self, limit=50, universe=None):
        """Schedule a non-blocking RSS fetch if one is not already running."""
        with self._cache_lock:
            if self._refresh_in_flight:
                return False
            self._refresh_in_flight = True

        def _run():
            try:
                self.fetch_sync(limit=limit, universe=universe)
            finally:
                with self._cache_lock:
                    self._refresh_in_flight = False

        threading.Thread(target=_run, name="NewsRSSRefresh", daemon=True).start()
        return True

    def recent(self, limit=20, universe=None, blocking=None):
        """
        Return recent news items.
        When non-blocking (e.g., inside TradingEngine.cycle), immediately returns cached
        headlines and triggers a background refresh if TTL expired.
        """
        should_block = self._blocking_default if blocking is None else bool(blocking)
        if not should_block:
            if not self._is_cache_fresh():
                self.trigger_background_refresh(limit=max(limit, 50), universe=universe)
            return self.get_cached_items(limit=limit)

        if self._is_cache_fresh():
            return self.get_cached_items(limit=limit)
        return self.fetch_sync(limit=limit, universe=universe)

    def fetch_sync(self, limit=20, universe=None):
        if feedparser is None:
            return []
        import urllib.request
        universe = universe or {}
        items=[]
        for source,url in self.FEEDS.items():
            try:
                # Use curl UA for Cloudflare-protected RSS feeds like Moneycontrol to avoid 403 Forbidden
                ua = "curl/7.81.0" if "moneycontrol" in url.lower() else (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
                )
                req=urllib.request.Request(
                    url,
                    headers={
                        "User-Agent": ua,
                        "Accept": "*/*"
                    }
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    feed=feedparser.parse(resp.read())
                for e in feed.entries[:limit]:
                    title=e.get("title","").strip()
                    if not title:
                        continue
                    matches=self.match_symbols(title, universe)
                    ev_type = "GENERAL"
                    mat = self.materiality(title)
                    sent = self.sentiment(title)
                    if self.classifier:
                        clf = self.classifier.classify(title)
                        ev_type = clf["event_type"]
                        mat = clf["materiality"].lower()
                        sent = clf["sentiment"].lower()
                    # BUG-041: Normalize published timestamp
                    raw_pub = e.get("published", "")
                    norm_pub = raw_pub
                    if raw_pub:
                        try:
                            from email.utils import parsedate_to_datetime
                            norm_pub = parsedate_to_datetime(raw_pub).astimezone(timezone.utc).isoformat()
                        except Exception:
                            pass

                    item = NewsItem(
                        title=title, url=e.get("link",""), source=source,
                        published=norm_pub,
                        materiality=mat,
                        sentiment=sent,
                        symbols=tuple(matches),
                        event_type=ev_type
                    )
                    items.append(item)
                    if self.archive:
                        self.archive.archive_item(source, title, e.get("link",""), norm_pub, matches, ev_type, sent, mat)
            except Exception as feed_err:
                # BUG-029: Log failures cleanly without flooding logs every minute
                import logging
                logger = logging.getLogger("tradng_ai.news")
                if not hasattr(self, "_warned_feeds"):
                    self._warned_feeds = set()
                if source not in self._warned_feeds:
                    logger.warning(f"News feed fetch failed for {source} ({url}): {feed_err}")
                    self._warned_feeds.add(source)
                else:
                    logger.debug(f"News feed fetch failed for {source} ({url}): {feed_err}")
                continue
        with self._cache_lock:
            if items:
                self._cached_items = items
            elif not self._cached_items:
                self._cached_items = []
            self._cache_updated_at = time.time()
            return list(self._cached_items[:limit])

    def match_symbols(self, title, universe):
        """Only return matches when a symbol or company name is explicitly present."""
        if self.resolver:
            res = self.resolver.resolve(title)
            if res: return res
        t=title.lower()
        found=[]
        for symbol, meta in universe.items():
            names=[symbol.replace(".NS","").lower()]
            company=getattr(meta,"company","") if not isinstance(meta,dict) else meta.get("company","")
            if company:
                names.append(company.lower())
            if any(re.search(rf"\b{re.escape(n)}\b", t) for n in names if n):
                found.append(symbol)
        return found

    def materiality(self,title):
        t=title.lower()
        if any(re.search(rf"\b{re.escape(x)}\b", t) for x in (
            "results","earnings","rbi","sebi","merger","acquisition","order",
            "fraud","ban","approval","regulatory","guidance","rating","default"
        )):
            return "potentially_material"
        return "unknown"

    def sentiment(self,title):
        t=title.lower()
        pos=sum(bool(re.search(rf"\b{re.escape(x)}\b", t)) for x in self.POSITIVE)
        neg=sum(bool(re.search(rf"\b{re.escape(x)}\b", t)) for x in self.NEGATIVE)
        return "positive" if pos>neg else "negative" if neg>pos else "neutral"

    def score_for_symbol(self, symbol, items):
        relevant=[x for x in items if symbol in x.symbols]
        score=0
        material=0
        for x in relevant:
            weight=2 if x.materiality=="potentially_material" else 1
            score += weight if x.sentiment=="positive" else -weight if x.sentiment=="negative" else 0
            material += int(x.materiality=="potentially_material")
        return {"score":score,"items":len(relevant),"material_items":material}
