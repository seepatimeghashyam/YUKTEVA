"""Web retrieval: Bing parsing, result formatting, and automatic search."""

import base64
import time

import pytest


def _wrap(url):
    raw = base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")
    return f"https://www.bing.com/ck/a?!&&p=abc&u=a1{raw}"

BING_PAGE = f"""
<ol id="b_results">
<li class="b_algo" data-id iid=SERP.1><h2><a href="{_wrap('https://www.python.org/downloads/')}">
Python <strong>Downloads</strong></a></h2>
<div class="b_caption"><p class="b_lineclamp4">Download the latest Python release for Windows.</p></div></li>
<li class="b_algo"><h2><a href="https://docs.python.org/3/whatsnew/">What's New</a></h2>
<p>Release notes and changes.</p></li>
</ol>
"""


def test_bing_redirect_is_unwrapped():
    import PARTH as P

    assert P._bing_url(_wrap("https://www.python.org/downloads/")) == "https://www.python.org/downloads/"
    assert P._bing_url("https://example.com/x") == "https://example.com/x"


def test_parse_bing_returns_titles_urls_and_snippets():
    import PARTH as P

    items = P._parse_bing(BING_PAGE)

    assert len(items) == 2
    assert items[0]["title"] == "Python Downloads"
    assert items[0]["url"] == "https://www.python.org/downloads/"
    assert "latest Python release" in items[0]["snippet"]
    assert items[1]["url"] == "https://docs.python.org/3/whatsnew/"


def test_format_results_dedupes_domains_and_limits():
    import PARTH as P

    items = [
        {"title": "a", "url": "https://one.example/a", "snippet": "s"},
        {"title": "b", "url": "https://one.example/b", "snippet": "s"},
        {"title": "c", "url": "https://one.example/c", "snippet": "s"},
        {"title": "d", "url": "https://two.example/d", "date": "2 days ago"},
        {"title": "bad", "url": "javascript:void(0)"},
    ]

    out = P._format_results(items, limit=3)

    assert out.count("one.example") == 2
    assert "two.example" in out and "2 days ago" in out
    assert "javascript" not in out


@pytest.mark.parametrize("text,expected", [
    ("what is the latest Python release", True),
    ("RTX 5090 price", True),
    ("who won the match yesterday", True),
    ("search the web for a good monitor", True),
    ("what's the weather like", True),
    ("is Python 3.14 out yet", True),
    ("who is the CEO of OpenAI", True),
    ("current prime minister of India", True),
    ("how much is a PS5 Pro", True),
    ("add retry to fetch()", False),
    ("how do I center a div", False),
    ("update the config file", False),
    ("hello", False),
    ("", False),
])
def test_needs_web(text, expected):
    import PARTH as P

    assert P.needs_web(text) is expected


@pytest.mark.parametrize("text", [
    "explain the cost of a hash collision",
    "the cost of living in 2020",
    "what is a good score in bowling",
    "the score was 3 to 2",
    "summarize the news article I pasted",
    "read the news article I pasted",
    "list the years in this file",
    "what is 2 + 2",
    "how many countries are in the EU",
    "explain the difference between TCP and UDP",
    "nope you are wrong and still hallucinating i want you to find where ADLD notes are stored",
])
def test_needs_web_ignores_bare_cost_score_news_and_years(text):
    import PARTH as P

    assert P.needs_web(text) is False


@pytest.mark.parametrize("text", [
    "how much does a PS5 Pro cost",
    "what's the score of the game",
    "any breaking news",
    "today's news headlines",
    "is Python 3.14 still supported",
    "what's the population of Tokyo",
    "what is the current version of Python",
    "what is the newest iPhone",
    "summarise https://example.com/article",
    "what does https://docs.python.org/3/library/sqlite3.html cover",
])
def test_needs_web_keeps_time_sensitive_phrasings(text):
    import PARTH as P

    assert P.needs_web(text) is True


