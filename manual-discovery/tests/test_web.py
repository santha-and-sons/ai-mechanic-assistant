import unittest
from unittest.mock import patch

from manual_discovery.web import PageReader, UnsafeURL, _pinned_transport, normalize_url


class FakeResponse:
    def __init__(self, body=b"", *, status=200, headers=None):
        self.body = body
        self.status = status
        self.headers = {"Content-Type": "text/html; charset=utf-8"} if headers is None else headers
        self.reads = 0
        self.closed = False

    def read(self, size):
        self.reads += 1
        chunk, self.body = self.body[:size], self.body[size:]
        return chunk

    def close(self):
        self.closed = True


class FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, ip, timeout):
        self.calls.append((url, ip, timeout))
        return self.responses.pop(0)


def reader_for(*responses, **kwargs):
    transport = FakeTransport(responses)
    return PageReader(
        resolver=lambda host, port: ["93.184.215.14"], transport=transport, **kwargs
    ), transport


class NormalizeURLTests(unittest.TestCase):
    def test_relative_idna_and_fragment(self):
        self.assertEqual(
            normalize_url("../manual file.pdf#page=3", "https://EXAMPLE.com/forum/thread"),
            "https://example.com/manual%20file.pdf",
        )
        self.assertEqual(
            normalize_url("https://bücher.de/車"), "https://xn--bcher-kva.de/%E8%BB%8A"
        )

    def test_rejects_unsafe_urls(self):
        for url in [
            "file:///etc/passwd",
            "javascript:alert(1)",
            "https://u:p@example.com/",
            "http://localhost/",
            "http://x.local/",
            "http://127.0.0.1/",
            "http://10.1.2.3/",
            "http://169.254.169.254/",
            "http://[::1]/",
            "http://[fc00::1]/",
            "http://[::ffff:127.0.0.1]/",
            "http://224.0.0.1/",
            "http://239.255.255.250/",
            "http://[ff02::1]/",
            "https://example.com:8080/",
            "https://example.com:0/",
            "https://exam\nple.com/",
        ]:
            with self.subTest(url=url), self.assertRaises(UnsafeURL):
                normalize_url(url)


