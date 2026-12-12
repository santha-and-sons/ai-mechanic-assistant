"""Synthetic, network-free discovery fixtures; these are not real manual findings."""

from copy import deepcopy
from typing import Any

from smolagents.models import (
    ChatMessage,
    ChatMessageToolCall,
    ChatMessageToolCallFunction,
    MessageRole,
    Model,
)

from manual_discovery.models import DiscoveryRequest

FORUM_URL = "https://example.org/forum/workshop-manual"
COLLECTION_URL = "https://example.org/collections/2012-example-car"
MANUAL_URL = "https://example.org/manuals/2012-example-car-workshop.pdf"
OWNER_URL = "https://example.org/manuals/2012-example-car-owners.pdf"


def demo_request() -> DiscoveryRequest:
    return DiscoveryRequest(
        make="Example",
        model="Car",
        year=2012,
        market="Australia",
        notes="Synthetic offline fixture only. Find workshop or service manuals, not owner guides.",
    )


class FixtureSearch:
    """Replace only the external search service; never performs HTTP requests."""

    def __init__(self) -> None:
        self.queries: list[str] = []

    def search(self, query: str, page: int = 1) -> list[dict[str, str]]:
        self.queries.append(query)
        return [
            {
                "url": OWNER_URL,
                "title": "2012 Example Car owner's handbook",
                "snippet": "Operating instructions and dashboard controls; not a workshop manual.",
            },
            {
                "url": FORUM_URL,
                "title": "Forum: looking for a 2012 Example Car workshop manual",
                "snippet": "Members discuss a collection containing a service-manual download.",
            },
        ]


class FixtureReader:
    """Small link graph with a plausible forum-to-collection discovery path."""

    def __init__(self) -> None:
        self.reads: list[tuple[str, int]] = []
        self.pages: dict[str, dict[str, Any]] = {
            FORUM_URL: {
                "title": "Forum: looking for a 2012 Example Car workshop manual",
                "text": (
                    "I found the workshop documents in this collection. "
                    "The owner's handbook is not the repair manual. Follow the collection link."
                ),
                "links": [{"url": COLLECTION_URL, "text": "Workshop document collection"}],
            },
            COLLECTION_URL: {
                "title": "2012 Example Car workshop document collection",
                "text": (
                    "Synthetic catalogue listing: 2012 Example Car workshop/service manual. "
                    "The PDF download is linked below. Contents have not been validated."
                ),
                "links": [
                    {"url": MANUAL_URL, "text": "Download 2012 workshop/service manual (PDF)"},
                    {"url": OWNER_URL, "text": "Owner's handbook (not a workshop manual)"},
                ],
            },
        }

    def read(self, url: str, page: int = 0) -> dict[str, Any]:
        self.reads.append((url, page))
        if url not in self.pages:
            raise ValueError("This offline fixture has no readable page at that URL")
        return {
            "url": url,
            "requested_url": url,
            "status": "ok",
            "page": page,
            "next_page": None,
            **deepcopy(self.pages[url]),
        }


class ScriptedModel(Model):
    """Deterministic model adapter exercising the real agent's JSON tool-call loop.

    This proves wiring and provenance guards, not model research quality. Passing
    different actions also permits negative tests at the model's external boundary.
    """

    def __init__(self, actions: list[tuple[str, dict[str, Any]]]) -> None:
        super().__init__(model_id="offline-fixture-scripted-model")
        self.actions = deepcopy(actions)
        self.calls = 0

    def generate(self, messages, **kwargs) -> ChatMessage:
        index = self.calls
        self.calls += 1
        if index < len(self.actions):
            name, arguments = self.actions[index]
        else:
            name, arguments = "final_answer", {"answer": "Offline fixture script finished."}
        return ChatMessage(
            role=MessageRole.ASSISTANT,
            content="Synthetic fixture action; no live model call.",
            tool_calls=[
                ChatMessageToolCall(
                    id=f"fixture-call-{index + 1}",
                    type="function",
                    function=ChatMessageToolCallFunction(name=name, arguments=arguments),
                )
            ],
        )


def fixture_search() -> FixtureSearch:
    return FixtureSearch()


def fixture_reader() -> FixtureReader:
    return FixtureReader()


def fixture_model() -> ScriptedModel:
    return ScriptedModel(
        [
            ("search_web", {"query": "2012 Example Car workshop service manual"}),
            ("read_page", {"url": FORUM_URL, "page": 0}),
            ("read_page", {"url": COLLECTION_URL, "page": 0}),
            (
                "record_candidate",
                {
                    "url": MANUAL_URL,
                    "source_url": COLLECTION_URL,
                    "reason": "The collection labels this as the 2012 workshop/service manual.",
                },
            ),
            (
                "dismiss_leads",
                {"urls": [OWNER_URL], "reason": "Owner's handbook, not workshop instructions."},
            ),
            *[
                ("search_web", {"query": query})
                for query in (
                    "2012 Example Car factory repair manual pdf",
                    "Example Car 2012 workshop manual forum mirror",
                    "Example Car 2012 service manual site:archive.org",
                    "2012 Example Car repair procedures zip download",
                    "Example Car service literature generation engine manual",
                    "2012 Example Car workshop documents alternative host",
                    "Example Car factory service manual 2012 archive collection",
                )
            ],
            (
                "final_answer",
                {
                    "answer": (
                        "Offline fixture: found one linked workshop PDF "
                        "via a forum and collection. "
                        "No file was downloaded and its contents were not validated."
                    )
                },
            ),
        ]
    )