@pytest.mark.parametrize("text", [
    "what is the current in this circuit",
    "what is the current through the 5 ohm resistor",
    "what is the current density of a wire carrying 2 A",
    "solve for the current when voltage is 12 V and resistance is 4 ohm",
    "how much is the kinetic energy of a 2 kg ball moving at 3 m/s",
    "how much work is done by a force of 10 N over 5 m",
    "how much is the potential energy of a 2 kg mass at 5 m",
    "explain how population size changes in exponential growth",
    "what is the population growth rate in this biology problem",
    "how has the sorting algorithm changed in this textbook question",
    "what changed in this function",
    "what is the newest sorting algorithm in the chapter",
    "what is the derivative of x^2",
])
def test_needs_web_does_not_search_textbook_and_study_questions(text):
    import PARTH as P

    assert P.needs_web(text) is False


def test_web_search_uses_yahoo_first(monkeypatch):
    import PARTH as P

    monkeypatch.setattr(P, "_search_yahoo", lambda q: [{"title": "Something specific", "url": "https://ok.example", "snippet": "specific"}])
    monkeypatch.setattr(P, "_search_bing", lambda q: (_ for _ in ()).throw(AssertionError("no fallback")))
    monkeypatch.setattr(P, "_search_ddg", lambda q: [])

    out = P.web_search("something specific")

    assert "https://ok.example" in out and "1. Something specific" in out


def test_web_search_falls_back_when_yahoo_is_empty(monkeypatch):
    import PARTH as P

    monkeypatch.setattr(P, "_search_yahoo", lambda q: [])
    monkeypatch.setattr(P, "_search_bing", lambda q: [])
    monkeypatch.setattr(P, "_search_ddg", lambda q: [{"title": "Something", "url": "https://ddg.example", "snippet": ""}])

    assert "https://ddg.example" in P.web_search("something")


def test_relevance_drops_a_news_homepage_for_a_gpu_query():
    import PARTH as P

    junk = [{"title": "Breaking News, Latest News and Videos | CNN", "url": "https://cnn.com/"},
            {"title": "Home | RTX Corporation", "url": "https://www.rtx.com/"}]
    good = [{"title": "RTX 5090 price: $7,000 new", "url": "https://videocardprices.com/rtx-5090/",
             "snippet": "RTX 5090 price checked in December."}]

    kept = P._relevant(junk + good, "RTX 5090 price")

    assert [r["url"] for r in kept] == ["https://videocardprices.com/rtx-5090/"]


def test_relevance_requires_all_model_numbers():
    import PARTH as P

    items = [{"title": "Python 3.14 release notes", "url": "https://python.org/3.14"},
             {"title": "Python downloads", "url": "https://python.org/downloads"}]

    kept = P._relevant(items, "Python 3.14 release date")

    assert kept == items[:1]


def test_strip_filler_makes_a_statement_query():
    import PARTH as P

    assert P._strip_filler("who is the CEO of OpenAI?") == "CEO OpenAI"
    assert P._strip_filler("current prime minister of India") == "prime minister India"


def test_core_query_keeps_the_model_number():
    import PARTH as P

    assert P._core_query("geforce RTX 5090 price") == "5090 price"
    assert P._core_query("who won the 2026 FIFA World Cup") == ""


def test_short_title_cuts_run_together_yahoo_titles():
    import PARTH as P

    assert P._short_title(
        "Narendra Modi - WikipediaPrime Minister of India - WikipediaList of Prime Ministers",
        "https://en.wikipedia.org/wiki/Narendra_Modi") == "Narendra Modi - Wikipedia"
    assert P._short_title(
        "Download Python | Python.orgStatus of Python versionsPython 3.15",
        "https://www.python.org/downloads/") == "Download Python"
    assert P._short_title("Short title", "https://example.com/x") == "Short title"


def test_short_title_truncates_a_long_unbranded_title():
    import PARTH as P

    out = P._short_title("word " * 40, "https://example.com/x")

    assert len(out) <= 111 and out.endswith("…")