class PageReaderTests(unittest.TestCase):
    def test_http_access_blocks_offer_public_alternatives_without_reading_or_retrying(self):
        for status, reason in (
            (401, "authentication_required"),
            (403, "access_denied"),
            (429, "rate_limited"),
        ):
            with self.subTest(status=status):
                response = FakeResponse(b"private challenge body", status=status)
                reader, transport = reader_for(response)
                result = reader.read("https://example.com/thread")
                self.assertEqual(result["status"], "blocked")
                self.assertEqual(result["block_reason"], reason)
                self.assertIn("independent public sources", result["guidance"])
                self.assertIn("Do not retry", result["guidance"])
                self.assertEqual(response.reads, 0)
                self.assertEqual(reader.read("https://example.com/thread"), result)
                self.assertEqual(len(transport.calls), 1)
                self.assertTrue(response.closed)

    def test_http_200_challenge_shell_is_not_successful_content(self):
        response = FakeResponse(
            b"<html><head><title>Just a moment...</title></head>"
            b"<body><h1>Verify you are human</h1>"
            b"<p>Enable JavaScript and cookies to continue</p>"
            b"<form><div class='cf-turnstile'></div></form>"
            b"<a href='/challenge'>Continue</a></body></html>"
        )
        reader, transport = reader_for(response)
        result = reader.read("https://example.com/thread")
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["block_reason"], "challenge")
        self.assertEqual(result["http_status"], 200)
        self.assertEqual(result["links"], [])
        self.assertIn("independent public sources", result["guidance"])
        self.assertEqual(len(transport.calls), 1)
        self.assertTrue(response.closed)

    def test_http_200_login_shell_is_not_successful_content(self):
        reader, _ = reader_for(
            FakeResponse(
                b"<title>Log in | Vehicle Forum</title><h1>Log in</h1>"
                b"<p>You must sign in to view this attachment.</p>"
                b"<form action='/session'><input type='password' name='password'>"
                b"<button>Log in</button></form><a href='/register'>Register</a>"
            )
        )
        result = reader.read("https://example.com/login")
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["block_reason"], "authentication_required")
        self.assertEqual(result["links"], [])
        self.assertIn("sign in", result["guidance"])

    def test_http_200_robots_denial_is_blocked_for_html_and_plain_text(self):
        for content_type, body in (
            ("text/plain", b"Blocked by robots.txt. This resource is not available to crawlers."),
            (
                "text/html",
                b"<title>Resource blocked</title><body><h1>Blocked by robots.txt</h1>"
                b"<p>This resource is not available to crawlers.</p></body>",
            ),
        ):
            with self.subTest(content_type=content_type):
                reader, _ = reader_for(FakeResponse(body, headers={"Content-Type": content_type}))
                result = reader.read("https://example.com/thread")
                self.assertEqual(result["status"], "blocked")
                self.assertEqual(result["block_reason"], "robots_restriction")
                self.assertEqual(result["links"], [])
                self.assertIn("independent public sources", result["guidance"])

    def test_http_200_access_denied_gate_is_blocked(self):
        reader, _ = reader_for(
            FakeResponse(
                b"<title>Access Denied</title><h1>Access denied</h1>"
                b"<p>You do not have permission to access this resource.</p>"
            )
        )
        result = reader.read("https://example.com/thread")
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["block_reason"], "access_denied")
        self.assertIn("not evidence that no manual exists", result["guidance"])

    def test_readable_forum_with_login_captcha_widget_and_block_discussion_is_not_blocked(self):
        reader, _ = reader_for(
            FakeResponse(
                b"<title>Workshop manual discussion</title>"
                b"<header><h1>Log in</h1><form><input type='password'>"
                b"<div class='g-recaptcha'>Verify you are human</div></form></header>"
                b"<main><h1>Workshop manual discussion</h1>"
                b"<article><p>The other site said 'Blocked by robots.txt' and 'Access denied'. "
                b"You do not have permission to view that private attachment, "
                b"but this independent public collection has the manual.</p>"
                b"<a href='/public/manual.pdf'>Service manual</a></article></main>"
            )
        )
        result = reader.read("https://example.com/forum/thread")
        self.assertEqual(result["status"], "ok")
        self.assertIn("independent public collection", result["text"])
        self.assertEqual(result["links"][0]["url"], "https://example.com/public/manual.pdf")
        self.assertNotIn("block_reason", result)

    def test_empty_extracted_page_is_unreadable_not_success(self):
        reader, _ = reader_for(
            FakeResponse(
                b"<html><head><title>Forum</title></head><body>"
                b"<script>renderClientSide()</script></body></html>"
            )
        )
        result = reader.read("https://example.com/thread")
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["title"], "Forum")
        self.assertIn("No readable content", result["error"])
        self.assertEqual(result["block_reason"], "javascript_or_access_required")
        self.assertIn("independent public sources", result["guidance"])
        self.assertIn("Do not retry", result["guidance"])

    def test_empty_plain_text_is_unreadable_not_success(self):
        reader, _ = reader_for(FakeResponse(b" \n\t", headers={"Content-Type": "text/plain"}))
        result = reader.read("https://example.com/thread")
        self.assertEqual(result["status"], "blocked")
        self.assertIn("No readable content", result["error"])

    def test_global_navigation_links_are_labelled_and_preserved(self):
        reader, _ = reader_for(
            FakeResponse(
                b"<header><a href='/'>Site home</a></header>"
                b"<nav><a href='/movies'>Movies</a></nav>"
                b"<div role='navigation'><a href='/audio'>Audio</a></div>"
                b"<main><a href='/forum/thread'>Service manual discussion</a></main>"
                b"<footer><a href='/privacy'>Privacy</a></footer>"
            )
        )
        result = reader.read("https://example.com/collection")
        links = {link["url"]: link for link in result["links"]}
        self.assertEqual(len(links), 5)
        for path in ("/", "/movies", "/audio", "/privacy"):
            self.assertEqual(links[f"https://example.com{path}"]["context"], "navigation")
        self.assertNotEqual(links["https://example.com/forum/thread"].get("context"), "navigation")

    def test_duplicate_links_inside_named_site_chrome_remain_navigation(self):
        reader, _ = reader_for(
            FakeResponse(
                b"<div class='topnav style-scope component-nav'>"
                b"<nav><a href='/texts'>Texts</a></nav>"
                b"<div><a href='/texts'>Texts</a></div></div>"
                b"<div id='site-footer'><a href='/privacy'>Privacy</a></div>"
                b"<main>Forum discussion</main>"
            )
        )
        result = reader.read("https://example.com/thread")
        self.assertEqual(len(result["links"]), 2)
        self.assertTrue(all(link.get("context") == "navigation" for link in result["links"]))

    def test_content_local_navigation_is_not_site_chrome(self):
        reader, _ = reader_for(
            FakeResponse(
                b"<main><nav><a href='/chapter'>Chapter one</a></nav></main>"
                b"<article><header><a href='/post/2'>Post permalink</a></header></article>"
                b"<div role='main'><footer><a href='/next'>More chapters</a></footer></div>"
            )
        )
        result = reader.read("https://example.com/thread")
        self.assertTrue(result["links"])
        self.assertTrue(all(link.get("context") != "navigation" for link in result["links"]))

    def test_document_and_download_links_stay_research_leads_even_in_site_navigation(self):
        reader, _ = reader_for(
            FakeResponse(
                b"<nav><a href='/book.PDF'>Read here</a>"
                b"<a href='/manuals/collection'>Collection</a>"
                b"<a href='/files'>Workshop information</a>"
                b"<a href='/bundle'>Download</a>"
                b"<a href='/fetch?id=3' download>Attachment</a></nav>"
            )
        )
        result = reader.read("https://example.com/thread")
        self.assertEqual(len(result["links"]), 5)
        self.assertTrue(all(link.get("context") != "navigation" for link in result["links"]))

    def test_pagination_links_stay_research_leads_even_in_site_navigation(self):
        reader, _ = reader_for(
            FakeResponse(
                b"<nav><a href='/thread?page=2'>2</a>"
                b"<a href='/following' rel='next'>More</a>"
                b"<a href='/earlier'>Previous page</a>"
                b"<a href='/thread?page=4'>Continue discussion</a></nav>"
            )
        )
        result = reader.read("https://example.com/thread")
        self.assertEqual(len(result["links"]), 4)
        self.assertTrue(all(link.get("context") != "navigation" for link in result["links"]))

    def test_link_repeated_in_content_is_not_dismissed_as_navigation(self):
        reader, _ = reader_for(
            FakeResponse(
                b"<nav><a href='/collection'>Library</a></nav>"
                b"<article>Useful link: <a href='/collection'>See this</a></article>"
            )
        )
        result = reader.read("https://example.com/thread")
        self.assertEqual(len(result["links"]), 1)
        self.assertNotEqual(result["links"][0].get("context"), "navigation")

    def test_content_links_appear_before_navigation_without_losing_later_links(self):
        reader, _ = reader_for(
            FakeResponse(
                b"<nav><a href='/'>Home</a><a href='/movies'>Movies</a>"
                b"<a href='/audio'>Audio</a></nav>"
                b"<main><a href='/chapter-one'>Chapter one</a>"
                b"<a href='/chapter-two'>Chapter two</a></main>"
            ),
            links_per_page=2,
        )
        first = reader.read("https://example.com/thread")
        second = reader.read("https://example.com/thread", first["next_page"])
        third = reader.read("https://example.com/thread", second["next_page"])
        self.assertEqual(
            [link["url"] for link in first["links"]],
            ["https://example.com/chapter-one", "https://example.com/chapter-two"],
        )
        self.assertEqual(
            [link["url"] for link in second["links"] + third["links"]],
            ["https://example.com/", "https://example.com/movies", "https://example.com/audio"],
        )
        self.assertIsNone(third["next_page"])

    def test_multicast_dns_never_connects(self):
        transport = FakeTransport([])
        reader = PageReader(resolver=lambda host, port: ["224.0.0.1"], transport=transport)
        self.assertEqual(reader.read("https://example.com/")["status"], "blocked")
        self.assertEqual(transport.calls, [])

    def test_mislabelled_pdf_stops_after_small_prefix(self):
        response = FakeResponse(b"%PDF-1.7\n" + b"x" * 100_000)
        reader, _ = reader_for(response)
        self.assertEqual(reader.read("https://example.com/download")["status"], "blocked")
        self.assertEqual(response.reads, 1)
        self.assertGreater(len(response.body), 99_000)
        self.assertTrue(response.closed)

    def test_html_relative_links_utf8_and_removed_content(self):
        response = FakeResponse(
            """<html><head><title>Forum ✓</title></head><body>
        <script>evil()</script><style>bad</style><form>secret<a href='/private'>private</a></form>
        Repair café <a href='../manual.pdf#page=10'>Manual</a>
        <a href='javascript:evil()'>bad link</a><a href='http://127.0.0.1/x'>local</a>
        </body></html>""".encode()
        )
        reader, transport = reader_for(response)
        result = reader.read("https://example.com/forum/post")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["title"], "Forum ✓")
        self.assertIn("café", result["text"])
        self.assertNotIn("evil()", result["text"])
        self.assertNotIn("secret", result["text"])
        self.assertEqual(
            result["links"], [{"url": "https://example.com/manual.pdf", "text": "Manual"}]
        )
        self.assertEqual(transport.calls[0][1], "93.184.215.14")
        self.assertTrue(response.closed)

    def test_long_text_and_late_links_paginate_independently(self):
        body = (
            "<p>" + "a" * 60 + "</p>" + "".join(f"<a href='/file{i}.pdf'>m</a>" for i in range(8))
        )
        reader, transport = reader_for(FakeResponse(body.encode()), page_size=50, links_per_page=3)
        first = reader.read("https://example.com/")
        second = reader.read("https://example.com/", 1)
        last = reader.read("https://example.com/", 2)
        self.assertEqual(first["next_page"], 1)
        self.assertEqual(second["next_page"], 2)
        self.assertIsNone(last["next_page"])
        self.assertEqual(last["links"][-1]["url"], "https://example.com/file7.pdf")
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(reader.read("https://example.com/", 3)["status"], "error")

    def test_long_text_still_paginates_without_links(self):
        reader, _ = reader_for(FakeResponse(b"<p>" + b"x" * 101 + b"</p>"), page_size=50)
        self.assertEqual(reader.read("https://example.com/", 1)["next_page"], 2)
        self.assertEqual(reader.read("https://example.com/", 2)["text"], "x")

    def test_html_base_preserves_actual_target(self):
        reader, _ = reader_for(
            FakeResponse(b"<head><base href='/files/'></head><a href='manual.pdf'>Manual</a>")
        )
        result = reader.read("https://example.com/forum/")
        self.assertEqual(result["links"][0]["url"], "https://example.com/files/manual.pdf")

    def test_known_binary_never_requested(self):
        reader, transport = reader_for()
        for url in ["https://example.com/manual.PDF", "https://example.com/files.zip?download=1"]:
            self.assertEqual(reader.read(url)["status"], "binary_link")
        self.assertEqual(transport.calls, [])

    def test_unknown_binary_mime_never_read(self):
        response = FakeResponse(b"unread binary", headers={"Content-Type": "application/pdf"})
        reader, _ = reader_for(response)
        result = reader.read("https://example.com/download?id=123")
        self.assertEqual(result["status"], "binary_link")
        self.assertEqual(result["content_type"], "application/pdf")
        self.assertEqual(response.reads, 0)
        self.assertTrue(response.closed)

    def test_redirects_rechecked_and_relative_location(self):
        redirect = FakeResponse(status=302, headers={"Location": "../manuals"})
        reader, transport = reader_for(redirect, FakeResponse(b"<h1>Manuals</h1>"))
        result = reader.read("https://example.com/forum/post")
        self.assertEqual(result["url"], "https://example.com/manuals")
        self.assertEqual(result["requested_url"], "https://example.com/forum/post")
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(redirect.reads, 0)

    def test_redirect_to_private_not_fetched(self):
        redirect = FakeResponse(status=302, headers={"Location": "http://169.254.169.254/latest/"})
        reader, transport = reader_for(redirect)
        self.assertEqual(reader.read("https://example.com/")["status"], "blocked")
        self.assertEqual(len(transport.calls), 1)
        self.assertTrue(redirect.closed)

    def test_dns_mixed_or_private_or_reserved_results_rejected(self):
        for addresses in [["10.0.0.1"], ["93.184.215.14", "127.0.0.1"], ["::1"], ["192.0.2.1"]]:
            transport = FakeTransport([])
            reader = PageReader(resolver=lambda *_, values=addresses: values, transport=transport)
            self.assertEqual(reader.read("https://example.com/")["status"], "blocked")
            self.assertEqual(transport.calls, [])

    def test_redirect_hostname_dns_rechecked(self):
        transport = FakeTransport(
            [FakeResponse(status=302, headers={"Location": "https://other.com/"})]
        )
        reader = PageReader(
            resolver=lambda host, port: ["93.184.215.14" if host == "example.com" else "10.0.0.1"],
            transport=transport,
        )
        self.assertEqual(reader.read("https://example.com/")["status"], "blocked")
        self.assertEqual(len(transport.calls), 1)

    def test_body_limits_and_missing_content_type(self):
        cases = [
            FakeResponse(b"x" * 11),
            FakeResponse(headers={"Content-Type": "text/html", "Content-Length": "11"}),
            FakeResponse(b"binary", headers={}),
            FakeResponse(
                b"binary", headers={"Content-Type": "text/html", "Content-Encoding": "gzip"}
            ),
        ]
        for response in cases:
            reader, _ = reader_for(response, max_bytes=10)
            self.assertEqual(reader.read("https://example.com/")["status"], "blocked")
        self.assertEqual(cases[1].reads, 0)
        self.assertEqual(cases[2].reads, 0)
        self.assertEqual(cases[3].reads, 0)

    def test_redirect_limit_and_loop(self):
        reader, _ = reader_for(
            FakeResponse(status=302, headers={"Location": "/next"}), max_redirects=0
        )
        self.assertEqual(reader.read("https://example.com/")["error"], "Redirect limit reached")
        reader, transport = reader_for(FakeResponse(status=302, headers={"Location": "/"}))
        self.assertEqual(reader.read("https://example.com/")["error"], "Redirect loop")
        self.assertEqual(len(transport.calls), 1)

    def test_invalid_page(self):
        reader, _ = reader_for()
        for page in [-1, True, "0"]:
            self.assertEqual(reader.read("https://example.com/", page)["status"], "error")

    def test_https_transport_pins_ip_but_verifies_original_hostname(self):
        with patch("manual_discovery.web.urllib3.HTTPSConnectionPool") as constructor:
            pool = constructor.return_value
            pool.request.return_value = FakeResponse()
            response = _pinned_transport("https://example.com/forum?q=manual", "93.184.215.14", 10)
            args, options = constructor.call_args
            self.assertEqual(args[0], "93.184.215.14")
            self.assertEqual(options["server_hostname"], "example.com")
            self.assertEqual(options["assert_hostname"], "example.com")
            request_args, request_options = pool.request.call_args
            self.assertEqual(request_args, ("GET", "/forum?q=manual"))
            self.assertEqual(request_options["headers"]["Host"], "example.com")
            self.assertFalse(request_options["redirect"])
            self.assertFalse(request_options["preload_content"])
            self.assertNotIn("Authorization", request_options["headers"])
            self.assertNotIn("Cookie", request_options["headers"])
            response.close()
            pool.close.assert_called_once()

    def test_read_error_closes_response(self):
        class BrokenResponse(FakeResponse):
            def read(self, size):
                raise TimeoutError("private token must not be echoed")

        response = BrokenResponse()
        reader, _ = reader_for(response)
        result = reader.read("https://example.com/")
        self.assertEqual(result["status"], "error")
        self.assertNotIn("private token", result["error"])
        self.assertTrue(response.closed)


if __name__ == "__main__":
    unittest.main()
