"""Observable search saturation, not a claim of complete coverage of the web."""


class SearchCoverage:
    """Track distinct successful searches and the unresolved observed-link frontier.

    Call ``observe`` for result URLs before ``search_succeeded``. A new URL,
    candidate, or provenance edge counts as progress. Conservatively, the next
    successful search consumes that progress without adding a dry search. Only
    the first successful search for a distinct normalized query can advance the
    dry streak; repeated requests and pagination cannot manufacture saturation.
    """

    def __init__(self, min_searches: int = 8, patience: int = 4):
        if min_searches < 1 or patience < 1:
            raise ValueError("Search coverage thresholds must be positive")
        self.min_searches = min_searches
        self.patience = patience
        self.pending: dict[str, int] = {}
        self._known: set[str] = set()
        self._queries: set[str] = set()
        self._resolved: set[str] = set()
        self._dry_searches = 0
        self._progress_since_search = False

    def observe(self, url: str) -> bool:
        """Queue a new observed URL; never reopen an already reviewed URL."""
        if url in self._known:
            return False
        self._known.add(url)
        self.pending[url] = 0
        self.progress()
        return True

    def progress(self) -> None:
        """Record a new URL, candidate, or distinct provenance edge."""
        self._dry_searches = 0
        self._progress_since_search = True

    def search_succeeded(self, query: str, page: int) -> None:
        """Account for a successful search after observing its result URLs.

        ``page`` is accepted to match the search adapter. All pages of one query
        intentionally share one identity; pagination is not independent evidence
        of saturation. Query operators and quoting are preserved.
        """
        normalized = " ".join(query.casefold().split())
        if not normalized:
            raise ValueError("A successful search must have a non-empty query")
        is_new_query = normalized not in self._queries
        self._queries.add(normalized)
        if self._progress_since_search:
            self._dry_searches = 0
        elif is_new_query:
            self._dry_searches += 1
        self._progress_since_search = False

    def search_failed(self) -> None:
        """A failed search is not evidence that no more sources exist."""
        self._dry_searches = 0

    def resolve(self, url: str, reason: str, next_page: int | None = None) -> bool:
        """Review/dismiss a known URL, or retain its next unread page as a lead.

        The caller logs ``reason`` alongside the observed operation; this tracker
        keeps only coverage state. Unknown URLs cannot create resolved evidence.
        """
        if url not in self._known:
            return False
        if next_page is not None:
            if next_page < 0:
                raise ValueError("Next page must be non-negative")
            self.pending[url] = next_page
            self._resolved.discard(url)
        else:
            self.pending.pop(url, None)
            self._resolved.add(url)
        return True

    @property
    def ready(self) -> bool:
        """Whether the configured observable saturation criteria are satisfied."""
        return (
            len(self._queries) >= self.min_searches
            and self._dry_searches >= self.patience
            and not self.pending
        )

    def snapshot(self) -> dict:
        """Return bounded, JSON-safe progress suitable for tools and trace logs."""
        return {
            "min_searches": self.min_searches,
            "patience": self.patience,
            "unique_searches": len(self._queries),
            "consecutive_dry_searches": self._dry_searches,
            "pending_count": len(self.pending),
            "pending_leads": [
                {"url": url, "page": page} for url, page in list(self.pending.items())[:20]
            ],
            "resolved_count": len(self._resolved),
            "ready_to_finish": self.ready,
        }