def test_web_search_stops_when_its_time_budget_is_gone(monkeypatch):
    import PARTH as P

    calls = []
    monkeypatch.setattr(P, "_search_yahoo", lambda q: calls.append(q) or [])
    monkeypatch.setattr(P, "_search_bing", lambda q: calls.append(q) or [])
    monkeypatch.setattr(P, "_search_ddg", lambda q: calls.append(q) or [])
    monkeypatch.setattr(P.time, "time", lambda: 1000.0)
    monkeypatch.setattr(P, "WEB_BUDGET", -1)

    out = P.web_search("anything at all")

    assert "nothing relevant" in out
    assert calls == []


def test_empty_search_is_reported_as_a_failure_not_as_absence(monkeypatch):
    import PARTH as P

    monkeypatch.setattr(P, "_search_yahoo", lambda q: [])
    monkeypatch.setattr(P, "_search_bing", lambda q: [])
    monkeypatch.setattr(P, "_search_ddg", lambda q: [])

    out = P.web_search("did the ceremony happen")

    assert "nothing relevant" in out
    assert "not proof" in out and "failed search" in out


def test_web_search_retries_with_a_simpler_query(monkeypatch):
    import PARTH as P

    seen = []

    def fake_bing(q):
        seen.append(q)
        if q == "5090 price":
            return [{"title": "RTX 5090 price", "url": "https://shop.example/5090", "snippet": "price"}]
        return [{"title": "Home | RTX Corporation", "url": "https://www.rtx.com/"}]

    monkeypatch.setattr(P, "_search_yahoo", lambda q: [])
    monkeypatch.setattr(P, "_search_bing", fake_bing)
    monkeypatch.setattr(P, "_search_ddg", lambda q: [])

    out = P.web_search("geforce RTX 5090 price")

    assert "https://shop.example/5090" in out
    assert "5090 price" in seen
    assert "rtx.com" not in out


def test_web_query_drops_formatting_instructions():
    import PARTH as P

    q = ("What is the latest Python release and when did it come out? "
         "Two sentences max, cite the URL.")

    assert P._web_query(q) == "What is the latest Python release and when did it come out?"


def test_auto_web_searches_with_the_clean_question(parth, monkeypatch):
    calls = []

    def fake_search(query):
        calls.append(query)
        return "1. Result\nhttps://source.example"

    monkeypatch.setattr(parth, "AUTO_WEB", True)
    monkeypatch.setattr(parth, "web_search", fake_search)

    parth.auto_web_context("What is the latest Python release? Cite the URL.")

    assert calls == ["What is the latest Python release?"]


def test_auto_web_wraps_results_and_caches(parth, monkeypatch):
    calls = []

    def fake_search(query):
        calls.append(query)
        return "1. Result\nhttps://source.example"

    monkeypatch.setattr(parth, "AUTO_WEB", True)
    monkeypatch.setattr(parth, "web_search", fake_search)

    first = parth.auto_web_context("latest Python release")
    second = parth.auto_web_context("latest Python release")

    assert first == second
    assert first.startswith("[WEB NOW")
    assert "https://source.example" in first
    assert len(calls) == 1
    assert parth.state["tainted"] is True


def test_auto_web_cache_hit_taints_a_new_turn(parth, monkeypatch):
    calls = []

    def fake_search(query):
        calls.append(query)
        return "1. Result\nhttps://source.example"

    monkeypatch.setattr(parth, "AUTO_WEB", True)
    monkeypatch.setattr(parth, "web_search", fake_search)
    monkeypatch.setattr(parth, "_WEB_CACHE", {"key": None, "text": "", "at": 0.0})

    first = parth.auto_web_context("latest Python release")
    assert first.startswith("[WEB NOW")
    assert parth.state["tainted"] is True

    # A new turn resets taint before the cached context is injected again.
    parth.state["tainted"] = False
    second = parth.auto_web_context("latest Python release")

    assert second == first
    assert len(calls) == 1
    assert parth.state["tainted"] is True


