"""Serper request controls are tested offline without credentials or live requests."""

import json

import httpx
import pytest

from manual_discovery.models import SearchOptions
from manual_discovery.search import SerperSearch


@pytest.fixture
def capture_requests(monkeypatch):
    requests = []
    client_options = []
    replies = []
    original_client = httpx.Client

    def handle(request):
        requests.append(request)
        if replies:
            return replies.pop(0)
        return httpx.Response(200, json={"organic": []})

    def client(**kwargs):
        client_options.append(kwargs.copy())
        return original_client(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr("manual_discovery.search.httpx.Client", client)
    return requests, client_options, replies


def test_default_search_body_endpoint_and_server_side_key(capture_requests):
    requests, client_options, _ = capture_requests
    search = SerperSearch("fixture-secret-not-real")

    assert search.search("  Toyota RAV4 workshop manual  ") == []

    assert len(requests) == 1
    request = requests[0]
    assert request.method == "POST"
    assert str(request.url) == "https://google.serper.dev/search"
    assert request.headers["X-API-KEY"] == "fixture-secret-not-real"
    assert json.loads(request.content) == {
        "q": "Toyota RAV4 workshop manual",
        "num": 10,
        "page": 1,
    }
    assert b"fixture-secret-not-real" not in request.content
    assert client_options == [{"timeout": 20, "trust_env": False, "follow_redirects": False}]


def test_parameters_support_locale_and_later_pages(capture_requests):
    requests, _, _ = capture_requests
    search = SerperSearch(
        "fixture-key",
        SearchOptions(results_per_search=7, max_result_pages=4, country="au", language="en"),
    )

    expected = {"q": "RAV4 forum manual", "num": 7, "page": 4, "gl": "au", "hl": "en"}
    assert search.request_parameters("RAV4 forum manual", 4) == expected
    assert requests == []
    search.search("RAV4 forum manual", page=4)
    assert json.loads(requests[0].content) == expected


@pytest.mark.parametrize("page", [0, -1, 4, True, 1.5, "2"])
def test_invalid_page_is_rejected_without_constructing_client(page, capture_requests):
    requests, client_options, _ = capture_requests

    with pytest.raises(ValueError, match="page must be between"):
        SerperSearch("fixture-key").search("RAV4 manual", page=page)

    assert requests == []
    assert client_options == []


@pytest.mark.parametrize("query", ["", " \n\t ", "x" * 501, None, 123])
def test_invalid_query_is_rejected_without_network(query, capture_requests):
    requests, client_options, _ = capture_requests

    with pytest.raises(ValueError, match="1 to 500"):
        SerperSearch("fixture-key").search(query)

    assert requests == []
    assert client_options == []


def test_each_call_is_one_separate_search(capture_requests):
    requests, _, _ = capture_requests
    search = SerperSearch("fixture-key")

    search.search("RAV4 service manual")
    search.search("RAV4 workshop manual")
    search.search("RAV4 service manual", page=2)

    assert [json.loads(request.content) for request in requests] == [
        {"q": "RAV4 service manual", "num": 10, "page": 1},
        {"q": "RAV4 workshop manual", "num": 10, "page": 1},
        {"q": "RAV4 service manual", "num": 10, "page": 2},
    ]


def test_result_count_is_bounded_and_bad_entries_ignored(capture_requests):
    _, _, replies = capture_requests
    replies.append(
        httpx.Response(
            200,
            json={
                "organic": [
                    None,
                    "bad entry",
                    {"title": "No link"},
                    {"link": 123},
                    {"link": "https://example.org/first", "title": "First", "snippet": "A"},
                    {"link": "https://example.org/second", "unused": "ignored"},
                    {"link": "https://example.org/third"},
                ],
                "relatedSearches": [{"query": "not an organic result"}],
            },
        )
    )

    result = SerperSearch("fixture-key", SearchOptions(results_per_search=2)).search("manual")

    assert result == [
        {"url": "https://example.org/first", "title": "First", "snippet": "A"},
        {"url": "https://example.org/second", "title": "", "snippet": ""},
    ]


def test_missing_organic_results_is_valid_empty_response(capture_requests):
    _, _, replies = capture_requests
    replies.append(httpx.Response(200, json={"searchParameters": {"q": "manual"}}))

    assert SerperSearch("fixture-key").search("manual") == []


@pytest.mark.parametrize("payload", [[], {"organic": None}, {"organic": "bad"}])
def test_invalid_response_shape_raises_clear_error(payload, capture_requests):
    _, _, replies = capture_requests
    replies.append(httpx.Response(200, json=payload))

    with pytest.raises(ValueError, match="invalid results object"):
        SerperSearch("fixture-key").search("manual")


def test_redirect_not_followed_and_http_error_propagates(capture_requests):
    requests, _, replies = capture_requests
    replies.append(httpx.Response(302, headers={"Location": "https://other.example/search"}))

    with pytest.raises(httpx.HTTPStatusError):
        SerperSearch("fixture-key").search("manual")

    assert len(requests) == 1
    assert requests[0].url.host == "google.serper.dev"
