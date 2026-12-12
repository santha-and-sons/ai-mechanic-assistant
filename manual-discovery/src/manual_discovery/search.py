"""Bounded Serper Google Search requests, separate from the agent's policy."""

import httpx

from .models import SearchOptions


class SerperSearch:
    def __init__(self, api_key: str, options: SearchOptions | None = None):
        self._key = api_key
        self.options = options or SearchOptions()

    def request_parameters(self, query: str, page: int = 1) -> dict:
        """Return the exact non-secret request body, validating before network I/O."""
        if not isinstance(query, str) or not query.strip() or len(query) > 500:
            raise ValueError("Search query must contain 1 to 500 characters")
        if type(page) is not int or not 1 <= page <= self.options.max_result_pages:
            raise ValueError(
                f"Search result page must be between 1 and {self.options.max_result_pages}"
            )
        parameters = {
            "q": query.strip(),
            "num": self.options.results_per_search,
            "page": page,
        }
        if self.options.country:
            parameters["gl"] = self.options.country
        if self.options.language:
            parameters["hl"] = self.options.language
        return parameters

    def search(self, query: str, page: int = 1) -> list[dict]:
        parameters = self.request_parameters(query, page)
        # A fixed endpoint and disabled redirects keep the key away from web leads.
        with httpx.Client(timeout=20, trust_env=False, follow_redirects=False) as client:
            response = client.post(
                "https://google.serper.dev/search",
                headers={"X-API-KEY": self._key},
                json=parameters,
            )
            response.raise_for_status()
            payload = response.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("organic", []), list):
            raise ValueError("Search provider returned an invalid results object")
        return [
            {
                "url": item["link"],
                "title": item.get("title", ""),
                "snippet": item.get("snippet", ""),
            }
            for item in payload.get("organic", [])
            if isinstance(item, dict) and isinstance(item.get("link"), str)
        ][: self.options.results_per_search]