def test_auto_web_is_off_on_request(parth, monkeypatch):
    monkeypatch.setattr(parth, "AUTO_WEB", False)
    monkeypatch.setattr(parth, "web_search", lambda q: (_ for _ in ()).throw(AssertionError("no search")))

    assert parth.auto_web_context("latest Python release") == ""


@pytest.mark.parametrize("text", [
    "i think you need to look into internet on this one",
    "man look for latest gta 6 and nvidia news",
    "any news about the RTX 5090",
    "check the news",
])
def test_needs_web_accepts_casual_lookup_requests(text):
    import PARTH as P

    assert P.needs_web(text) is True


@pytest.mark.parametrize("text", [
    "explain how the internet works",
    "write a web server in Python",
    "check the config file",
])
def test_needs_web_does_not_mistake_a_topic_for_a_lookup(text):
    import PARTH as P

    assert P.needs_web(text) is False


@pytest.mark.parametrize("text", [
    "what did we talk about yesterday",
    "what did you say earlier",
    "what is our chat about",
    "summarise the conversation we had last time",
])
def test_needs_web_does_not_search_for_a_chat_recall(text):
    import PARTH as P

    assert P.needs_web(text) is False


def test_web_query_drops_conversational_filler():
    import PARTH as P

    assert P._web_query("man look for latest gta 6 and nvidia news") == (
        "latest gta 6 and nvidia news")
    assert P._web_query("i think you need to look into internet on this one") == (
        "internet on this one")


def test_auto_web_searches_the_new_detail_of_a_follow_up(parth, monkeypatch):
    calls = []

    def fake_search(query):
        calls.append(query)
        return "1. Result\nhttps://source.example"

    monkeypatch.setattr(parth, "AUTO_WEB", True)
    monkeypatch.setattr(parth, "web_search", fake_search)
    monkeypatch.setattr(parth, "_WEB_CACHE", {"key": None, "text": "", "at": 0.0})
    monkeypatch.setattr(parth, "_LAST_WEB", {"query": "latest trending news",
                                              "at": time.time()})

    out = parth.auto_web_context("what about gta 6 and nvidia CEO")

    assert calls == ["gta 6 and nvidia CEO latest news"]
    assert out.startswith("[WEB NOW")


def test_auto_web_reuses_the_last_topic_when_the_follow_up_has_none(parth, monkeypatch):
    calls = []

    def fake_search(query):
        calls.append(query)
        return "1. Result\nhttps://source.example"

    monkeypatch.setattr(parth, "AUTO_WEB", True)
    monkeypatch.setattr(parth, "web_search", fake_search)
    monkeypatch.setattr(parth, "_WEB_CACHE", {"key": None, "text": "", "at": 0.0})
    monkeypatch.setattr(parth, "_LAST_WEB", {"query": "gta 6 and nvidia news",
                                              "at": time.time()})

    parth.auto_web_context("i think you need to look into internet on this one")

    assert calls == ["gta 6 and nvidia news"]


def test_auto_web_ignores_a_follow_up_without_a_recent_topic(parth, monkeypatch):
    monkeypatch.setattr(parth, "AUTO_WEB", True)
    monkeypatch.setattr(parth, "_LAST_WEB", {"query": "", "at": 0.0})
    monkeypatch.setattr(parth, "web_search",
                        lambda q: (_ for _ in ()).throw(AssertionError("no search")))

    assert parth.auto_web_context("what about gta 6") == ""


def test_auto_web_does_not_search_a_topic_that_merely_mentions_the_web(parth, monkeypatch):
    monkeypatch.setattr(parth, "AUTO_WEB", True)
    monkeypatch.setattr(parth, "_LAST_WEB", {"query": "gta 6", "at": time.time()})
    monkeypatch.setattr(parth, "web_search",
                        lambda q: (_ for _ in ()).throw(AssertionError("no search")))

    assert parth.auto_web_context("explain how the internet works") == ""


@pytest.mark.parametrize("url", [
    "http://localhost/",
    "http://localhost.localdomain/",
    "http://127.0.0.1/",
    "http://127.1.2.3/",
    "http://10.0.0.1/",
    "http://172.16.0.1/",
    "http://192.168.1.1/",
    "http://169.254.169.254/latest/meta-data",
    "http://0.0.0.0/",
    "http://[::1]/",
    "http://[::ffff:127.0.0.1]/",
    "http://224.0.0.1/",
    "http://100.64.0.1/",
    "http://198.18.0.1/",
    "http://[fc00::1]/",
    "http://[fe80::1]/",
    "http://192.0.2.1/",
    "http://[2001:db8::1]/",
])
def test_web_guard_blocks_non_public_addresses(url):
    import PARTH as P

    ok, _ = P._url_is_public(url)

    assert ok is False


@pytest.mark.parametrize("url", [
    "https://8.8.8.8/",
    "https://1.1.1.1/",
    "https://[2001:4860:4860::8888]/",
    "http://93.184.216.34/",
])
def test_web_guard_allows_public_addresses(url):
    import PARTH as P

    ok, _ = P._url_is_public(url)

    assert ok is True


def test_web_guard_allows_localhost_only_with_explicit_override(monkeypatch):
    import PARTH as P

    monkeypatch.setenv("PARTH_ALLOW_LOCAL_WEB", "1")

    ok, why = P._url_is_public("http://127.0.0.1:8765/")

    assert ok is True
    assert why == ""


def test_read_webpage_blocks_before_network(monkeypatch):
    import PARTH as P

    def explode(*_args, **_kwargs):
        raise AssertionError("blocked URL must not open a connection")

    monkeypatch.setattr(P, "_connect_to", explode)

    out = P.read_webpage("http://127.0.0.1:8765/")

    assert out.startswith("Blocked:")


def test_redirect_to_localhost_is_blocked(monkeypatch):
    import PARTH as P

    def resolve(url):
        if "127.0.0.1" in url:
            return False, "that address is not public", []
        return True, "", ["93.184.216.34"]

    monkeypatch.setattr(P, "_resolve_public", resolve)
    monkeypatch.setattr(P, "_connect_to", lambda *a: _FakeConn(
        302, {"Location": "http://127.0.0.1/admin"}))

    out = P.read_webpage("https://example.com/")

    assert out.startswith("Blocked:")
    assert "not public" in out


def test_context_message_injects_the_auto_search(parth, monkeypatch):
    monkeypatch.setattr(parth, "AUTO_WEB", True)
    monkeypatch.setattr(parth, "web_search", lambda q: "1. Result\nhttps://source.example")
    monkeypatch.setattr(parth, "memory_context", lambda q: "")
    monkeypatch.setattr(parth, "_ram_warning", lambda: "")
    monkeypatch.setattr(parth, "auto_file_context", lambda q, **k: "")
    monkeypatch.setattr(parth, "auto_chat_context", lambda q: "")

    text = parth.context_message([{"role": "user", "content": "latest Python release"}])["content"]

    assert "[WEB NOW" in text
    assert "https://source.example" in text
    assert "[BODY NOW]" not in text


class _Resp:
    headers = {"Content-Type": "text/html; charset=utf-8"}

    def __init__(self, body):
        self._body = body

    def read(self, _n=-1):
        return self._body

    def geturl(self):
        return "https://example.com/page"

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_read_webpage_prefers_main_and_skips_navigation(parth, monkeypatch):
    page = ("<html><body><nav>menu here</nav><main><h1>Title</h1>"
            "<p>Useful body text.</p></main><footer>footer junk</footer></body></html>")
    monkeypatch.setattr(parth, "_url_is_public", lambda url: (True, ""))
    monkeypatch.setattr(parth, "_open_url", lambda req, timeout=20: _Resp(page.encode()))

    out = parth.read_webpage("https://example.com/page")

    assert "Useful body text" in out
    assert "menu here" not in out and "footer junk" not in out


def test_decode_page_honours_meta_charset():
    import PARTH as P

    body = '<meta charset="cp1252"><p>café</p>'.encode("cp1252")

    assert "café" in P._decode_page(body)


class _FakeResp:
    def __init__(self, status=200, body=b"ok", headers=None):
        self.status = status
        self._body = body
        self._headers = dict(headers or {})

    def getheader(self, name, default=None):
        for key, value in self._headers.items():
            if key.lower() == str(name).lower():
                return value
        return default

    def getheaders(self):
        return list(self._headers.items())

    def read(self, n=-1):
        return self._body if n is None or n < 0 else self._body[:n]


class _FakeConn:
    def __init__(self, status=200, headers=None, body=b"ok"):
        self.status = status
        self.headers = dict(headers or {})
        self.body = body
        self.sent = None
        self.closed = False

    def request(self, method, target, headers=None):
        self.sent = {"method": method, "target": target, "headers": dict(headers or {})}

    def getresponse(self):
        return _FakeResp(self.status, self.body, self.headers)

    def close(self):
        self.closed = True


def _public_resolve(url):
    if "127.0.0.1" in url or "169.254" in url:
        return False, "that address is not public", []
    return True, "", ["93.184.216.34"]


def test_the_connection_uses_the_validated_address_not_a_second_lookup(monkeypatch):
    import socket

    import PARTH as P

    answers = [
        [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 80))],
        [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))],
    ]
    lookups = []

    def fake_getaddrinfo(host, port, **kwargs):
        lookups.append(host)
        return answers[min(len(lookups) - 1, 1)]

    monkeypatch.setattr(P.socket, "getaddrinfo", fake_getaddrinfo)
    pinned = []
    conn = _FakeConn()

    def fake_connect(parsed, ips, timeout):
        pinned.append(list(ips))
        return conn

    monkeypatch.setattr(P, "_connect_to", fake_connect)

    P._open_url(P.Request("http://rebind.example/"))

    assert lookups == ["rebind.example"]
    assert pinned == [["8.8.8.8"]]


def test_the_host_header_keeps_the_name_not_the_address(monkeypatch):
    import PARTH as P

    monkeypatch.setattr(P, "_resolve_public", _public_resolve)
    conn = _FakeConn()
    monkeypatch.setattr(P, "_connect_to", lambda *a: conn)

    P._open_url(P.Request("https://example.com/a?b=1"))

    assert conn.sent["headers"]["Host"] == "example.com"
    assert conn.sent["target"] == "/a?b=1"


def test_file_and_ftp_urls_are_blocked():
    import PARTH as P

    for url in ("file:///etc/passwd", "ftp://example.com/x"):
        ok, why, ips = P._resolve_public(url)
        assert ok is False
        assert "http/https" in why
        assert ips == []


def test_an_oversized_page_is_refused_before_download(monkeypatch):
    import PARTH as P

    monkeypatch.setattr(P, "_resolve_public", _public_resolve)
    monkeypatch.setattr(P, "_connect_to", lambda *a: _FakeConn(
        headers={"Content-Length": "5000000"}))

    out = P.read_webpage("https://example.com/big")

    assert out.startswith("Blocked:")
    assert "900 KB" in out


def test_a_dead_connection_reports_plainly(monkeypatch):
    import PARTH as P

    monkeypatch.setattr(P, "_resolve_public", _public_resolve)

    def explode(*_a):
        raise TimeoutError("timed out")

    monkeypatch.setattr(P, "_connect_to", explode)

    out = P.read_webpage("https://example.com/")

    assert out == "Could not read webpage: the connection failed or timed out."


def test_a_redirect_loop_stops(monkeypatch):
    import PARTH as P

    monkeypatch.setattr(P, "_resolve_public", _public_resolve)
    monkeypatch.setattr(P, "_connect_to", lambda *a: _FakeConn(
        302, {"Location": "https://example.com/again"}))

    out = P.read_webpage("https://example.com/")

    assert out.startswith("Blocked:")
    assert "too many redirects" in out
