#!/usr/bin/env python3
"""Unit, integration-contract, and UI-safety tests for library_shelf.py."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND_DIR))

import library_shelf as ls  # noqa: E402


class FakeResponse:
    def __init__(self, status_code: int = 200, json_data=None, text: str = "", headers=None, content: bytes | None = None):
        self.status_code = status_code
        self._json = json_data
        if content is not None:
            self._content = content
        elif json_data is not None:
            self._content = json.dumps(json_data).encode("utf-8")
        else:
            self._content = text.encode("utf-8")
        self.headers = headers or {}

    @property
    def content(self) -> bytes:
        return self._content

    @property
    def text(self) -> str:
        return self._content.decode("utf-8", "replace")

    def json(self):
        if self._json is not None:
            return self._json
        return json.loads(self.text)

    def iter_content(self, chunk_size: int = 16384):
        for i in range(0, len(self._content), chunk_size):
            yield self._content[i : i + chunk_size]

    def close(self):
        pass


class FakeSession:
    def __init__(self, handler):
        self.handler = handler
        self.headers = {}
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.handler(method, url, kwargs)


class MarkupAndUrlSafetyTests(unittest.TestCase):
    def test_neutralize_markup_strips_img_tracker_and_tags(self):
        raw = '<img src="https://example.invalid/tracker">Clean <b>Book</b> <a href="https://evil.invalid">Click</a>'
        cleaned = ls.neutralize_markup(raw)
        self.assertNotIn("<", cleaned)
        self.assertNotIn(">", cleaned)
        self.assertNotIn("example.invalid", cleaned)
        self.assertNotIn("evil.invalid", cleaned)
        self.assertEqual(cleaned, "Clean Book Click")

    def test_neutralize_markup_decodes_stacked_entities_before_stripping(self):
        raw = "&amp;lt;img src=&quot;https://example.invalid/t&quot;&amp;gt;Alert &lt;b&gt;Bold&lt;/b&gt;"
        cleaned = ls.neutralize_markup(raw)
        self.assertNotIn("<", cleaned)
        self.assertNotIn(">", cleaned)
        self.assertNotIn("example.invalid", cleaned)
        self.assertEqual(cleaned, "Alert Bold")

    def test_neutralize_markup_unclosed_angle_and_control_chars(self):
        raw = "Title\n\r\t<img src='https://example.invalid/x' " + ("A" * 500)
        cleaned = ls.neutralize_markup(raw, max_len=80)
        self.assertNotIn("<", cleaned)
        self.assertNotIn(">", cleaned)
        self.assertNotIn("\n", cleaned)
        self.assertLessEqual(len(cleaned), 80)

    def test_validate_https_url_allows_known_library_hosts_only(self):
        self.assertEqual(
            ls.validate_https_url("https://metro.bibliocommons.com/v2/record/S173C1"),
            "https://metro.bibliocommons.com/v2/record/S173C1",
        )
        self.assertEqual(
            ls.validate_https_url("https://libbyapp.com/shelf/loans"),
            "https://libbyapp.com/shelf/loans",
        )
        for bad in [
            "http://metro.bibliocommons.com/",
            "javascript:alert(1)",
            "file:///etc/passwd",
            "https://user:pass@metro.bibliocommons.com/",
            "https://metro.bibliocommons.com:8443/",
            "https://evil.invalid/steal",
            "https://127.0.0.1/admin",
        ]:
            with self.assertRaises(ValueError, msg=f"Should reject {bad}"):
                ls.validate_https_url(bad)

    def test_safe_request_rejects_oversized_response(self):
        big = b"x" * (ls.MAX_RESPONSE_BYTES + 1024)
        sess = FakeSession(lambda m, u, kw: FakeResponse(200, content=big))
        with self.assertRaises(ValueError):
            ls.safe_request(sess, "GET", "https://gateway.bibliocommons.com/v2/libraries/metro/bibs/search", retries=0)

    def test_safe_request_rejects_redirect_to_disallowed_host(self):
        sess = FakeSession(
            lambda m, u, kw: FakeResponse(302, headers={"Location": "https://evil.invalid/phish"})
        )
        with self.assertRaises(ValueError):
            ls.safe_request(sess, "GET", "https://gateway.bibliocommons.com/v2/libraries/metro/sessions/current", retries=0)


class BiblioCommonsClientTests(unittest.TestCase):
    def test_login_v2_then_checkouts_holds_renew_place_cancel(self):
        calls = []

        def handler(method, url, kwargs):
            calls.append((method, url, kwargs))
            if method == "POST" and url.endswith("/sessions"):
                return FakeResponse(200, {"ok": True})
            if method == "GET" and url.endswith("/sessions/current"):
                return FakeResponse(
                    200,
                    {"auth": {"currentUserId": "111222"}, "entities": {"accounts": {"998877": {"id": 998877}}}},
                )
            if method == "GET" and url.endswith("/checkouts"):
                return FakeResponse(
                    200,
                    {
                        "borrowing": {"checkouts": {"items": ["c1"]}},
                        "entities": {
                            "checkouts": {
                                "c1": {
                                    "checkoutId": "c1",
                                    "metadataId": "S173C100",
                                    "dueDate": "2026-12-01T23:59:59Z",
                                    "status": "CHECKED_OUT",
                                    "materialType": "PHYSICAL",
                                    "timesRenewed": 1,
                                    "actions": ["renew"],
                                }
                            },
                            "bibs": {
                                "S173C100": {
                                    "briefInfo": {
                                        "title": '<img src="https://example.invalid/x">Designing Data-Intensive Applications',
                                        "authors": ["Martin Kleppmann"],
                                        "format": "BK",
                                    }
                                }
                            },
                        },
                    },
                )
            if method == "GET" and url.endswith("/holds"):
                return FakeResponse(
                    200,
                    {
                        "borrowing": {"holds": {"items": ["h1", "h2"]}},
                        "entities": {
                            "holds": {
                                "h1": {
                                    "holdsId": "h1",
                                    "metadataId": "S173C200",
                                    "status": "READY_FOR_PICKUP",
                                    "pickupByDate": "2026-11-30",
                                    "expiryDate": "2027-11-11",
                                    "pickupLocation": {"code": "CEN", "name": "Metro <b>Branch</b>"},
                                    "materialType": "PHYSICAL",
                                    "actions": ["cancel"],
                                },
                                "h2": {
                                    "holdsId": "h2",
                                    "metadataId": "S173C300",
                                    "status": "NOT_YET_AVAILABLE",
                                    "expiryDate": "2027-11-03",
                                    "holdsPosition": 4,
                                    "holdPlacedDate": "2026-11-10",
                                    "pickupLocation": {"code": "CEN", "name": "Metro"},
                                    "materialType": "DIGITAL",
                                    "actions": ["cancel"],
                                },
                            },
                            "bibs": {
                                "S173C200": {"briefInfo": {"title": "Antifragile", "authors": ["Nassim Taleb"], "format": "BK"}},
                                "S173C300": {"briefInfo": {"title": "Rework", "authors": ["Jason Fried"], "format": "EBOOK"}},
                            },
                        },
                    },
                )
            if method == "PATCH" and url.endswith("/checkouts"):
                return FakeResponse(200, {"successCount": 1, "failures": []})
            if method == "POST" and url.endswith("/holds"):
                return FakeResponse(201, {"entities": {"holds": {"h9": {"holdsPosition": 2}}}})
            if method == "DELETE" and url.endswith("/holds"):
                return FakeResponse(200, {"failures": []})
            return FakeResponse(404, {"error": "unexpected"})

        client = BiblioCommonsWithFake(handler)
        sess, acc_id = client.login("metro", "211110000", "1234")
        self.assertEqual(acc_id, "998877")

        loans = client.fetch_checkouts(sess, "metro", "Metro", acc_id)
        self.assertEqual(len(loans), 1)
        self.assertEqual(loans[0]["title"], "Designing Data-Intensive Applications")
        self.assertNotIn("<", loans[0]["title"])
        self.assertEqual(loans[0]["dueDate"], "2026-12-01")
        self.assertTrue(loans[0]["canRenew"])

        holds = client.fetch_holds(sess, "metro", "Metro", acc_id)
        self.assertEqual(len(holds), 2)
        self.assertEqual(holds[0]["status"], "READY_FOR_PICKUP")
        self.assertEqual(holds[0]["expiryDate"], "2026-11-30")
        self.assertEqual(holds[0]["pickupBranch"], "Metro Branch")
        self.assertEqual(holds[1]["holdsPosition"], 4)
        self.assertEqual(holds[1]["expiryDate"], "")

        renew = client.renew_checkouts(sess, "metro", acc_id, ["c1"])
        self.assertEqual(renew["renewed"], 1)

        placed = client.place_hold(sess, "metro", acc_id, "S173C999", "PHYSICAL", "CEN")
        self.assertEqual(placed["position"], 2)

        cancelled = client.cancel_hold(sess, "metro", acc_id, "h2", "S173C300")
        self.assertTrue(cancelled["ok"])

    def test_captcha_page_aborts_login_without_bypass(self):
        def handler(method, url, kwargs):
            if url.endswith("/sessions"):
                return FakeResponse(403, text="blocked")
            if url.endswith("/sessions/current"):
                return FakeResponse(200, {"auth": {}, "entities": {"accounts": {}}})
            if url.endswith("/user/login"):
                return FakeResponse(200, text='<form><div class="g-recaptcha"></div></form>')
            return FakeResponse(404)

        client = BiblioCommonsWithFake(handler)
        with self.assertRaises(PermissionError) as ctx:
            client.login("riverdale", "123", "456")
        self.assertEqual(str(ctx.exception), "captcha_required")

    def test_locations_falls_back_on_http_500(self):
        client = BiblioCommonsWithFake(lambda m, u, kw: FakeResponse(500, text="Server Error"))
        fallback = [{"id": "C", "name": "Central Park Library"}]
        locs = client.fetch_locations("oakridge", fallback)
        self.assertEqual(locs, fallback)

    def test_fetch_checkouts_retries_and_raises_on_gateway_failures(self):
        attempts = {"count": 0}

        def transient_handler(method, url, kwargs):
            attempts["count"] += 1
            if attempts["count"] == 1:
                return FakeResponse(
                    200,
                    {"failures": [{"message": "ILS timeout"}], "borrowing": {"checkouts": {"items": []}}, "entities": {"checkouts": {}}},
                )
            return FakeResponse(
                200,
                {
                    "borrowing": {"checkouts": {"items": ["c1"], "pagination": {"pages": 1}}},
                    "entities": {"checkouts": {"c1": {"checkoutId": "c1", "bibTitle": "Recovered Book", "dueDate": "2026-12-05", "actions": ["renew"]}}},
                },
            )

        with patch("time.sleep"):
            client = BiblioCommonsWithFake(transient_handler)
            loans = client.fetch_checkouts(FakeSession(transient_handler), "metro", "Metro", "998877")
        self.assertEqual(attempts["count"], 2)
        self.assertEqual(len(loans), 1)
        self.assertEqual(loans[0]["title"], "Recovered Book")

        def persistent_fail(method, url, kwargs):
            return FakeResponse(
                200,
                {"failures": [{"message": "ILS unavailable"}], "borrowing": {"checkouts": {"items": []}}, "entities": {"checkouts": {}}},
            )

        with patch("time.sleep"):
            fail_client = BiblioCommonsWithFake(persistent_fail)
            with self.assertRaises(ValueError) as ctx:
                fail_client.fetch_checkouts(FakeSession(persistent_fail), "metro", "Metro", "998877")
        self.assertIn("ILS unavailable", str(ctx.exception))


def BiblioCommonsWithFake(handler):
    return ls.BiblioCommonsClient(session_factory=lambda: FakeSession(handler))


class GoodreadsAndOverDriveTests(unittest.TestCase):
    def test_goodreads_profile_parser_handles_unicode_and_skips_loading(self):
        html_doc = """
        <div id="featured_shelf" class="bigBox"><div class="imgGrid">
          <a href="/book/show/55103900"><img alt="孙子兵法 by 孙武" src="x.jpg" /></a>
          <a href="/book/show/53521551"><img alt="The Anatomy of the Swipe by Ahmed Siddiqui" /></a>
          <a href="/book/show/999"><img alt="Loading..." /></a>
        </div></div>
        <div id="currentlyReadingReviews">
          <div><a class="bookTitle" href="/book/show/6732019-rework">Rework &lt;b&gt;Edition&lt;/b&gt;</a></div>
          <div><a class="authorName" href="/author/show/1">Jason Fried</a></div>
          <div><a class="bookTitle" href="/book/show/52283963-the-mom-test">The Mom Test: How to talk to customers</a></div>
          <div><a class="authorName" href="/author/show/2">Rob Fitzpatrick</a></div>
        </div>
        """
        gr = ls.GoodreadsClient(session_factory=lambda: FakeSession(lambda m, u, kw: FakeResponse(200, text=html_doc)))
        books = gr.fetch_public_profile("123456-reader")
        titles = [b["title"] for b in books]
        self.assertIn("孙子兵法", titles)
        self.assertIn("The Anatomy of the Swipe", titles)
        self.assertIn("Rework Edition", titles)
        self.assertNotIn("Loading...", titles)
        rework = next(b for b in books if "Rework" in b["title"])
        self.assertEqual(rework["author"], "Jason Fried")
        self.assertEqual(rework["shelf"], "currently-reading")
        self.assertIn("Jason Fried", rework["searchQuery"])
        mom_test = next(b for b in books if "Mom Test" in b["title"])
        self.assertEqual(mom_test["author"], "Rob Fitzpatrick")
        self.assertIn("Rob Fitzpatrick", mom_test["searchQuery"])

    def test_goodreads_featured_shelf_detects_to_read_and_read(self):
        to_read_html = """
        <div id="featured_shelf" class="bigBox">
          <h2><a href="/review/list/999?shelf=to-read">reader's to-read shelf</a></h2>
          <div class="imgGrid">
            <a href="/book/show/100"><img alt="Irrational Exuberance [IRRATIONAL EXUBERANCE 2/E] by Robert J. Shiller" /></a>
          </div>
        </div>
        """
        gr = ls.GoodreadsClient(session_factory=lambda: FakeSession(lambda m, u, kw: FakeResponse(200, text=to_read_html)))
        books = gr.fetch_public_profile("999-reader")
        self.assertEqual(len(books), 1)
        self.assertEqual(books[0]["shelf"], "to-read")
        self.assertEqual(books[0]["rating"], 0)
        self.assertEqual(books[0]["searchQuery"], "Irrational Exuberance Robert J. Shiller")

        read_html = """
        <div id="featured_shelf" class="bigBox">
          <h2><a href="/review/list/999?shelf=read">reader's read shelf</a></h2>
          <div class="imgGrid">
            <a href="/book/show/101"><img alt="Finished Book by Some Author" /></a>
          </div>
        </div>
        """
        gr_read = ls.GoodreadsClient(session_factory=lambda: FakeSession(lambda m, u, kw: FakeResponse(200, text=read_html)))
        books_read = gr_read.fetch_public_profile("999-reader")
        self.assertEqual(books_read[0]["shelf"], "read")

    def test_cmd_search_filters_noise_and_ranks_matching_books_first(self):
        state = ls.default_state()
        state["libraries"] = [
            {
                "slug": "metro",
                "name": "Metro Public Library",
                "shortName": "Metro",
                "overdriveKey": "metro",
                "defaultBranch": "CEN",
                "branches": [{"id": "CEN", "name": "Metro Public Library"}],
                "enabled": True,
                "custom": True,
            }
        ]

        class MockBC:
            def search_catalog(self, lib, query, limit=3):
                return [
                    {
                        "source": "bibliocommons",
                        "library": "metro",
                        "libraryName": "Metro",
                        "metadataId": "1",
                        "title": "Paleo Lunch Box",
                        "author": "Someone Else",
                        "format": "EBOOK",
                        "materialType": "DIGITAL",
                        "available": True,
                        "availableCopies": 1,
                        "totalCopies": 1,
                        "heldCopies": 0,
                        "estimatedWaitDays": 0,
                        "callNumber": "",
                        "url": "https://metro.bibliocommons.com/v2/record/1",
                    },
                    {
                        "source": "bibliocommons",
                        "library": "metro",
                        "libraryName": "Metro",
                        "metadataId": "2",
                        "title": "The Mom Test",
                        "author": "Rob Fitzpatrick",
                        "format": "BK",
                        "materialType": "PHYSICAL",
                        "available": True,
                        "availableCopies": 1,
                        "totalCopies": 1,
                        "heldCopies": 0,
                        "estimatedWaitDays": 0,
                        "callNumber": "658.8 F",
                        "url": "https://metro.bibliocommons.com/v2/record/2",
                    },
                ]

        class MockOD:
            def search_media(self, lib, query, limit=2):
                return []

        res = ls.cmd_search(
            state,
            "The Mom Test Rob Fitzpatrick",
            include_libby=True,
            bc_client=MockBC(),
            od_client=MockOD(),
        )
        titles = [r["title"] for r in res["results"]]
        self.assertEqual(titles, ["The Mom Test"])
        self.assertNotIn("Paleo Lunch Box", titles)

    def test_goodreads_rss_and_csv_sanitize_markup(self):
        rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel>
          <item>
            <title><![CDATA[<img src="https://example.invalid/t">Designing Data-Intensive Applications]]></title>
            <author_name>Martin Kleppmann</author_name>
            <user_shelves>to-read, favorites</user_shelves>
            <link>https://www.goodreads.com/book/show/23463279</link>
            <user_rating>5</user_rating>
          </item>
        </channel></rss>"""
        gr = ls.GoodreadsClient(session_factory=lambda: FakeSession(lambda m, u, kw: FakeResponse(200, text=rss_xml)))
        rss_books = gr.fetch_rss("https://www.goodreads.com/review/list_rss/123456?shelf=to-read")
        self.assertEqual(len(rss_books), 1)
        self.assertEqual(rss_books[0]["title"], "Designing Data-Intensive Applications")
        self.assertEqual(rss_books[0]["shelf"], "to-read")
        self.assertNotIn("example.invalid", rss_books[0]["title"])

        with tempfile.TemporaryDirectory() as td:
            csv_file = Path(td) / "export.csv"
            csv_file.write_text(
                "Book Id,Title,Author,My Rating,Exclusive Shelf,Bookshelves\n"
                '1,"<b>Clean</b> Book",Jane Doe,5,read,favorites\n'
                "2,Ignored Read,Bob,3,read,\n"
                "3,Want To Read,Alice,0,to-read,to-read\n",
                encoding="utf-8",
            )
            csv_books = gr.import_csv(str(csv_file))
            self.assertEqual([b["title"] for b in csv_books], ["Want To Read", "Clean Book"])

            # Non-regular paths (directories / non-existent files) must be rejected cleanly
            with self.assertRaises(ValueError):
                gr.import_csv(str(td))


class NotificationAndSecretsTests(unittest.TestCase):
    def test_notification_dispatch_deduplicates_and_neutralizes_markup(self):
        ref = date(2026, 11, 29)
        state = ls.default_state()
        state["loans"] = [
            {
                "id": "metro:checkout:1",
                "title": '<img src="https://example.invalid/tracker">System Design',
                "library": "metro",
                "libraryName": "Metro",
                "dueDate": (ref + timedelta(days=1)).isoformat(),
            },
            {
                "id": "riverdale:checkout:2",
                "title": "Far Future Book",
                "library": "riverdale",
                "libraryName": "RPL",
                "dueDate": (ref + timedelta(days=10)).isoformat(),
            },
        ]
        state["holds"] = [
            {
                "id": "northside:hold:1",
                "title": '<a href="https://evil.invalid">Hold Ready</a>',
                "library": "northside",
                "libraryName": "NCL",
                "pickupBranch": "North Branch",
                "status": "READY_FOR_PICKUP",
                "expiryDate": (ref + timedelta(days=2)).isoformat(),
            }
        ]

        dispatched = []

        def fake_sender(summary, body, urgency):
            dispatched.append((summary, body, urgency))
            return True

        sent1 = ls.dispatch_notifications(state, ref_date=ref, sender=fake_sender)
        self.assertEqual(sent1, 1)
        self.assertIn("1 ready for pickup", dispatched[0][0])
        self.assertIn("1 due soon", dispatched[0][0])
        for s, b, _u in dispatched:
            self.assertNotIn("<", s + b)
            self.assertNotIn(">", s + b)
            self.assertNotIn("example.invalid", s + b)
            self.assertNotIn("evil.invalid", s + b)

        # Second call on the same day must deduplicate
        sent2 = ls.dispatch_notifications(state, ref_date=ref, sender=fake_sender)
        self.assertEqual(sent2, 0)
        self.assertEqual(len(dispatched), 1)

    def test_digest_notifications_group_upcoming_and_deduplicate(self):
        ref = date(2026, 11, 29)
        state = ls.default_state()
        state["loans"] = [
            {"id": "lib:c1", "title": "Due Today Book", "libraryName": "Lib", "dueDate": ref.isoformat()},
            {"id": "lib:c2", "title": "Due Soon One", "libraryName": "Lib", "dueDate": (ref + timedelta(days=2)).isoformat()},
            {"id": "lib:c3", "title": "Due Soon Two", "libraryName": "Lib", "dueDate": (ref + timedelta(days=3)).isoformat()},
        ]
        state["holds"] = [
            {"id": "lib:h1", "title": "Pickup Tomorrow", "libraryName": "Lib", "pickupBranch": "Main", "status": "READY_FOR_PICKUP", "expiryDate": (ref + timedelta(days=1)).isoformat()},
        ]
        sent_log = []
        n1 = ls.dispatch_notifications(state, ref_date=ref, sender=lambda s, b, u: sent_log.append((s, b, u)) or True)
        self.assertEqual(n1, 2)  # 1 critical (due today) + 1 digest (1 ready + 2 due soon)
        crit = [x for x in sent_log if x[2] == "critical"]
        norm = [x for x in sent_log if x[2] == "normal"]
        self.assertEqual(len(crit), 1)
        self.assertEqual(len(norm), 1)
        self.assertIn("1 ready for pickup", norm[0][0])
        self.assertIn("2 due soon", norm[0][0])
        self.assertEqual(ls.dispatch_notifications(state, ref_date=ref, sender=lambda s, b, u: sent_log.append((s, b, u)) or True), 0)

    def test_send_notification_places_headline_and_body_before_action(self):
        seen_calls = []

        def fake_run(cmd, **kwargs):
            seen_calls.append((cmd, kwargs))
            return type("Res", (), {"returncode": 0})()

        with patch("subprocess.run", side_effect=fake_run):
            ok = ls._send_notification("<b>1 due soon</b>", "Book A (Metro)", "critical")
        self.assertTrue(ok)
        self.assertEqual(len(seen_calls), 1)
        cmd, kwargs = seen_calls[0]
        self.assertFalse(kwargs.get("shell", True))
        self.assertEqual(cmd[0], "omarchy-notification-send")
        action_idx = cmd.index("--action")
        headline_idx = cmd.index("1 due soon")
        body_idx = cmd.index("Book A (Metro)")
        self.assertLess(headline_idx, body_idx)
        self.assertLess(body_idx, action_idx)
        self.assertEqual(cmd[action_idx:], ["--action", "Open Library", "omarchy-shell", "wwang.library-shelf", "open"])

    def test_keyring_store_uses_secret_tool_and_never_passes_secrets_in_argv(self):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append((cmd, kwargs))
            if "lookup" in cmd:
                return type("Res", (), {"returncode": 0, "stdout": json.dumps({"username": "CARD1", "pin": "PIN99"}) + "\n"})()
            return type("Res", (), {"returncode": 0, "stdout": ""})()

        with (
            patch("shutil.which", return_value="/usr/bin/secret-tool"),
            patch("subprocess.run", side_effect=fake_run),
        ):
            ls.KeyringStore.set_credentials("metro", "CARD1", "PIN99", provider="bibliocommons")
            creds = ls.KeyringStore.get_credentials("metro", provider="bibliocommons")
            ls.KeyringStore.delete_credentials("metro", provider="vega")

        self.assertEqual(len(calls), 3)
        store_cmd, store_kw = calls[0]
        self.assertEqual(store_cmd[:2], ["secret-tool", "store"])
        self.assertFalse(store_kw.get("shell", True))
        self.assertNotIn("PIN99", " ".join(store_cmd))
        self.assertNotIn("CARD1", " ".join(store_cmd))
        self.assertEqual(json.loads(store_kw["input"]), {"username": "CARD1", "pin": "PIN99"})
        self.assertEqual(creds, {"username": "CARD1", "pin": "PIN99"})
        self.assertEqual(calls[1][0], ["secret-tool", "lookup", "service", ls.KEYRING_SERVICE, "username", "bibliocommons:metro"])
        self.assertEqual(calls[2][0], ["secret-tool", "clear", "service", ls.KEYRING_SERVICE, "username", "vega:metro"])

    def test_save_account_reads_stdin_and_never_writes_secret_to_state_json(self):
        with tempfile.TemporaryDirectory() as td:
            old_xdg = os.environ.get("XDG_DATA_HOME")
            os.environ["XDG_DATA_HOME"] = td
            stored = {}

            def fake_set(svc, key, val):
                stored[(svc, key)] = val

            def fake_get(svc, key):
                return stored.get((svc, key))

            def handler(method, url, kwargs):
                if url.endswith("/sessions"):
                    return FakeResponse(200, {"ok": True})
                if url.endswith("/sessions/current"):
                    return FakeResponse(200, {"auth": {"currentAccountId": "ACC1"}})
                if url.endswith("/locations"):
                    return FakeResponse(200, {"entities": {"locations": {"CEN": {"id": "CEN", "name": "Metro"}}}})
                if url.endswith("/checkouts"):
                    return FakeResponse(200, {"borrowing": {"checkouts": {"items": []}}, "entities": {"checkouts": {}, "bibs": {}}})
                if url.endswith("/holds"):
                    return FakeResponse(200, {"borrowing": {"holds": {"items": []}}, "entities": {"holds": {}, "bibs": {}}})
                return FakeResponse(404)

            try:
                seed = ls.default_state()
                seed["libraries"] = [
                    {
                        "slug": "metro",
                        "name": "Metro Public Library",
                        "shortName": "Metro",
                        "overdriveKey": "metro",
                        "defaultBranch": "CEN",
                        "branches": [],
                        "enabled": True,
                        "custom": True,
                    }
                ]
                ls.save_state(seed)
                stdin_payload = json.dumps(
                    {
                        "library": "metro",
                        "username": "2111199998888",
                        "pin": "SUPERSECRET99",
                        "branch": "CEN",
                    }
                ) + "\n"
                with (
                    patch.object(ls.KeyringStore, "_backend_set", side_effect=fake_set),
                    patch.object(ls.KeyringStore, "_backend_get", side_effect=fake_get),
                    patch.object(ls, "BiblioCommonsClient", return_value=BiblioCommonsWithFake(handler)),
                    patch("sys.stdin", io.StringIO(stdin_payload)),
                    patch("sys.stdout", new_callable=io.StringIO) as out,
                ):
                    rc = ls.main(["save-account"])
                self.assertEqual(rc, 0)
                resp_text = out.getvalue()
                state_text = ls.state_file_path().read_text(encoding="utf-8")
                self.assertNotIn("SUPERSECRET99", resp_text)
                self.assertNotIn("2111199998888", resp_text)
                self.assertNotIn("SUPERSECRET99", state_text)
                self.assertNotIn("2111199998888", state_text)
                self.assertIn((ls.KEYRING_SERVICE, "bibliocommons:metro"), stored)
            finally:
                if old_xdg is None:
                    os.environ.pop("XDG_DATA_HOME", None)
                else:
                    os.environ["XDG_DATA_HOME"] = old_xdg


class MarketplaceAndDiscoveryTests(unittest.TestCase):
    def test_default_state_has_no_personal_or_regional_defaults(self):
        state = ls.default_state()
        self.assertEqual(state["libraries"], [])
        self.assertEqual(state["researchTopics"], [])
        self.assertEqual(state["prefs"]["goodreadsUser"], "")

    def test_parse_library_slug_accepts_urls_hosts_and_slugs(self):
        self.assertEqual(ls.parse_library_slug("https://northside.bibliocommons.com/v2/search"), "northside")
        self.assertEqual(ls.parse_library_slug("northside.bibliocommons.com"), "northside")
        self.assertEqual(ls.parse_library_slug("Seattle"), "seattle")
        with self.assertRaises(ValueError):
            ls.parse_library_slug("https://example.invalid/catalog")

    def test_discover_library_parses_branches_and_validates_overdrive(self):
        def handler_match(method, url, kwargs):
            if url == "https://gateway.bibliocommons.com/v2/libraries/northside":
                return FakeResponse(
                    200,
                    {
                        "entities": {
                            "libraries": {
                                "northside": {
                                    "longName": "Northside County Library",
                                    "shortName": "NCL",
                                    "branches": [
                                        {"code": "NOR", "name": "North Branch"},
                                        {"code": "EA", "name": "East Branch"},
                                    ],
                                    "trustedDomains": ["northside.overdrive.com"],
                                }
                            }
                        }
                    },
                )
            if url == "https://thunder.api.overdrive.com/v2/libraries/northside":
                return FakeResponse(200, {"name": "Northside County Library"})
            return FakeResponse(404)

        info = BiblioCommonsWithFake(handler_match).discover_library("northside")
        self.assertIsNotNone(info)
        self.assertEqual(info["name"], "Northside County Library")
        self.assertEqual(info["shortName"], "NCL")
        self.assertEqual(info["overdriveKey"], "northside")
        self.assertEqual(len(info["branches"]), 2)

        def handler_mismatch(method, url, kwargs):
            if url == "https://gateway.bibliocommons.com/v2/libraries/oakridge":
                return FakeResponse(
                    200,
                    {
                        "entities": {
                            "libraries": {
                                "oakridge": {
                                    "longName": "Oakridge City Library",
                                    "shortName": "Oakridge",
                                    "branches": [{"code": "C", "name": "Central Branch"}],
                                }
                            }
                        }
                    },
                )
            if url == "https://thunder.api.overdrive.com/v2/libraries/oakridge":
                return FakeResponse(200, {"name": "Strathcona County Library"})
            return FakeResponse(404)

        info2 = BiblioCommonsWithFake(handler_mismatch).discover_library("oakridge")
        self.assertIsNotNone(info2)
        self.assertEqual(info2["overdriveKey"], "")

    def test_save_account_does_not_persist_keyring_if_fetch_fails(self):
        with tempfile.TemporaryDirectory() as td:
            old_xdg = os.environ.get("XDG_DATA_HOME")
            os.environ["XDG_DATA_HOME"] = td
            stored = {}

            def fake_set(svc, key, val):
                stored[(svc, key)] = val

            def fake_get(svc, key):
                return stored.get((svc, key))

            def failing_handler(method, url, kwargs):
                if url.endswith("/sessions"):
                    return FakeResponse(200, {"ok": True})
                if url.endswith("/sessions/current"):
                    return FakeResponse(200, {"auth": {"currentAccountId": "ACC1"}})
                if url.endswith("/checkouts"):
                    return FakeResponse(500, {"error": {"message": "Internal Server Error"}})
                return FakeResponse(404)

            try:
                seed = ls.default_state()
                seed["libraries"] = [
                    {
                        "slug": "northside",
                        "name": "Northside County Library",
                        "shortName": "NCL",
                        "overdriveKey": "",
                        "defaultBranch": "NOR",
                        "branches": [],
                        "enabled": True,
                        "custom": True,
                    }
                ]
                ls.save_state(seed)
                stdin_payload = json.dumps({"library": "northside", "username": "123", "pin": "456", "branch": "NOR"}) + "\n"
                with (
                    patch.object(ls.KeyringStore, "_backend_set", side_effect=fake_set),
                    patch.object(ls.KeyringStore, "_backend_get", side_effect=fake_get),
                    patch.object(ls, "BiblioCommonsClient", return_value=BiblioCommonsWithFake(failing_handler)),
                    patch("sys.stdin", io.StringIO(stdin_payload)),
                    patch("sys.stdout", new_callable=io.StringIO) as out,
                ):
                    rc = ls.main(["save-account"])
                self.assertEqual(rc, 1)
                self.assertEqual(stored, {})
                self.assertIn('"ok": false', out.getvalue().lower())
            finally:
                if old_xdg is None:
                    os.environ.pop("XDG_DATA_HOME", None)
                else:
                    os.environ["XDG_DATA_HOME"] = old_xdg

    def test_remove_library_clears_credentials_library_and_items(self):
        with tempfile.TemporaryDirectory() as td:
            old_xdg = os.environ.get("XDG_DATA_HOME")
            os.environ["XDG_DATA_HOME"] = td
            deleted = []
            try:
                seed = ls.default_state()
                seed["libraries"] = [{"slug": "northside", "name": "NCL", "shortName": "NCL", "overdriveKey": "", "defaultBranch": "NOR", "branches": [], "enabled": True, "custom": True}]
                seed["loans"] = [{"id": "northside:c1", "library": "northside", "title": "Book", "dueDate": "2026-12-01"}]
                seed["holds"] = [{"id": "northside:h1", "library": "northside", "title": "Hold", "status": "NOT_YET_AVAILABLE"}]
                ls.save_state(seed)
                with (
                    patch.object(ls.KeyringStore, "_backend_delete", side_effect=lambda svc, key: deleted.append((svc, key))),
                    patch.object(ls.KeyringStore, "_backend_get", return_value=None),
                    patch("sys.stdout", new_callable=io.StringIO),
                ):
                    rc = ls.main(["remove-library", "--library=northside"])
                self.assertEqual(rc, 0)
                after = ls.load_state()
                self.assertEqual(after["libraries"], [])
                self.assertEqual(after["loans"], [])
                self.assertEqual(after["holds"], [])
                self.assertEqual(deleted, [(ls.KEYRING_SERVICE, "bibliocommons:northside")])
            finally:
                if old_xdg is None:
                    os.environ.pop("XDG_DATA_HOME", None)
                else:
                    os.environ["XDG_DATA_HOME"] = old_xdg


class ReaderFeaturesTests(unittest.TestCase):
    def test_marc_title_author_cleanup(self):
        t, a = ls._clean_catalog_title_author(
            "The payoff : why Wall Street always wins / Jeff Connaughton.", ""
        )
        self.assertEqual(t, "The payoff: why Wall Street always wins")
        self.assertEqual(a, "Jeff Connaughton")
        t2, a2 = ls._clean_catalog_title_author("A / B Book : Part 1", "Author Here")
        self.assertEqual(t2, "A / B Book: Part 1")
        self.assertEqual(a2, "Author Here")

    def test_suspend_and_resume_hold_patch_payload(self):
        seen_bodies = []

        def handler(method, url, kwargs):
            if method == "PATCH" and url.endswith("/holds"):
                seen_bodies.append(kwargs.get("json"))
                return FakeResponse(200, {"failures": []})
            return FakeResponse(404)

        client = BiblioCommonsWithFake(handler)
        sess = client._new_session("seattle")
        res1 = client.update_hold_suspension(sess, "seattle", "ACC1", "H9", True, "2026-12-20")
        self.assertTrue(res1["ok"])
        self.assertEqual(res1["endDate"], "2026-12-20")
        self.assertEqual(seen_bodies[0]["holdIds"], ["H9"])
        self.assertEqual(seen_bodies[0]["accountId"], "ACC1")
        self.assertEqual(seen_bodies[0]["suspended"], {"status": True, "endDate": "2026-12-20"})

        res2 = client.update_hold_suspension(sess, "seattle", "ACC1", "H9", False)
        self.assertTrue(res2["ok"])
        self.assertEqual(seen_bodies[1]["suspended"], {"status": False})

    def test_hold_queue_position_delta_preserved_across_sync(self):
        prev = [{"id": "seattle:hold:1", "status": "NOT_YET_AVAILABLE", "holdsPosition": 7, "previousPosition": 0}]
        new1 = [{"id": "seattle:hold:1", "status": "NOT_YET_AVAILABLE", "holdsPosition": 4}]
        ls._apply_hold_position_deltas(prev, new1)
        self.assertEqual(new1[0]["previousPosition"], 7)

        # Unchanged position retains previous delta
        new2 = [{"id": "seattle:hold:1", "status": "NOT_YET_AVAILABLE", "holdsPosition": 4}]
        ls._apply_hold_position_deltas(new1, new2)
        self.assertEqual(new2[0]["previousPosition"], 7)

        # Ready hold clears delta
        new3 = [{"id": "seattle:hold:1", "status": "READY_FOR_PICKUP", "holdsPosition": 0}]
        ls._apply_hold_position_deltas(new2, new3)
        self.assertEqual(new3[0]["previousPosition"], 0)

    def test_goodreads_merges_rss_and_public_profile_and_reads_toread_count(self):
        with tempfile.TemporaryDirectory() as td:
            old_xdg = os.environ.get("XDG_DATA_HOME")
            os.environ["XDG_DATA_HOME"] = td
            html_doc = """
            <div class="shelfContainer">
              <a href="/review/list/999?shelf=to-read">to-read&lrm; (260)</a>
            </div>
            <div id="featured_shelf"><a href="/book/show/11"><img alt="Fav Book by Fav Author" /></a></div>
            """
            rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
            <rss version="2.0"><channel><item>
              <title>TBR RSS Book</title>
              <author_name>Some Author</author_name>
              <user_shelves>to-read</user_shelves>
              <link>https://www.goodreads.com/book/show/22</link>
              <user_rating>0</user_rating>
            </item></channel></rss>"""
            seen_urls = []

            def handler(method, url, kwargs):
                seen_urls.append(url)
                if "/review/list_rss/" in url:
                    return FakeResponse(200, text=rss_xml)
                return FakeResponse(200, text=html_doc)

            try:
                state = ls.default_state()
                state["prefs"]["goodreadsUser"] = "999-reader"
                state["prefs"]["goodreadsRss"] = "https://www.goodreads.com/review/list_rss/999?shelf=to-read"
                gr = ls.GoodreadsClient(session_factory=lambda: FakeSession(handler))
                with patch.object(ls.KeyringStore, "_backend_get", return_value=None):
                    out = ls.cmd_sync(state, force_goodreads=True, gr_client=gr)
                titles = [b["title"] for b in out["goodreadsBooks"]]
                self.assertIn("TBR RSS Book", titles)
                # RSS-first priority avoids hitting WAF-protected HTML profile when RSS is set
                self.assertNotIn("Fav Book", titles)
                self.assertFalse(any("/user/show/" in u for u in seen_urls))
                self.assertEqual(out["goodreadsError"], "")

                # When RSS is cleared, profile scraping loads featured books and to-read count
                state["prefs"]["goodreadsRss"] = ""
                seen_urls.clear()
                with patch.object(ls.KeyringStore, "_backend_get", return_value=None):
                    out2 = ls.cmd_sync(state, force_goodreads=True, gr_client=gr)
                titles2 = [b["title"] for b in out2["goodreadsBooks"]]
                self.assertIn("Fav Book", titles2)
                self.assertEqual(out2["goodreadsToReadCount"], 260)
                self.assertTrue(any("/user/show/999-reader" in u for u in seen_urls))
            finally:
                if old_xdg is None:
                    os.environ.pop("XDG_DATA_HOME", None)
                else:
                    os.environ["XDG_DATA_HOME"] = old_xdg

    def test_cmd_check_list_populates_book_availability(self):
        with tempfile.TemporaryDirectory() as td:
            old_xdg = os.environ.get("XDG_DATA_HOME")
            os.environ["XDG_DATA_HOME"] = td

            class MockBC:
                def search_catalog(self, lib, query, limit=3):
                    return [{
                        "source": "bibliocommons",
                        "library": "seattle",
                        "libraryName": "SPL",
                        "metadataId": "S30C1",
                        "title": "Antifragile",
                        "author": "Nassim Taleb",
                        "format": "BK",
                        "materialType": "PHYSICAL",
                        "available": True,
                        "availableCopies": 3,
                        "totalCopies": 5,
                        "heldCopies": 0,
                        "estimatedWaitDays": 0,
                        "callNumber": "121 TAL",
                        "url": "https://seattle.bibliocommons.com/v2/record/S30C1",
                    }]

            class MockOD:
                def search_media(self, lib, query, limit=2):
                    return []

            try:
                state = ls.default_state()
                state["libraries"] = [{"slug": "seattle", "name": "SPL", "shortName": "SPL", "overdriveKey": "", "enabled": True}]
                state["loans"] = [{"id": "seattle:c1", "title": "Already Reading"}]
                state["goodreadsBooks"] = [
                    {"id": "gr:skip", "title": "Already Reading", "shelf": "currently-reading", "searchQuery": "Already Reading"},
                    {"id": "gr:1", "title": "Antifragile", "shelf": "to-read", "searchQuery": "Antifragile Nassim Taleb"},
                ]
                with patch.object(ls.KeyringStore, "_backend_get", return_value=None):
                    out = ls.cmd_check_list(state, max_books=5, bc_client=MockBC(), od_client=MockOD())
                self.assertIn("gr:1", out["bookAvailability"])
                self.assertNotIn("gr:skip", out["bookAvailability"])
                self.assertTrue(out["bookAvailability"]["gr:1"]["availableNow"])
                self.assertEqual(out["bookAvailability"]["gr:1"]["availableCopies"], 3)
            finally:
                if old_xdg is None:
                    os.environ.pop("XDG_DATA_HOME", None)
                else:
                    os.environ["XDG_DATA_HOME"] = old_xdg

    def test_cmd_check_list_skips_finished_favorites(self):
        with tempfile.TemporaryDirectory() as td:
            old_xdg = os.environ.get("XDG_DATA_HOME")
            os.environ["XDG_DATA_HOME"] = td
            searched = []

            class MockBC:
                def search_catalog(self, lib, query, limit=3):
                    searched.append(query)
                    return []

            class MockOD:
                def search_media(self, lib, query, limit=2):
                    return []

            try:
                state = ls.default_state()
                state["libraries"] = [{"slug": "seattle", "name": "SPL", "shortName": "SPL", "overdriveKey": "", "enabled": True}]
                state["goodreadsBooks"] = [
                    {"id": "gr:fav", "title": "Already Finished Favorite", "shelf": "favorite", "searchQuery": "Already Finished Favorite"},
                    {"id": "gr:read", "title": "Already Finished Read", "shelf": "read", "searchQuery": "Already Finished Read"},
                    {"id": "gr:cr", "title": "Active Read", "shelf": "currently-reading", "searchQuery": "Active Read"},
                ]
                state["bookAvailability"] = {"gr:fav": {"availableNow": True}}
                with patch.object(ls.KeyringStore, "_backend_get", return_value=None):
                    out = ls.cmd_check_list(state, max_books=10, bc_client=MockBC(), od_client=MockOD())
                self.assertEqual(searched, ["Active Read"])
                self.assertNotIn("gr:fav", out["bookAvailability"])
                self.assertIn("gr:cr", out["bookAvailability"])
            finally:
                if old_xdg is None:
                    os.environ.pop("XDG_DATA_HOME", None)
                else:
                    os.environ["XDG_DATA_HOME"] = old_xdg

    def test_search_ranks_lower_hold_to_copy_ratio_first(self):
        state = ls.default_state()
        state["libraries"] = [
            {"slug": "seattle", "name": "SPL", "shortName": "SPL", "overdriveKey": "", "enabled": True},
            {"slug": "tpl", "name": "TPL", "shortName": "TPL", "overdriveKey": "", "enabled": True},
        ]

        class MockBC:
            def search_catalog(self, lib, query, limit=3):
                if lib["slug"] == "tpl":
                    return [{
                        "source": "bibliocommons", "library": "tpl", "libraryName": "TPL",
                        "metadataId": "T1", "title": "Deep Work", "author": "Cal Newport",
                        "format": "BK", "materialType": "PHYSICAL",
                        "available": False, "availableCopies": 0, "totalCopies": 1, "heldCopies": 4,
                        "estimatedWaitDays": 0, "callNumber": "", "url": "https://tpl.bibliocommons.com/v2/record/T1",
                    }]
                return [{
                    "source": "bibliocommons", "library": "seattle", "libraryName": "SPL",
                    "metadataId": "S1", "title": "Deep Work", "author": "Cal Newport",
                    "format": "BK", "materialType": "PHYSICAL",
                    "available": False, "availableCopies": 0, "totalCopies": 10, "heldCopies": 5,
                    "estimatedWaitDays": 0, "callNumber": "", "url": "https://seattle.bibliocommons.com/v2/record/S1",
                }]

        class MockOD:
            def search_media(self, lib, query, limit=2):
                return []

        res = ls.cmd_search(state, "Deep Work", include_libby=False, bc_client=MockBC(), od_client=MockOD())
        # SPL has 0.5 holds/copy vs TPL 4.0 holds/copy -> SPL must rank first
        self.assertEqual([r["library"] for r in res["results"]], ["seattle", "tpl"])

    def test_manual_bump_extends_due_date(self):
        with tempfile.TemporaryDirectory() as td:
            old_xdg = os.environ.get("XDG_DATA_HOME")
            os.environ["XDG_DATA_HOME"] = td
            try:
                future_due = (date.today() + timedelta(days=5)).isoformat()
                seed = ls.default_state()
                seed["manualItems"] = [{
                    "id": "manual:abc", "title": "Libby Book", "dueDate": future_due,
                    "expiryDate": "", "kind": "loan", "format": "Libby",
                }]
                ls.save_state(seed)
                with (
                    patch.object(ls.KeyringStore, "_backend_get", return_value=None),
                    patch("sys.stdout", new_callable=io.StringIO),
                ):
                    rc = ls.main(["manual-bump", "--id=manual:abc", "--days=14"])
                self.assertEqual(rc, 0)
                after = ls.load_state()
                expected = (date.fromisoformat(future_due) + timedelta(days=14)).isoformat()
                self.assertEqual(after["manualItems"][0]["dueDate"], expected)
            finally:
                if old_xdg is None:
                    os.environ.pop("XDG_DATA_HOME", None)
                else:
                    os.environ["XDG_DATA_HOME"] = old_xdg


def VegaWithFake(handler):
    return ls.VegaClient(session_factory=lambda: FakeSession(handler))


class VegaDiscoverTests(unittest.TestCase):
    @staticmethod
    def _sample_lib():
        return {
            "slug": "demo",
            "provider": "vega",
            "name": "Example Public Library",
            "shortName": "Example",
            "catalogHost": "catalog.examplelibrary.org",
            "apiHost": "na5.iiivega.com",
            "authHost": "auth.na5.iiivega.com",
            "authPath": "/auth",
            "customerDomain": "demo.na5.iiivega.com",
            "siteCode": "demo",
            "idpType": "cas",
            "overdriveKey": "",
            "defaultBranch": "MAIN",
            "branches": [{"id": "MAIN", "name": "Main Library"}],
            "enabled": True,
            "custom": True,
        }

    def test_validate_custom_https_host_and_parse_library_input(self):
        self.assertEqual(ls.validate_custom_https_host("Catalog.ExampleLibrary.ORG."), "catalog.examplelibrary.org")
        for bad in ("", "localhost", "127.0.0.1", "10.0.0.1", "my.local", "host:8443", "evil.invalid", "singlelabel"):
            with self.assertRaises(ValueError, msg=f"Should reject {bad}"):
                ls.validate_custom_https_host(bad)

        self.assertEqual(ls.parse_library_input("https://seattle.bibliocommons.com/v2/search"), ("bibliocommons", "seattle"))
        self.assertEqual(ls.parse_library_input("tpl"), ("bibliocommons", "tpl"))
        self.assertEqual(
            ls.parse_library_input("https://catalog.examplelibrary.org/search"),
            ("vega", "catalog.examplelibrary.org"),
        )
        self.assertEqual(
            ls.parse_library_input("demo.na5.iiivega.com"),
            ("vega", "demo.na5.iiivega.com"),
        )
        for bad_url in ("http://catalog.examplelibrary.org/", "javascript:alert(1)", "https://127.0.0.1/"):
            with self.assertRaises(ValueError, msg=f"Should reject {bad_url}"):
                ls.parse_library_input(bad_url)

    def test_discover_library_and_rejects_non_vega(self):
        def handler(method, url, kwargs):
            if url == "https://catalog.examplelibrary.org/config.js":
                return FakeResponse(
                    200,
                    text=(
                        "var API_URL = 'https://na5.iiivega.com';\n"
                        "var KEYCLOAK_URL = 'https://auth.na5.iiivega.com:443/auth';\n"
                    ),
                )
            if url == "https://catalog.examplelibrary.org/lookup":
                return FakeResponse(200, text="demo\n")
            if url == "https://na5.iiivega.com/api/search-result/customization/configurations-extended/latest":
                self.assertEqual(kwargs["headers"]["iii-customer-domain"], "demo.na5.iiivega.com")
                self.assertEqual(kwargs["headers"]["iii-host-domain"], "catalog.examplelibrary.org")
                return FakeResponse(200, {"globalHeaderConfiguration": {"title": "Example Public Library"}})
            if url == "https://na5.iiivega.com/api/search-result/customer/customers/connection/idptype":
                return FakeResponse(200, {"idpType": "cas"})
            if url == "https://na5.iiivega.com/api/search-result/customer/locations":
                return FakeResponse(200, [{"code": "MAIN", "name": "Main Library"}])
            return FakeResponse(404)

        info = VegaWithFake(handler).discover_library("catalog.examplelibrary.org")
        self.assertEqual(info["provider"], "vega")
        self.assertEqual(info["slug"], "demo")
        self.assertEqual(info["name"], "Example Public Library")
        self.assertEqual(info["shortName"], "Example")
        self.assertEqual(info["customerDomain"], "demo.na5.iiivega.com")
        self.assertEqual(info["authHost"], "auth.na5.iiivega.com")
        self.assertEqual(info["authPath"], "/auth")
        self.assertEqual(info["idpType"], "cas")

        bad_client = VegaWithFake(lambda m, u, kw: FakeResponse(404, text="Not found"))
        with self.assertRaises(ValueError):
            bad_client.discover_library("notvega.examplelibrary.org")

    def test_login_cas_pkce_ignores_commented_inputs_and_aborts_on_captcha(self):
        cas_html = """
        <form action="/iii/cas/login;jsessionid=ABC?service=https://auth.na5.iiivega.com/auth/realms/demo/broker/cas/endpoint" method="post">
          <!-- <input id="name" name="name" type="text">
               <input id="user_name" name="username" type="text"> -->
          <input id="code" name="code" type="text">
          <input id="pin" name="pin" type="password">
          <input type="hidden" name="lt" value="LT-123" />
          <input type="hidden" name="_eventId" value="submit" />
        </form>
        """
        submitted = {}
        state_holder = {}

        def handler(method, url, kwargs):
            if url.startswith("https://auth.na5.iiivega.com/auth/realms/demo/protocol/openid-connect/auth"):
                qs = ls.urllib.parse.parse_qs(ls.urllib.parse.urlsplit(url).query)
                state_holder["state"] = qs["state"][0]
                return FakeResponse(303, headers={"Location": "https://auth.na5.iiivega.com/auth/realms/demo/broker/cas/login?tab_id=1"})
            if url.startswith("https://auth.na5.iiivega.com/auth/realms/demo/broker/cas/login"):
                return FakeResponse(303, headers={"Location": "https://classic.examplelibrary.org/iii/cas/login?service=x"})
            if method == "GET" and url.startswith("https://classic.examplelibrary.org/iii/cas/login"):
                return FakeResponse(200, text=cas_html)
            if method == "POST" and url.startswith("https://classic.examplelibrary.org/iii/cas/login"):
                submitted.update(kwargs.get("data") or {})
                return FakeResponse(
                    302,
                    headers={"Location": "https://auth.na5.iiivega.com/auth/realms/demo/broker/cas/endpoint?ticket=ST-1"},
                )
            if url.startswith("https://auth.na5.iiivega.com/auth/realms/demo/broker/cas/endpoint"):
                return FakeResponse(
                    302,
                    headers={
                        "Location": f"https://catalog.examplelibrary.org/?state={state_holder['state']}&code=AUTH-CODE-9"
                    },
                )
            if method == "POST" and url == "https://auth.na5.iiivega.com/auth/realms/demo/protocol/openid-connect/token":
                self.assertEqual(kwargs["data"]["grant_type"], "authorization_code")
                self.assertEqual(kwargs["data"]["code"], "AUTH-CODE-9")
                return FakeResponse(200, {"access_token": "JWT-TOKEN-1"})
            if url == "https://na5.iiivega.com/api/search-result/patrons/me":
                self.assertEqual(kwargs["headers"]["Authorization"], "Bearer JWT-TOKEN-1")
                self.assertEqual(kwargs["headers"]["Api-Version"], "2")
                self.assertEqual(kwargs.get("params"), {"listsPrefetch": "10", "showcasesPrefetch": "10"})
                return FakeResponse(200, {"id": 55501, "preferredPickupLocationCode": "MAIN", "homeLibraryCode": "MAIN"})
            if url == "https://na5.iiivega.com/api/search-result/customer/locations":
                return FakeResponse(200, [{"code": "MAIN", "name": "Main Library"}])
            return FakeResponse(404)

        client = VegaWithFake(handler)
        _sess, ctx = client.login(self._sample_lib(), "2111100001234", "4321")
        self.assertEqual(ctx["token"], "JWT-TOKEN-1")
        self.assertEqual(ctx["patronId"], "55501")
        self.assertEqual(ctx["preferredPickupLocation"], "MAIN")
        self.assertEqual(submitted.get("code"), "2111100001234")
        self.assertEqual(submitted.get("pin"), "4321")
        self.assertNotIn("username", submitted)
        self.assertEqual(submitted.get("lt"), "LT-123")

        # Captcha page must abort cleanly without bypass
        captcha_client = VegaWithFake(
            lambda m, u, kw: FakeResponse(200, text='<div class="h-captcha" data-sitekey="x"></div>')
        )
        with self.assertRaises(PermissionError) as cap_err:
            captcha_client.login(self._sample_lib(), "123", "456")
        self.assertEqual(str(cap_err.exception), "captcha_required")

        # Direct password grant when idpType is modal
        modal_lib = dict(self._sample_lib(), idpType="modal")
        def modal_handler(method, url, kwargs):
            if method == "POST" and url.endswith("/protocol/openid-connect/token"):
                self.assertEqual(kwargs["data"]["grant_type"], "password")
                return FakeResponse(200, {"access_token": "JWT-PASS-2"})
            if url.endswith("/patrons/me"):
                return FakeResponse(200, {"id": 999, "preferredPickupLocationCode": "MAIN"})
            if url.endswith("/customer/locations"):
                return FakeResponse(200, [])
            return FakeResponse(404)

        _sess2, ctx2 = VegaWithFake(modal_handler).login(modal_lib, "card1", "pin1")
        self.assertEqual(ctx2["token"], "JWT-PASS-2")
        self.assertEqual(ctx2["patronId"], "999")

    def test_search_catalog_checkouts_holds_and_mutations(self):
        seen_calls = []

        def handler(method, url, kwargs):
            seen_calls.append((method, url, kwargs))
            if url.endswith("/search/format-groups"):
                return FakeResponse(
                    200,
                    {
                        "data": [
                            {
                                "id": "fg-1",
                                "title": '<b>Antifragile</b>',
                                "primaryAgent": {"label": "Taleb, Nassim Nicholas, 1960-"},
                                "materialTabs": [
                                    {
                                        "name": "Book",
                                        "type": "physical",
                                        "callNumber": "121 TAL",
                                        "availability": {"status": {"general": "Available"}},
                                        "recordIds": ["1001", "1002"],
                                        "editions": [{"recordId": "1001", "availabilityStatus": "Available"}],
                                    },
                                    {
                                        "name": "eBook",
                                        "type": "electronic",
                                        "availability": {
                                            "status": {"general": "CheckAvailability", "electronicLocator": "Available"},
                                            "vendors": {"overdrive": {"reserveId": ["od-111"]}},
                                        },
                                        "editions": [],
                                    },
                                ],
                            },
                            {
                                "id": "fg-2",
                                "title": "Instant Title",
                                "primaryAgent": {"label": "Jane Doe"},
                                "materialTabs": [
                                    {
                                        "name": "eAudiobook",
                                        "type": "electronic",
                                        "availability": {
                                            "status": {"electronicLocator": "Available"},
                                            "vendors": {"hoopla": {"reserveId": ["hp-222"]}},
                                        },
                                        "editions": [],
                                    }
                                ],
                            },
                        ]
                    },
                )
            if "/gates/resource-count" in url:
                return FakeResponse(200, {"entries": [{"bibId": "1001", "copies": 2, "holds": 0}, {"bibId": "1002", "copies": 1, "holds": 1}]})
            if url.endswith("/overdrive/products/availability"):
                self.assertEqual(kwargs.get("json"), ["od-111"])
                return FakeResponse(200, [{"reserveId": "od-111", "available": False, "copiesOwned": 5, "copiesAvailable": 0, "numberOfHolds": 12}])
            if url.endswith("/patrons/me/checkouts"):
                return FakeResponse(
                    200,
                    [
                        {
                            "id": "chk-1",
                            "recordId": "1001",
                            "dueDate": "2026-12-08",
                            "renewalCount": 1,
                            "vendor": "gates",
                            "resource": {"id": "fg-1", "title": '<script>bad</script>Designing Systems', "type": "Book", "materialType": "Book"},
                        }
                    ],
                )
            if url.endswith("/gates/patrons/me/fines"):
                return FakeResponse(200, {"data": [{"recordId": "1001", "amount": 0.5}], "totalOutstandingAmount": 0.5})
            if url.endswith("/patrons/me/holds"):
                return FakeResponse(
                    200,
                    [
                        {
                            "id": "h-ready",
                            "status": "i",
                            "frozen": False,
                            "expirationDate": "2026-12-02",
                            "location": "MAIN",
                            "allowedActions": ["cancel"],
                            "resource": {"id": "fg-1", "title": "Ready Book", "materialType": "Book"},
                        },
                        {
                            "id": "h-frozen",
                            "status": "0",
                            "frozen": True,
                            "priority": 4,
                            "location": "MAIN",
                            "allowedActions": ["cancel", "unfreeze"],
                            "resource": {"id": "fg-2", "title": "Frozen Audio", "materialType": "Audiobook"},
                        },
                    ],
                )
            if url.endswith("/patrons/me/checkouts/chk-1/renew"):
                return FakeResponse(200, {"ok": True})
            if method == "POST" and url.endswith("/gates/holds"):
                self.assertEqual(kwargs["json"]["patronId"], "55501")
                self.assertEqual(kwargs["json"]["recordNumber"], "1001")
                self.assertEqual(kwargs["json"]["pickupLocation"], "MAIN")
                return FakeResponse(200, {"ok": True})
            if method == "POST" and url.endswith("/overdrive/holds"):
                self.assertEqual(kwargs["json"], {"reserveId": "od-111"})
                return FakeResponse(201, {"ok": True})
            if method == "PUT" and url.endswith("/gates/holds/h-frozen/freeze"):
                return FakeResponse(200, {"ok": True})
            if method == "PUT" and url.endswith("/gates/holds/h-frozen/unfreeze"):
                return FakeResponse(200, {"ok": True})
            if method == "DELETE" and url.endswith("/gates/holds/h-ready"):
                return FakeResponse(204)
            return FakeResponse(404)

        client = VegaWithFake(handler)
        lib = self._sample_lib()
        auth_ctx = {"token": "TOK", "patronId": "55501", "preferredPickupLocation": "MAIN", "locationsMap": {"MAIN": "Main Library"}}
        sess = FakeSession(handler)

        hits = client.search_catalog(lib, "Antifragile", limit=3)
        self.assertEqual(len(hits), 3)
        self.assertEqual(hits[0]["author"], "Nassim Nicholas Taleb")
        self.assertEqual(hits[0]["title"], "Antifragile")
        self.assertEqual(hits[0]["totalCopies"], 3)
        self.assertEqual(hits[0]["heldCopies"], 1)
        self.assertEqual(hits[0]["url"], "https://catalog.examplelibrary.org/search/card?id=fg-1&entityType=FormatGroup")
        self.assertEqual(hits[1]["metadataId"], "overdrive:od-111")
        self.assertEqual(hits[1]["heldCopies"], 12)
        self.assertEqual(hits[2]["metadataId"], "hoopla:hp-222")

        loans = client.fetch_checkouts(sess, lib, auth_ctx)
        self.assertEqual(len(loans), 1)
        self.assertEqual(loans[0]["title"], "Designing Systems")
        self.assertEqual(loans[0]["fines"], 0.5)
        self.assertTrue(loans[0]["canRenew"])

        holds = client.fetch_holds(sess, lib, auth_ctx)
        self.assertEqual(holds[0]["status"], "READY_FOR_PICKUP")
        self.assertEqual(holds[0]["expiryDate"], "2026-12-02")
        self.assertEqual(holds[0]["pickupBranch"], "Main Library")
        self.assertEqual(holds[1]["status"], "SUSPENDED")
        self.assertTrue(holds[1]["isSuspended"])
        self.assertTrue(holds[1]["canSuspend"])
        self.assertEqual(holds[1]["holdsPosition"], 4)

        self.assertEqual(client.renew_checkouts(sess, lib, auth_ctx, ["chk-1"])["renewed"], 1)
        self.assertTrue(client.place_hold(sess, lib, auth_ctx, "1001")["ok"])
        self.assertTrue(client.place_hold(sess, lib, auth_ctx, "overdrive:od-111")["ok"])
        self.assertTrue(client.update_hold_suspension(sess, lib, auth_ctx, "h-frozen", True)["suspended"])
        self.assertFalse(client.update_hold_suspension(sess, lib, auth_ctx, "h-frozen", False)["suspended"])
        self.assertTrue(client.cancel_hold(sess, lib, auth_ctx, "h-ready")["ok"])

    def test_add_library_cli_and_sync_search_multi_provider(self):
        with tempfile.TemporaryDirectory() as td:
            old_xdg = os.environ.get("XDG_DATA_HOME")
            os.environ["XDG_DATA_HOME"] = td

            class MockVega:
                def discover_library(self, host):
                    return VegaDiscoverTests._sample_lib()

                def search_catalog(self, lib, query, limit=3):
                    return [{
                        "source": "vega", "library": lib["slug"], "libraryName": "Example",
                        "metadataId": "1001", "title": "The Great Gatsby", "author": "F. Scott Fitzgerald",
                        "format": "BK", "materialType": "PHYSICAL", "available": True,
                        "availableCopies": 2, "totalCopies": 3, "heldCopies": 0,
                        "estimatedWaitDays": 0, "callNumber": "FIC FITZ",
                        "url": "https://catalog.examplelibrary.org/search/card?id=fg-1&entityType=FormatGroup",
                    }]

            try:
                with (
                    patch.object(ls.KeyringStore, "_backend_get", return_value=None),
                    patch.object(ls, "VegaClient", return_value=MockVega()),
                    patch("sys.stdout", new_callable=io.StringIO) as out,
                ):
                    rc = ls.main(["add-library", "--slug=https://catalog.examplelibrary.org/"])
                self.assertEqual(rc, 0)
                payload = json.loads(out.getvalue())
                self.assertEqual(payload["libraries"][0]["provider"], "vega")
                self.assertEqual(payload["libraries"][0]["catalogHost"], "catalog.examplelibrary.org")

                st = ls.load_state()
                sres = ls.cmd_search(st, "The Great Gatsby", include_libby=False, vega_client=MockVega())
                self.assertEqual(sres["results"][0]["source"], "vega")
                self.assertEqual(sres["results"][0]["library"], "demo")
            finally:
                if old_xdg is None:
                    os.environ.pop("XDG_DATA_HOME", None)
                else:
                    os.environ["XDG_DATA_HOME"] = old_xdg

    def test_validate_https_url_allows_443_and_vega_login_edge_cases(self):
        self.assertEqual(
            ls.validate_https_url("https://auth.na5.iiivega.com:443/auth/realms/demo"),
            "https://auth.na5.iiivega.com/auth/realms/demo",
        )
        with self.assertRaises(ValueError):
            ls.validate_https_url("https://auth.na5.iiivega.com:8443/auth")

        # 1. Strips whitespace from pasted numeric barcode & follows meta-refresh with code
        cas_html = """
        <form action="/iii/cas/login?service=https://auth.na5.iiivega.com/auth/realms/demo/broker/cas/endpoint" method="post">
          <input id="code" name="code" type="text">
          <input id="pin" name="pin" type="password">
          <input type="hidden" name="lt" value="LT-META" />
        </form>
        """
        submitted_meta = {}
        state_meta = {}

        def meta_handler(method, url, kwargs):
            if url.startswith("https://auth.na5.iiivega.com/auth/realms/demo/protocol/openid-connect/auth"):
                qs = ls.urllib.parse.parse_qs(ls.urllib.parse.urlsplit(url).query)
                state_meta["state"] = qs["state"][0]
                return FakeResponse(303, headers={"Location": "https://classic.examplelibrary.org/iii/cas/login?secret_q=1"})
            if method == "GET" and url.startswith("https://classic.examplelibrary.org/iii/cas/login"):
                return FakeResponse(200, text=cas_html)
            if method == "POST" and url.startswith("https://classic.examplelibrary.org/iii/cas/login"):
                submitted_meta.update(kwargs.get("data") or {})
                return FakeResponse(
                    200,
                    text=f'<meta http-equiv="refresh" content="0;url=https://catalog.examplelibrary.org/?state={state_meta["state"]}&code=META-CODE-1">',
                )
            if method == "POST" and url == "https://auth.na5.iiivega.com/auth/realms/demo/protocol/openid-connect/token":
                self.assertEqual(kwargs["data"]["code"], "META-CODE-1")
                return FakeResponse(200, {"access_token": "TOK-META"})
            if url.endswith("/patrons/me"):
                return FakeResponse(200, {"id": 42, "preferredPickupLocationCode": "MAIN"})
            if url.endswith("/customer/locations"):
                return FakeResponse(200, [{"code": "MAIN", "name": "Main Library"}])
            return FakeResponse(404)

        _sess, ctx = VegaWithFake(meta_handler).login(self._sample_lib(), "2111 1000 01234", "9999")
        self.assertEqual(submitted_meta.get("code"), "2111100001234")
        self.assertEqual(ctx["token"], "TOK-META")

        # 2. Surfaces sanitized CAS invalid credentials error & Keycloak HTTP 417 error without leaking secrets
        def bad_cas_handler(method, url, kwargs):
            if url.startswith("https://auth.na5.iiivega.com/auth/realms/demo/protocol/openid-connect/auth"):
                return FakeResponse(303, headers={"Location": "https://classic.examplelibrary.org/iii/cas/login?token=SECRETQ"})
            if method == "GET":
                return FakeResponse(200, text=cas_html)
            if method == "POST":
                return FakeResponse(200, text='<div class="errors">Sorry, the information you submitted was invalid. Please try again.</div>')
            return FakeResponse(404)

        with self.assertRaises(ValueError) as err_cas:
            VegaWithFake(bad_cas_handler).login(self._sample_lib(), "BADBARCODE", "SECRET_PIN")
        msg_cas = str(err_cas.exception)
        self.assertIn("classic.examplelibrary.org", msg_cas)
        self.assertIn("Sorry, the information you submitted was invalid", msg_cas)
        self.assertNotIn("SECRET_PIN", msg_cas)
        self.assertNotIn("SECRETQ", msg_cas)

        def kc_417_handler(method, url, kwargs):
            if url.startswith("https://auth.na5.iiivega.com/auth/realms/demo/protocol/openid-connect/auth"):
                return FakeResponse(303, headers={"Location": "https://classic.examplelibrary.org/iii/cas/login"})
            if method == "GET" and url.startswith("https://classic.examplelibrary.org"):
                return FakeResponse(200, text=cas_html)
            if method == "POST" and url.startswith("https://classic.examplelibrary.org"):
                return FakeResponse(302, headers={"Location": "https://auth.na5.iiivega.com/auth/realms/demo/broker/cas/endpoint?ticket=ST"})
            if url.startswith("https://auth.na5.iiivega.com/auth/realms/demo/broker/cas/endpoint"):
                return FakeResponse(417, text='<p class="instruction">Unexpected error when authenticating with identity provider</p>')
            return FakeResponse(404)

        with self.assertRaises(ValueError) as err_kc:
            VegaWithFake(kc_417_handler).login(self._sample_lib(), "21111", "1234")
        self.assertIn("HTTP 417", str(err_kc.exception))
        self.assertIn("Unexpected error when authenticating", str(err_kc.exception))

        # 3. Patron profile v2 500 falls back to v1 200, and double failure surfaces sanitized JSON detail
        modal_lib = dict(self._sample_lib(), idpType="modal")

        def v1_fallback_handler(method, url, kwargs):
            if method == "POST" and url.endswith("/protocol/openid-connect/token"):
                return FakeResponse(200, {"access_token": "TOK-FB"})
            if url.endswith("/patrons/me"):
                if kwargs["headers"].get("Api-Version") == "2":
                    return FakeResponse(500, {"message": "v2 prefetch unavailable"})
                return FakeResponse(200, {"id": 777, "preferredPickupLocationCode": "MAIN", "homeLibraryCode": "MAIN"})
            if url.endswith("/customer/locations"):
                return FakeResponse(200, [])
            return FakeResponse(404)

        _sess3, ctx3 = VegaWithFake(v1_fallback_handler).login(modal_lib, "card1", "pin1")
        self.assertEqual(ctx3["patronId"], "777")
        self.assertEqual(ctx3["homeLibraryCode"], "MAIN")

        def both_fail_handler(method, url, kwargs):
            if method == "POST" and url.endswith("/protocol/openid-connect/token"):
                return FakeResponse(200, {"access_token": "TOK-FAIL"})
            if url.endswith("/patrons/me"):
                return FakeResponse(500, {"message": "ILS session <b>rejected</b>"})
            return FakeResponse(404)

        with self.assertRaises(ValueError) as err_prof:
            VegaWithFake(both_fail_handler).login(modal_lib, "card1", "pin1")
        self.assertIn("HTTP 500", str(err_prof.exception))
        self.assertIn("ILS session rejected", str(err_prof.exception))

    def test_renew_all_skips_recently_borrowed_loans_and_only_renews_due_soon(self):
        with tempfile.TemporaryDirectory() as td:
            old_xdg = os.environ.get("XDG_DATA_HOME")
            os.environ["XDG_DATA_HOME"] = td
            renewed_ids = []

            class MockBC:
                def login(self, slug, user, pin):
                    return object(), "ACC1"

                def renew_checkouts(self, sess, slug, acc_id, cids):
                    renewed_ids.extend(cids)
                    return {"renewed": len(cids), "failed": 0, "messages": []}

                def fetch_checkouts(self, sess, slug, lib_name, acc_id):
                    return []

                def fetch_holds(self, sess, slug, lib_name, acc_id):
                    return []

            try:
                today = date.today()
                seed = ls.default_state()
                seed["prefs"]["returnWarnDays"] = 3
                seed["libraries"] = [
                    {
                        "slug": "seattle",
                        "name": "SPL",
                        "shortName": "SPL",
                        "overdriveKey": "",
                        "enabled": True,
                    }
                ]
                seed["loans"] = [
                    {"id": "seattle:checkout:over", "checkoutId": "over", "library": "seattle", "title": "Overdue", "dueDate": (today - timedelta(days=1)).isoformat(), "canRenew": True},
                    {"id": "seattle:checkout:soon", "checkoutId": "soon", "library": "seattle", "title": "Due Soon", "dueDate": (today + timedelta(days=2)).isoformat(), "canRenew": True},
                    {"id": "seattle:checkout:fresh", "checkoutId": "fresh", "library": "seattle", "title": "Borrowed Today", "dueDate": (today + timedelta(days=18)).isoformat(), "canRenew": True},
                ]
                ls.save_state(seed)
                with (
                    patch.object(ls.KeyringStore, "_backend_get", return_value=json.dumps({"username": "123", "pin": "456"})),
                    patch.object(ls, "BiblioCommonsClient", return_value=MockBC()),
                    patch("sys.stdout", new_callable=io.StringIO) as out,
                ):
                    rc = ls.main(["renew-all"])
                self.assertEqual(rc, 0)
                self.assertEqual(sorted(renewed_ids), ["over", "soon"])
                self.assertNotIn("fresh", renewed_ids)
                self.assertIn("Renewed 2 item(s)", out.getvalue())

                # When only far-future renewable loans remain, renew-all returns a clean no-op without calling login
                seed["loans"] = [
                    {"id": "seattle:checkout:fresh", "checkoutId": "fresh", "library": "seattle", "title": "Borrowed Today", "dueDate": (today + timedelta(days=18)).isoformat(), "canRenew": True},
                ]
                ls.save_state(seed)
                renewed_ids.clear()
                with (
                    patch.object(ls.KeyringStore, "_backend_get", return_value=None),
                    patch("sys.stdout", new_callable=io.StringIO) as out2,
                ):
                    rc2 = ls.main(["renew-all"])
                self.assertEqual(rc2, 0)
                self.assertEqual(renewed_ids, [])
                self.assertIn("No due-soon loans eligible to renew", out2.getvalue())
            finally:
                if old_xdg is None:
                    os.environ.pop("XDG_DATA_HOME", None)
                else:
                    os.environ["XDG_DATA_HOME"] = old_xdg

    def test_bibliocommons_place_and_cancel_hold_check_failures_and_branch(self):
        client = BiblioCommonsWithFake(lambda m, u, k: FakeResponse(200, {}))
        with self.assertRaises(ValueError) as err_branch:
            client.place_hold(client.session_factory(), "metro", "ACC1", "S173C999", "PHYSICAL", "")
        self.assertIn("pickup branch", str(err_branch.exception).lower())

        fail_client = BiblioCommonsWithFake(
            lambda m, u, k: FakeResponse(200, {"failures": [{"message": "Title is not eligible for hold"}]})
        )
        with self.assertRaises(ValueError) as err_place:
            fail_client.place_hold(fail_client.session_factory(), "metro", "ACC1", "S173C999", "PHYSICAL", "CEN")
        self.assertIn("Title is not eligible for hold", str(err_place.exception))

        cancel_fail_200 = BiblioCommonsWithFake(
            lambda m, u, k: FakeResponse(200, {"failures": [{"reason": "Hold cannot be cancelled"}]})
        )
        with self.assertRaises(ValueError) as err_cancel_200:
            cancel_fail_200.cancel_hold(cancel_fail_200.session_factory(), "metro", "ACC1", "h1", "S173C999")
        self.assertIn("Hold cannot be cancelled", str(err_cancel_200.exception))

        cancel_fail_400 = BiblioCommonsWithFake(
            lambda m, u, k: FakeResponse(400, {"error": {"message": "Hold already removed"}})
        )
        with self.assertRaises(ValueError) as err_cancel_400:
            cancel_fail_400.cancel_hold(cancel_fail_400.session_factory(), "metro", "ACC1", "h1", "S173C999")
        self.assertIn("Hold already removed", str(err_cancel_400.exception))

    def test_scoped_hold_and_renew_actions_never_sync_goodreads_or_other_libraries(self):
        with tempfile.TemporaryDirectory() as td:
            old_xdg = os.environ.get("XDG_DATA_HOME")
            os.environ["XDG_DATA_HOME"] = td
            seen_slugs = []

            class ScopedBC:
                def login(self, slug, user, pin):
                    seen_slugs.append(slug)
                    if slug != "seattle":
                        raise AssertionError(f"Should not touch {slug}")
                    return object(), "ACC1"

                def place_hold(self, sess, slug, acc_id, metadata_id, material_type="PHYSICAL", branch_id=""):
                    return {"ok": True, "position": 3}

                def cancel_hold(self, sess, slug, acc_id, hold_id, metadata_id=""):
                    return {"ok": True}

                def renew_checkouts(self, sess, slug, acc_id, cids):
                    return {"renewed": len(cids), "failed": 0, "messages": []}

                def fetch_holds(self, sess, slug, lib_name, acc_id):
                    return [{"id": f"{slug}:hold:h1", "holdId": "h1", "library": slug, "title": "The Payoff", "status": "NOT_YET_AVAILABLE", "holdsPosition": 3}]

                def fetch_checkouts(self, sess, slug, lib_name, acc_id):
                    return []

            class BombGoodreads:
                def fetch_public_profile_with_meta(self, user_slug):
                    raise AssertionError("Scoped action must not hit Goodreads")

                def fetch_rss(self, rss_url):
                    raise AssertionError("Scoped action must not hit Goodreads")

            try:
                today = date.today()
                seed = ls.default_state()
                seed["prefs"]["goodreadsUser"] = "999-reader"
                seed["lastError"] = "seattle: stale timeout; sfpl: card expired"
                seed["libraries"] = [
                    {"slug": "seattle", "name": "SPL", "shortName": "SPL", "defaultBranch": "CEN", "enabled": True},
                    {"slug": "sfpl", "name": "SFPL", "shortName": "SFPL", "defaultBranch": "X", "enabled": True},
                ]
                seed["holds"] = [
                    {"id": "sfpl:hold:sf1", "holdId": "sf1", "library": "sfpl", "title": "SF Book", "status": "NOT_YET_AVAILABLE", "holdsPosition": 5}
                ]
                seed["loans"] = [
                    {"id": "seattle:checkout:c1", "checkoutId": "c1", "library": "seattle", "title": "Due Soon", "dueDate": (today + timedelta(days=1)).isoformat(), "canRenew": True}
                ]
                ls.save_state(seed)

                with (
                    patch.object(ls.KeyringStore, "_backend_get", return_value=json.dumps({"username": "123", "pin": "456"})),
                    patch.object(ls, "BiblioCommonsClient", return_value=ScopedBC()),
                    patch.object(ls, "GoodreadsClient", return_value=BombGoodreads()),
                    patch("sys.stdout", new_callable=io.StringIO) as out_place,
                ):
                    rc = ls.main(["place-hold", "--library=seattle", "--metadata-id=S30C99", "--material-type=PHYSICAL"])
                self.assertEqual(rc, 0)
                payload = json.loads(out_place.getvalue())
                self.assertTrue(payload["actionOk"])
                self.assertIn("Queue #3", payload["actionMessage"])
                self.assertEqual(payload["lastError"], "sfpl: card expired")
                self.assertEqual(sorted(h["library"] for h in payload["holds"]), ["seattle", "sfpl"])

                with (
                    patch.object(ls.KeyringStore, "_backend_get", return_value=json.dumps({"username": "123", "pin": "456"})),
                    patch.object(ls, "BiblioCommonsClient", return_value=ScopedBC()),
                    patch.object(ls, "GoodreadsClient", return_value=BombGoodreads()),
                    patch("sys.stdout", new_callable=io.StringIO) as out_cancel,
                ):
                    rc2 = ls.main(["cancel-hold", "--library=seattle", "--hold-id=h1", "--metadata-id=S30C99"])
                self.assertEqual(rc2, 0)
                self.assertTrue(json.loads(out_cancel.getvalue())["actionOk"])

                with (
                    patch.object(ls.KeyringStore, "_backend_get", return_value=json.dumps({"username": "123", "pin": "456"})),
                    patch.object(ls, "BiblioCommonsClient", return_value=ScopedBC()),
                    patch.object(ls, "GoodreadsClient", return_value=BombGoodreads()),
                    patch("sys.stdout", new_callable=io.StringIO) as out_renew,
                ):
                    rc3 = ls.main(["renew-all"])
                self.assertEqual(rc3, 0)
                self.assertTrue(json.loads(out_renew.getvalue())["actionOk"])
                self.assertEqual(set(seen_slugs), {"seattle"})
            finally:
                if old_xdg is None:
                    os.environ.pop("XDG_DATA_HOME", None)
                else:
                    os.environ["XDG_DATA_HOME"] = old_xdg

    def test_goodreads_waf_202_isolates_error_sets_cooldown_and_clears_on_actions(self):
        with tempfile.TemporaryDirectory() as td:
            old_xdg = os.environ.get("XDG_DATA_HOME")
            os.environ["XDG_DATA_HOME"] = td
            calls = []

            def waf_handler(method, url, kwargs):
                calls.append(url)
                return FakeResponse(202, headers={"x-amzn-waf-action": "challenge"}, text="")

            try:
                state = ls.default_state()
                state["prefs"]["goodreadsUser"] = "999-reader"
                state["goodreadsBooks"] = [
                    {"id": "gr-csv:1", "title": "Saved CSV Book", "author": "Author", "shelf": "to-read", "rating": 0, "url": "", "searchQuery": "Saved CSV Book"}
                ]
                gr_waf = ls.GoodreadsClient(session_factory=lambda: FakeSession(waf_handler))
                with patch.object(ls.KeyringStore, "_backend_get", return_value=None):
                    out = ls.cmd_sync(state, force_goodreads=False, gr_client=gr_waf)
                self.assertEqual(len(calls), 1)
                self.assertEqual(out["lastError"], "")
                self.assertIn("202", out["goodreadsError"])
                self.assertTrue(state["goodreadsBlockedUntil"])
                self.assertEqual(out["goodreadsBooks"][0]["id"], "gr-csv:1")

                with patch.object(ls.KeyringStore, "_backend_get", return_value=None):
                    out2 = ls.cmd_sync(state, force_goodreads=False, gr_client=gr_waf)
                self.assertEqual(len(calls), 1)
                self.assertEqual(out2["lastError"], "")
                self.assertIn("202", out2["goodreadsError"])

                # Explicit goodreads-sync retries despite cooldown and returns actionOk: False on 202
                ls.save_state(state)
                with (
                    patch.object(ls, "GoodreadsClient", return_value=gr_waf),
                    patch("sys.stdout", new_callable=io.StringIO) as out_explicit,
                ):
                    rc = ls.main(["goodreads-sync"])
                self.assertEqual(rc, 0)
                explicit_payload = json.loads(out_explicit.getvalue())
                self.assertFalse(explicit_payload["actionOk"])
                self.assertIn("202", explicit_payload["actionMessage"])
                self.assertEqual(explicit_payload["lastError"], "")

                # clear-error wipes persisted lastError cleanly
                st_err = ls.load_state()
                st_err["lastError"] = "sfpl: timeout"
                ls.save_state(st_err)
                with patch("sys.stdout", new_callable=io.StringIO) as out_clr:
                    rc_clr = ls.main(["clear-error"])
                self.assertEqual(rc_clr, 0)
                self.assertEqual(json.loads(out_clr.getvalue())["lastError"], "")

                # update-prefs changing Goodreads source clears goodreadsError & cooldown
                prefs_payload = json.dumps({"goodreadsRss": "https://www.goodreads.com/review/list_rss/999?shelf=to-read"})
                with (
                    patch("sys.stdin", io.StringIO(prefs_payload)),
                    patch("sys.stdout", new_callable=io.StringIO) as out_prefs,
                ):
                    rc_prefs = ls.main(["update-prefs"])
                self.assertEqual(rc_prefs, 0)
                prefs_out = json.loads(out_prefs.getvalue())
                self.assertEqual(prefs_out["goodreadsError"], "")
                self.assertEqual(ls.load_state()["goodreadsBlockedUntil"], "")
            finally:
                if old_xdg is None:
                    os.environ.pop("XDG_DATA_HOME", None)
                else:
                    os.environ["XDG_DATA_HOME"] = old_xdg

    def test_goodreads_refresh_interval_is_24h_and_rss_404_explains_retirement(self):
        self.assertEqual(ls.GOODREADS_SYNC_INTERVAL_SECONDS, 24 * 3600)
        self.assertEqual(ls.GOODREADS_WAF_COOLDOWN_HOURS, 72)

        gr_404 = ls.GoodreadsClient(session_factory=lambda: FakeSession(lambda m, u, k: FakeResponse(404, text="Not Found")))
        with self.assertRaises(ValueError) as err_rss:
            gr_404.fetch_rss("https://www.goodreads.com/review/list_rss/999?shelf=to-read")
        self.assertIn("retired RSS", str(err_rss.exception))
        self.assertIn("CSV", str(err_rss.exception))

        with tempfile.TemporaryDirectory() as td:
            old_xdg = os.environ.get("XDG_DATA_HOME")
            os.environ["XDG_DATA_HOME"] = td
            profile_calls = []

            def profile_handler(method, url, kwargs):
                profile_calls.append(url)
                return FakeResponse(200, text='<div id="currently_reading"><a href="/book/show/11"><img alt="Deep Work by Cal Newport" /></a></div>')

            try:
                now_utc = datetime.now(timezone.utc)
                state = ls.default_state()
                state["prefs"]["goodreadsUser"] = "999-reader"
                state["goodreadsBooks"] = [
                    {"id": "gr:1", "title": "Cached Book", "author": "Author", "shelf": "to-read", "rating": 0, "url": "", "searchQuery": "Cached Book"}
                ]
                gr_ok = ls.GoodreadsClient(session_factory=lambda: FakeSession(profile_handler))

                # 12h old Goodreads sync must be skipped under the 24h refresh interval
                state["lastGoodreadsSync"] = (now_utc - timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%SZ")
                with patch.object(ls.KeyringStore, "_backend_get", return_value=None):
                    ls.cmd_sync(state, force_goodreads=False, gr_client=gr_ok)
                self.assertEqual(len(profile_calls), 0)

                # 25h old Goodreads sync refreshes cleanly
                state["lastGoodreadsSync"] = (now_utc - timedelta(hours=25)).strftime("%Y-%m-%dT%H:%M:%SZ")
                with patch.object(ls.KeyringStore, "_backend_get", return_value=None):
                    ls.cmd_sync(state, force_goodreads=False, gr_client=gr_ok)
                self.assertEqual(len(profile_calls), 1)
            finally:
                if old_xdg is None:
                    os.environ.pop("XDG_DATA_HOME", None)
                else:
                    os.environ["XDG_DATA_HOME"] = old_xdg


class HttpTransportSecurityTests(unittest.TestCase):
    def test_validate_public_dns_blocks_non_public_ips_and_allows_global(self):
        with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]):
            ls.validate_public_dns("catalog.examplelibrary.org")

        for bad_ip in ("127.0.0.1", "10.0.0.5", "192.168.1.20", "169.254.169.254", "::1", "fe80::1%eth0"):
            with (
                patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", (bad_ip, 443))]),
                self.assertRaises(ValueError, msg=f"Should reject {bad_ip}"),
            ):
                ls.validate_public_dns("rebind.examplelibrary.org")

    def test_http_response_decodes_gzip_deflate_and_caps_gzip_bomb(self):
        import zlib

        payload = json.dumps({"ok": True, "items": ["a", "b"]}).encode("utf-8")

        gz_comp = zlib.compressobj(9, zlib.DEFLATED, 16 + zlib.MAX_WBITS)
        gz_bytes = gz_comp.compress(payload) + gz_comp.flush()
        resp_gz = ls.HttpResponse(
            200,
            headers={"content-encoding": "gzip", "content-type": "application/json; charset=utf-8"},
            raw=io.BytesIO(gz_bytes),
        )
        self.assertEqual(resp_gz.json(), {"ok": True, "items": ["a", "b"]})

        raw_comp = zlib.compressobj(9, zlib.DEFLATED, -zlib.MAX_WBITS)
        raw_bytes = raw_comp.compress(payload) + raw_comp.flush()
        resp_raw = ls.HttpResponse(
            200,
            headers={"Content-Encoding": "deflate"},
            raw=io.BytesIO(raw_bytes),
        )
        self.assertEqual(resp_raw.json(), {"ok": True, "items": ["a", "b"]})

        # Compressed stream expanding past MAX_RESPONSE_BYTES must raise immediately
        bomb_comp = zlib.compressobj(9, zlib.DEFLATED, 16 + zlib.MAX_WBITS)
        bomb_bytes = bomb_comp.compress(b"A" * (ls.MAX_RESPONSE_BYTES + 4096)) + bomb_comp.flush()
        self.assertLess(len(bomb_bytes), 50000)
        resp_bomb = ls.HttpResponse(
            200,
            headers={"Content-Encoding": "gzip"},
            raw=io.BytesIO(bomb_bytes),
        )
        with self.assertRaises(ValueError):
            _ = resp_bomb.content


class StateConcurrencyTests(unittest.TestCase):
    def test_clear_error_expected_preserves_newer_error_and_concurrent_writes(self):
        with tempfile.TemporaryDirectory() as td:
            old_xdg = os.environ.get("XDG_DATA_HOME")
            os.environ["XDG_DATA_HOME"] = td
            try:
                seed = ls.default_state()
                seed["lastError"] = "seattle: new timeout"
                seed["prefs"]["returnWarnDays"] = 7
                seed["libraries"] = [{"slug": "seattle", "name": "SPL", "shortName": "SPL", "enabled": True}]
                ls.commit_state_update(lambda fresh: fresh.update(seed))
                rev_before = ls.load_state()["stateRevision"]

                # Non-matching --expected must be a no-op and leave newer error + revision intact
                with patch("sys.stdout", new_callable=io.StringIO) as out_noop:
                    rc = ls.main(["clear-error", "--expected=seattle: old error"])
                self.assertEqual(rc, 0)
                st_after_noop = ls.load_state()
                self.assertEqual(st_after_noop["lastError"], "seattle: new timeout")
                self.assertEqual(st_after_noop["prefs"]["returnWarnDays"], 7)
                self.assertEqual(st_after_noop["stateRevision"], rev_before)
                self.assertEqual(json.loads(out_noop.getvalue())["lastError"], "seattle: new timeout")

                # Matching --expected clears only lastError and preserves concurrent prefs/libraries
                with patch("sys.stdout", new_callable=io.StringIO) as out_clr:
                    rc2 = ls.main(["clear-error", "--expected=seattle: new timeout"])
                self.assertEqual(rc2, 0)
                st_after_clr = ls.load_state()
                self.assertEqual(st_after_clr["lastError"], "")
                self.assertEqual(st_after_clr["prefs"]["returnWarnDays"], 7)
                self.assertEqual(len(st_after_clr["libraries"]), 1)
                self.assertEqual(st_after_clr["stateRevision"], rev_before + 1)
                self.assertEqual(json.loads(out_clr.getvalue())["stateRevision"], rev_before + 1)
            finally:
                if old_xdg is None:
                    os.environ.pop("XDG_DATA_HOME", None)
                else:
                    os.environ["XDG_DATA_HOME"] = old_xdg

    def test_overlapping_cmd_sync_preserves_concurrent_prefs_and_library_changes(self):
        with tempfile.TemporaryDirectory() as td:
            old_xdg = os.environ.get("XDG_DATA_HOME")
            os.environ["XDG_DATA_HOME"] = td
            try:
                seed = ls.default_state()
                seed["libraries"] = [
                    {"slug": "seattle", "name": "SPL", "shortName": "SPL", "enabled": True},
                    {"slug": "tpl", "name": "TPL", "shortName": "TPL", "enabled": True},
                ]
                seed["loans"] = [
                    {"id": "tpl:c1", "library": "tpl", "title": "Old TPL Loan", "dueDate": "2026-12-30"}
                ]
                seed["prefs"]["returnWarnDays"] = 3
                ls.save_state(seed)
                stale_state = ls.load_state()

                class RacingBC:
                    def login(self, slug, user, pin):
                        return object(), "ACC1"

                    def fetch_checkouts(self, sess, slug, lib_name, acc_id):
                        if slug == "seattle":
                            # Simulate concurrent update-prefs, add-library, and remove-library mid-sync
                            def concurrent_write(fresh: dict) -> None:
                                fresh["prefs"]["returnWarnDays"] = 9
                                fresh["libraries"] = [
                                    l for l in fresh["libraries"] if l["slug"] != "tpl"
                                ] + [{"slug": "sfpl", "name": "SFPL", "shortName": "SFPL", "enabled": True}]
                                fresh["loans"] = [
                                    l for l in fresh["loans"] if l["library"] != "tpl"
                                ] + [{"id": "sfpl:c1", "library": "sfpl", "title": "New SFPL Loan", "dueDate": "2026-12-31"}]

                            ls.commit_state_update(concurrent_write)
                        return [{"id": f"{slug}:c2", "library": slug, "title": f"{slug} Loan", "dueDate": "2026-12-31"}]

                    def fetch_holds(self, sess, slug, lib_name, acc_id):
                        return []

                with patch.object(ls.KeyringStore, "_backend_get", return_value=json.dumps({"username": "u", "pin": "p"})):
                    out = ls.cmd_sync(stale_state, bc_client=RacingBC())

                final = ls.load_state()
                self.assertEqual(final["prefs"]["returnWarnDays"], 9)
                self.assertEqual(sorted(l["slug"] for l in final["libraries"]), ["seattle", "sfpl"])
                loan_libs = sorted(l["library"] for l in final["loans"])
                self.assertEqual(loan_libs, ["seattle", "sfpl"])
                self.assertNotIn("tpl", loan_libs)
                self.assertGreater(out["stateRevision"], 1)
            finally:
                if old_xdg is None:
                    os.environ.pop("XDG_DATA_HOME", None)
                else:
                    os.environ["XDG_DATA_HOME"] = old_xdg

    def test_overlapping_cmd_check_list_preserves_concurrent_prefs(self):
        with tempfile.TemporaryDirectory() as td:
            old_xdg = os.environ.get("XDG_DATA_HOME")
            os.environ["XDG_DATA_HOME"] = td
            try:
                seed = ls.default_state()
                seed["libraries"] = [{"slug": "seattle", "name": "SPL", "shortName": "SPL", "enabled": True}]
                seed["goodreadsBooks"] = [
                    {"id": "gr:1", "title": "Antifragile", "shelf": "to-read", "searchQuery": "Antifragile"}
                ]
                seed["prefs"]["pickupWarnDays"] = 2
                ls.save_state(seed)
                stale_state = ls.load_state()

                class RacingSearchBC:
                    def search_catalog(self, lib, query, limit=3):
                        ls.commit_state_update(lambda fresh: fresh["prefs"].__setitem__("pickupWarnDays", 6))
                        return [{
                            "source": "bibliocommons",
                            "library": "seattle",
                            "libraryName": "SPL",
                            "metadataId": "S30C1",
                            "title": "Antifragile",
                            "author": "Nassim Taleb",
                            "format": "BK",
                            "materialType": "PHYSICAL",
                            "available": True,
                            "availableCopies": 1,
                            "totalCopies": 2,
                            "heldCopies": 0,
                            "estimatedWaitDays": 0,
                            "url": "https://seattle.bibliocommons.com/v2/record/S30C1",
                        }]

                class EmptyOD:
                    def search_media(self, lib, query, limit=2):
                        return []

                with patch.object(ls.KeyringStore, "_backend_get", return_value=None):
                    ls.cmd_check_list(stale_state, max_books=5, bc_client=RacingSearchBC(), od_client=EmptyOD())

                final = ls.load_state()
                self.assertEqual(final["prefs"]["pickupWarnDays"], 6)
                self.assertTrue(final["bookAvailability"]["gr:1"]["availableNow"])
            finally:
                if old_xdg is None:
                    os.environ.pop("XDG_DATA_HOME", None)
                else:
                    os.environ["XDG_DATA_HOME"] = old_xdg

    def test_concurrent_commit_state_update_threads_lose_zero_updates(self):
        from concurrent.futures import ThreadPoolExecutor

        with tempfile.TemporaryDirectory() as td:
            old_xdg = os.environ.get("XDG_DATA_HOME")
            os.environ["XDG_DATA_HOME"] = td
            try:
                ls.commit_state_update(lambda fresh: None)

                def add_topic(i: int) -> None:
                    ls.commit_state_update(
                        lambda fresh: fresh.setdefault("researchTopics", []).append(f"Topic {i}")
                    )

                with ThreadPoolExecutor(max_workers=8) as pool:
                    list(pool.map(add_topic, range(24)))

                final = ls.load_state()
                self.assertEqual(len(final["researchTopics"]), 24)
                self.assertEqual(set(final["researchTopics"]), {f"Topic {i}" for i in range(24)})
                self.assertEqual(final["stateRevision"], 25)
            finally:
                if old_xdg is None:
                    os.environ.pop("XDG_DATA_HOME", None)
                else:
                    os.environ["XDG_DATA_HOME"] = old_xdg

    def test_sync_discards_previous_patron_data_when_account_reconnected_mid_sync(self):
        with tempfile.TemporaryDirectory() as td:
            old_xdg = os.environ.get("XDG_DATA_HOME")
            os.environ["XDG_DATA_HOME"] = td
            store: dict[tuple[str, str], str] = {}

            def fake_get(service: str, account: str) -> str | None:
                return store.get((service, account))

            def fake_set(service: str, account: str, payload: str) -> None:
                store[(service, account)] = payload

            try:
                seed = ls.default_state()
                seed["libraries"] = [
                    {
                        "slug": "seattle",
                        "provider": "bibliocommons",
                        "name": "SPL",
                        "shortName": "SPL",
                        "defaultBranch": "CEN",
                        "branches": [{"id": "CEN", "name": "Central"}],
                        "accountGeneration": "gen-a",
                        "enabled": True,
                    }
                ]
                ls.save_state(seed)
                with (
                    patch.object(ls.KeyringStore, "_backend_get", side_effect=fake_get),
                    patch.object(ls.KeyringStore, "_backend_set", side_effect=fake_set),
                ):
                    ls.KeyringStore.set_credentials("seattle", "patron-a-card", "1111")
                    stale_state = ls.load_state()
                    reconnected = False

                    class PatronBBC:
                        def login(self, slug, user, pin):
                            return object(), "ACC-B"

                        def fetch_checkouts(self, sess, slug, lib_name, acc_id):
                            return [{"id": "seattle:b1", "library": "seattle", "title": "Patron B Loan", "dueDate": "2026-12-31"}]

                        def fetch_holds(self, sess, slug, lib_name, acc_id):
                            return [{"id": "seattle:bh1", "holdId": "bh1", "library": "seattle", "title": "Patron B Hold", "status": "READY_FOR_PICKUP", "expiryDate": "2026-12-30"}]

                    class PatronABC:
                        def login(self, slug, user, pin):
                            return object(), "ACC-A"

                        def fetch_checkouts(self, sess, slug, lib_name, acc_id):
                            nonlocal reconnected
                            if not reconnected:
                                reconnected = True
                                payload = json.dumps({"library": "seattle", "username": "patron-b-card", "pin": "2222", "branch": "CEN"})
                                with (
                                    patch.object(ls, "BiblioCommonsClient", return_value=PatronBBC()),
                                    patch("sys.stdin", io.StringIO(payload)),
                                    patch("sys.stdout", new_callable=io.StringIO),
                                    patch.object(ls, "dispatch_notifications", return_value=0),
                                ):
                                    rc = ls.main(["save-account"])
                                assert rc == 0
                            return [{"id": "seattle:a1", "library": "seattle", "title": "Patron A Private Loan", "dueDate": "2026-12-28"}]

                        def fetch_holds(self, sess, slug, lib_name, acc_id):
                            return [{"id": "seattle:ah1", "holdId": "ah1", "library": "seattle", "title": "Patron A Private Hold", "status": "READY_FOR_PICKUP", "expiryDate": "2026-12-29"}]

                    out = ls.cmd_sync(stale_state, bc_client=PatronABC())

                final = ls.load_state()
                self.assertEqual([l["title"] for l in final["loans"]], ["Patron B Loan"])
                self.assertEqual([h["title"] for h in final["holds"]], ["Patron B Hold"])
                self.assertEqual([l["title"] for l in out["loans"]], ["Patron B Loan"])
                self.assertEqual([h["title"] for h in out["holds"]], ["Patron B Hold"])
                self.assertNotEqual(final["libraries"][0]["accountGeneration"], "gen-a")
                self.assertTrue(final["libraries"][0]["accountGeneration"])
                self.assertNotIn("accountGeneration", out["libraries"][0])
                raw_state = ls.state_file_path().read_text(encoding="utf-8")
                self.assertNotIn("patron-a-card", raw_state)
                self.assertNotIn("patron-b-card", raw_state)
                self.assertNotIn("Patron A Private", raw_state)
            finally:
                if old_xdg is None:
                    os.environ.pop("XDG_DATA_HOME", None)
                else:
                    os.environ["XDG_DATA_HOME"] = old_xdg

    def test_sync_discards_previous_patron_when_keyring_replaced_without_generation_change(self):
        with tempfile.TemporaryDirectory() as td:
            old_xdg = os.environ.get("XDG_DATA_HOME")
            os.environ["XDG_DATA_HOME"] = td
            store: dict[tuple[str, str], str] = {}

            def fake_get(service: str, account: str) -> str | None:
                return store.get((service, account))

            def fake_set(service: str, account: str, payload: str) -> None:
                store[(service, account)] = payload

            try:
                seed = ls.default_state()
                seed["libraries"] = [
                    {"slug": "seattle", "provider": "bibliocommons", "name": "SPL", "shortName": "SPL", "enabled": True}
                ]
                seed["loans"] = [{"id": "seattle:keep", "library": "seattle", "title": "Current Patron Loan", "dueDate": "2026-12-31"}]
                ls.save_state(seed)
                rev_before = ls.load_state()["stateRevision"]

                with (
                    patch.object(ls.KeyringStore, "_backend_get", side_effect=fake_get),
                    patch.object(ls.KeyringStore, "_backend_set", side_effect=fake_set),
                ):
                    ls.KeyringStore.set_credentials("seattle", "patron-a", "1111")
                    stale_state = ls.load_state()

                    class LegacyRaceBC:
                        def login(self, slug, user, pin):
                            return object(), "ACC-A"

                        def fetch_checkouts(self, sess, slug, lib_name, acc_id):
                            ls.KeyringStore.set_credentials("seattle", "patron-b", "2222")
                            return [{"id": "seattle:stale", "library": "seattle", "title": "Stale Patron A Loan", "dueDate": "2026-12-28"}]

                        def fetch_holds(self, sess, slug, lib_name, acc_id):
                            return []

                    out = ls.cmd_sync(stale_state, bc_client=LegacyRaceBC())

                final = ls.load_state()
                self.assertEqual([l["title"] for l in final["loans"]], ["Current Patron Loan"])
                self.assertEqual(final["stateRevision"], rev_before)
                self.assertEqual([l["title"] for l in out["loans"]], ["Current Patron Loan"])
            finally:
                if old_xdg is None:
                    os.environ.pop("XDG_DATA_HOME", None)
                else:
                    os.environ["XDG_DATA_HOME"] = old_xdg

    def test_scoped_hold_mutation_discards_stale_data_if_account_reconnected_mid_action(self):
        with tempfile.TemporaryDirectory() as td:
            old_xdg = os.environ.get("XDG_DATA_HOME")
            os.environ["XDG_DATA_HOME"] = td
            store: dict[tuple[str, str], str] = {}

            def fake_get(service: str, account: str) -> str | None:
                return store.get((service, account))

            def fake_set(service: str, account: str, payload: str) -> None:
                store[(service, account)] = payload

            try:
                seed = ls.default_state()
                seed["lastError"] = "seattle: patron b error"
                seed["libraries"] = [
                    {
                        "slug": "seattle",
                        "provider": "bibliocommons",
                        "name": "SPL",
                        "shortName": "SPL",
                        "defaultBranch": "CEN",
                        "accountGeneration": "gen-a",
                        "enabled": True,
                    }
                ]
                seed["holds"] = [
                    {"id": "seattle:b-hold", "holdId": "bh1", "library": "seattle", "title": "Patron B Hold", "status": "NOT_YET_AVAILABLE", "holdsPosition": 2}
                ]
                ls.save_state(seed)
                with (
                    patch.object(ls.KeyringStore, "_backend_get", side_effect=fake_get),
                    patch.object(ls.KeyringStore, "_backend_set", side_effect=fake_set),
                ):
                    ls.KeyringStore.set_credentials("seattle", "patron-a", "1111")

                    class HoldRaceBC:
                        def login(self, slug, user, pin):
                            return object(), "ACC-A"

                        def place_hold(self, sess, slug, acc_id, metadata_id, material_type="PHYSICAL", branch_id=""):
                            return {"ok": True, "position": 1}

                        def fetch_holds(self, sess, slug, lib_name, acc_id):
                            def reconnect(fresh: dict) -> None:
                                ls.KeyringStore.set_credentials("seattle", "patron-b", "2222")
                                fresh["libraries"][0]["accountGeneration"] = "gen-b"
                            ls.commit_state_update(reconnect)
                            return [{"id": "seattle:a-hold", "holdId": "ah1", "library": "seattle", "title": "Patron A Hold", "status": "NOT_YET_AVAILABLE", "holdsPosition": 1}]

                    with (
                        patch.object(ls, "BiblioCommonsClient", return_value=HoldRaceBC()),
                        patch("sys.stdout", new_callable=io.StringIO) as out_buf,
                    ):
                        rc = ls.main(["place-hold", "--library=seattle", "--metadata-id=S30C1", "--material-type=PHYSICAL"])
                self.assertEqual(rc, 0)
                final = ls.load_state()
                self.assertEqual([h["title"] for h in final["holds"]], ["Patron B Hold"])
                self.assertEqual(final["lastError"], "seattle: patron b error")
                self.assertEqual([h["title"] for h in json.loads(out_buf.getvalue())["holds"]], ["Patron B Hold"])
            finally:
                if old_xdg is None:
                    os.environ.pop("XDG_DATA_HOME", None)
                else:
                    os.environ["XDG_DATA_HOME"] = old_xdg

    def test_keyring_delete_surfaces_secret_tool_and_python_keyring_errors_without_leaking_secrets(self):
        import types

        # 1. secret-tool clear non-zero with stderr raises RuntimeError
        def clear_err(cmd, **kwargs):
            return types.SimpleNamespace(returncode=1, stdout="", stderr="keyring locked")

        with (
            patch("shutil.which", return_value="/usr/bin/secret-tool"),
            patch("subprocess.run", side_effect=clear_err),
            self.assertRaises(RuntimeError) as err1,
        ):
            ls.KeyringStore.delete_credentials("metro")
        self.assertIn("keyring locked", str(err1.exception))

        # 2. secret-tool clear raising OSError / TimeoutExpired raises RuntimeError
        for raised in (OSError("spawn failed"), ls.subprocess.TimeoutExpired(["secret-tool"], 5)):
            with (
                patch("shutil.which", return_value="/usr/bin/secret-tool"),
                patch("subprocess.run", side_effect=raised),
                self.assertRaises(RuntimeError),
            ):
                ls.KeyringStore.delete_credentials("metro")

        # 3. secret-tool clear rc=1 empty stderr + lookup rc=0 still present -> raises without leaking secret
        secret_payload = json.dumps({"username": "CARD-999", "pin": "TOPSECRET88"})

        def clear_missing_but_lookup_finds(cmd, **kwargs):
            if "clear" in cmd:
                return types.SimpleNamespace(returncode=1, stdout="", stderr="")
            return types.SimpleNamespace(returncode=0, stdout=secret_payload, stderr="")

        with (
            patch("shutil.which", return_value="/usr/bin/secret-tool"),
            patch("subprocess.run", side_effect=clear_missing_but_lookup_finds),
            self.assertRaises(RuntimeError) as err3,
        ):
            ls.KeyringStore.delete_credentials("metro")
        self.assertIn("still present", str(err3.exception))
        self.assertNotIn("TOPSECRET88", str(err3.exception))
        self.assertNotIn("CARD-999", str(err3.exception))

        # 4. secret-tool clear rc=1 empty stderr + lookup rc=1 empty stdout/stderr -> succeeds cleanly
        def clear_absent_verified(cmd, **kwargs):
            return types.SimpleNamespace(returncode=1, stdout="", stderr="")

        with (
            patch("shutil.which", return_value="/usr/bin/secret-tool"),
            patch("subprocess.run", side_effect=clear_absent_verified),
        ):
            ls.KeyringStore.delete_credentials("metro")

        # 5. python-keyring fallback cases
        class FakeDeleteErr(Exception):
            pass

        class FakeKeyringErr(Exception):
            pass

        def make_fake_keyring(delete_fn, get_fn):
            mod = types.ModuleType("keyring")
            mod.errors = types.SimpleNamespace(PasswordDeleteError=FakeDeleteErr)
            mod.delete_password = delete_fn
            mod.get_password = get_fn
            return mod

        # 5a. generic KeyringError raises RuntimeError
        kr_fail = make_fake_keyring(
            lambda s, a: (_ for _ in ()).throw(FakeKeyringErr("bus denied")),
            lambda s, a: None,
        )
        with (
            patch("shutil.which", return_value=None),
            patch.dict(sys.modules, {"keyring": kr_fail}),
            self.assertRaises(RuntimeError) as err5a,
        ):
            ls.KeyringStore.delete_credentials("metro")
        self.assertIn("bus denied", str(err5a.exception))

        # 5b. PasswordDeleteError when entry still exists raises without leaking secret
        kr_still = make_fake_keyring(
            lambda s, a: (_ for _ in ()).throw(FakeDeleteErr("locked")),
            lambda s, a: secret_payload,
        )
        with (
            patch("shutil.which", return_value=None),
            patch.dict(sys.modules, {"keyring": kr_still}),
            self.assertRaises(RuntimeError) as err5b,
        ):
            ls.KeyringStore.delete_credentials("metro")
        self.assertIn("still present", str(err5b.exception))
        self.assertNotIn("TOPSECRET88", str(err5b.exception))
        self.assertNotIn("CARD-999", str(err5b.exception))

        # 5c. PasswordDeleteError when entry is genuinely absent succeeds
        kr_absent = make_fake_keyring(
            lambda s, a: (_ for _ in ()).throw(FakeDeleteErr("not found")),
            lambda s, a: None,
        )
        with (
            patch("shutil.which", return_value=None),
            patch.dict(sys.modules, {"keyring": kr_absent}),
        ):
            ls.KeyringStore.delete_credentials("metro")

        # 5d. Neither secret-tool nor keyring available raises KeyringUnavailableError
        real_import = __import__

        def block_keyring(name, *args, **kwargs):
            if name == "keyring":
                raise ImportError("No module named 'keyring'")
            return real_import(name, *args, **kwargs)

        with (
            patch("shutil.which", return_value=None),
            patch("builtins.__import__", side_effect=block_keyring),
            self.assertRaises(ls.KeyringUnavailableError),
        ):
            ls.KeyringStore.delete_credentials("metro")

    def test_legacy_account_disconnect_with_failed_keyring_delete_blocks_sync_and_actions(self):
        with tempfile.TemporaryDirectory() as td:
            old_xdg = os.environ.get("XDG_DATA_HOME")
            os.environ["XDG_DATA_HOME"] = td
            store: dict[tuple[str, str], str] = {}

            def fake_get(service: str, account: str) -> str | None:
                return store.get((service, account))

            def fake_set(service: str, account: str, payload: str) -> None:
                store[(service, account)] = payload

            def fail_delete(service: str, account: str) -> None:
                raise RuntimeError("keyring locked")

            try:
                # Legacy library entry: neither accountGeneration nor accountState set
                seed = ls.default_state()
                seed["lastError"] = "seattle: old error"
                seed["libraries"] = [
                    {
                        "slug": "seattle",
                        "provider": "bibliocommons",
                        "name": "SPL",
                        "shortName": "SPL",
                        "defaultBranch": "CEN",
                        "enabled": True,
                    }
                ]
                seed["loans"] = [
                    {"id": "seattle:c0", "checkoutId": "c0", "library": "seattle", "title": "Old Loan", "dueDate": date.today().isoformat(), "canRenew": True}
                ]
                seed["holds"] = [
                    {"id": "seattle:h0", "holdId": "h0", "library": "seattle", "title": "Old Hold", "status": "READY_FOR_PICKUP", "expiryDate": date.today().isoformat()}
                ]
                ls.save_state(seed)

                with (
                    patch.object(ls.KeyringStore, "_backend_get", side_effect=fake_get),
                    patch.object(ls.KeyringStore, "_backend_set", side_effect=fake_set),
                    patch.object(ls.KeyringStore, "_backend_delete", side_effect=fail_delete),
                ):
                    ls.KeyringStore.set_credentials("seattle", "legacy-card", "1111")
                    stale_state = ls.load_state()
                    rev_before = stale_state["stateRevision"]
                    disconnect_payload: dict = {}

                    class InFlightBC:
                        def __init__(self) -> None:
                            self.login_calls = 0

                        def login(self, slug, user, pin):
                            self.login_calls += 1
                            return object(), "ACC-LEGACY"

                        def fetch_checkouts(self, sess, slug, lib_name, acc_id):
                            with patch("sys.stdout", new_callable=io.StringIO) as out_rm:
                                rc_rm = ls.main(["remove-account", "--library=seattle"])
                            assert rc_rm == 1
                            disconnect_payload.update(json.loads(out_rm.getvalue()))
                            return [{"id": "seattle:a1", "library": "seattle", "title": "Leaked Loan", "dueDate": "2026-12-31"}]

                        def fetch_holds(self, sess, slug, lib_name, acc_id):
                            return [{"id": "seattle:ah1", "holdId": "ah1", "library": "seattle", "title": "Leaked Hold", "status": "READY_FOR_PICKUP", "expiryDate": "2026-12-30"}]

                    bc_inflight = InFlightBC()
                    # In-flight sync finishes after failed disconnect; must discard Patron A data
                    out_inflight = ls.cmd_sync(stale_state, bc_client=bc_inflight)

                    self.assertFalse(disconnect_payload["ok"])
                    self.assertFalse(disconnect_payload["actionOk"])
                    self.assertIn("keyring locked", disconnect_payload["error"])
                    self.assertIn("keyring locked", disconnect_payload["actionMessage"])
                    self.assertFalse(disconnect_payload["libraries"][0]["connected"])
                    self.assertEqual(disconnect_payload["loans"], [])
                    self.assertEqual(disconnect_payload["holds"], [])

                    # Disk state persisted disconnected tombstone, fresh non-empty generation, and failure flag
                    disk = ls.load_state()
                    lib_disk = disk["libraries"][0]
                    self.assertEqual(lib_disk["accountState"], "disconnected")
                    self.assertTrue(lib_disk["accountGeneration"])
                    self.assertTrue(lib_disk["keyringDeleteFailed"])
                    self.assertEqual(disk["loans"], [])
                    self.assertEqual(disk["holds"], [])
                    self.assertEqual(disk["lastError"], "")
                    self.assertGreater(disk["stateRevision"], rev_before)
                    self.assertEqual(out_inflight["loans"], [])
                    self.assertEqual(out_inflight["holds"], [])

                    # Subsequent sync must skip disconnected library even though stale creds remain in keyring
                    class BombBC:
                        def login(self, slug, user, pin):
                            raise AssertionError("Must not sync disconnected library")

                    out_next = ls.cmd_sync(ls.load_state(), bc_client=BombBC())
                    self.assertEqual(out_next["loans"], [])
                    self.assertEqual(out_next["holds"], [])
                    self.assertFalse(out_next["libraries"][0]["connected"])

                    # Status hides internal lifecycle fields and reports disconnected
                    with patch("sys.stdout", new_callable=io.StringIO) as out_status:
                        rc_st = ls.main(["status"])
                    self.assertEqual(rc_st, 0)
                    st_pub = json.loads(out_status.getvalue())
                    self.assertFalse(st_pub["libraries"][0]["connected"])
                    self.assertEqual(st_pub["summary"]["connectedCount"], 0)
                    self.assertEqual(st_pub["loans"], [])
                    self.assertEqual(st_pub["holds"], [])
                    for hidden in ("accountState", "accountGeneration", "keyringDeleteFailed"):
                        self.assertNotIn(hidden, st_pub["libraries"][0])

                    # Scoped actions refuse to use disconnected library despite stale keyring entry
                    for argv in (
                        ["place-hold", "--library=seattle", "--metadata-id=S30C1", "--material-type=PHYSICAL"],
                        ["renew", "--library=seattle", "--checkout-id=c0"],
                    ):
                        with (
                            patch.object(ls, "BiblioCommonsClient", return_value=BombBC()),
                            patch("sys.stdout", new_callable=io.StringIO) as out_act,
                        ):
                            rc_act = ls.main(argv)
                        self.assertEqual(rc_act, 1)
                        self.assertIn("Accounts", json.loads(out_act.getvalue())["error"])

                    # renew-all skips disconnected library even if a loan row exists
                    st_with_loan = ls.load_state()
                    st_with_loan["loans"] = [
                        {"id": "seattle:c0", "checkoutId": "c0", "library": "seattle", "title": "Stale", "dueDate": date.today().isoformat(), "canRenew": True}
                    ]
                    ls.save_state(st_with_loan)
                    with (
                        patch.object(ls, "BiblioCommonsClient", return_value=BombBC()),
                        patch("sys.stdout", new_callable=io.StringIO) as out_ra,
                    ):
                        rc_ra = ls.main(["renew-all"])
                    self.assertEqual(rc_ra, 0)
                    self.assertIn("Renewed 0 item(s)", json.loads(out_ra.getvalue())["actionMessage"])

                    # Reconnecting cleanly restores connected state and clears keyringDeleteFailed
                    class ReconnectBC:
                        def login(self, slug, user, pin):
                            return object(), "ACC-NEW"

                        def fetch_checkouts(self, sess, slug, lib_name, acc_id):
                            return [{"id": "seattle:new1", "library": "seattle", "title": "New Loan", "dueDate": "2026-12-31"}]

                        def fetch_holds(self, sess, slug, lib_name, acc_id):
                            return []

                        def discover_library(self, slug):
                            return None

                    old_gen = disk["libraries"][0]["accountGeneration"]
                    save_payload = json.dumps({"library": "seattle", "username": "new-card", "pin": "2222", "branch": "CEN"})
                    with (
                        patch.object(ls, "BiblioCommonsClient", return_value=ReconnectBC()),
                        patch("sys.stdin", io.StringIO(save_payload)),
                        patch("sys.stdout", new_callable=io.StringIO) as out_save,
                        patch.object(ls, "dispatch_notifications", return_value=0),
                    ):
                        rc_save = ls.main(["save-account"])
                    self.assertEqual(rc_save, 0)
                    saved_pub = json.loads(out_save.getvalue())
                    self.assertTrue(saved_pub["libraries"][0]["connected"])
                    self.assertEqual([l["title"] for l in saved_pub["loans"]], ["New Loan"])
                    saved_disk = ls.load_state()["libraries"][0]
                    self.assertEqual(saved_disk["accountState"], "connected")
                    self.assertNotEqual(saved_disk["accountGeneration"], old_gen)
                    self.assertNotIn("keyringDeleteFailed", saved_disk)
            finally:
                if old_xdg is None:
                    os.environ.pop("XDG_DATA_HOME", None)
                else:
                    os.environ["XDG_DATA_HOME"] = old_xdg

    def test_remove_library_failed_delete_prevents_stale_creds_on_readd(self):
        with tempfile.TemporaryDirectory() as td:
            old_xdg = os.environ.get("XDG_DATA_HOME")
            os.environ["XDG_DATA_HOME"] = td
            store: dict[tuple[str, str], str] = {}

            def fake_get(service: str, account: str) -> str | None:
                return store.get((service, account))

            def fake_set(service: str, account: str, payload: str) -> None:
                store[(service, account)] = payload

            def fail_delete(service: str, account: str) -> None:
                raise RuntimeError("delete failed")

            class MockBC:
                def discover_library(self, slug):
                    return {
                        "slug": slug,
                        "name": "Seattle Public Library",
                        "shortName": "SPL",
                        "overdriveKey": "seattle",
                        "branches": [{"id": "CEN", "name": "Central"}],
                    }

                def fetch_locations(self, slug, branches):
                    return branches

                def login(self, slug, user, pin):
                    raise AssertionError("Re-added library must not auto-sync stale credentials")

            try:
                seed = ls.default_state()
                seed["libraries"] = [
                    {
                        "slug": "seattle",
                        "provider": "bibliocommons",
                        "name": "SPL",
                        "shortName": "SPL",
                        "defaultBranch": "CEN",
                        "enabled": True,
                    }
                ]
                seed["loans"] = [
                    {"id": "seattle:old", "library": "seattle", "title": "Old Patron Loan", "dueDate": "2026-12-31"}
                ]
                ls.save_state(seed)

                with (
                    patch.object(ls.KeyringStore, "_backend_get", side_effect=fake_get),
                    patch.object(ls.KeyringStore, "_backend_set", side_effect=fake_set),
                    patch.object(ls.KeyringStore, "_backend_delete", side_effect=fail_delete),
                    patch.object(ls, "BiblioCommonsClient", return_value=MockBC()),
                ):
                    ls.KeyringStore.set_credentials("seattle", "old-card", "1111")
                    with patch("sys.stdout", new_callable=io.StringIO) as out_rm:
                        rc_rm = ls.main(["remove-library", "--library=seattle"])
                    self.assertEqual(rc_rm, 1)
                    rm_pub = json.loads(out_rm.getvalue())
                    self.assertFalse(rm_pub["ok"])
                    self.assertFalse(rm_pub["actionOk"])
                    self.assertIn("delete failed", rm_pub["error"])
                    self.assertEqual(rm_pub["libraries"], [])
                    self.assertEqual(rm_pub["loans"], [])

                    with patch("sys.stdout", new_callable=io.StringIO) as out_add:
                        rc_add = ls.main(["add-library", "--slug=seattle"])
                    self.assertEqual(rc_add, 0)
                    add_pub = json.loads(out_add.getvalue())
                    self.assertFalse(add_pub["libraries"][0]["connected"])
                    add_disk = ls.load_state()["libraries"][0]
                    self.assertEqual(add_disk["accountState"], "disconnected")
                    self.assertTrue(add_disk["accountGeneration"])

                    sync_out = ls.cmd_sync(ls.load_state(), bc_client=MockBC())
                    self.assertEqual(sync_out["loans"], [])
                    self.assertFalse(sync_out["libraries"][0]["connected"])
            finally:
                if old_xdg is None:
                    os.environ.pop("XDG_DATA_HOME", None)
                else:
                    os.environ["XDG_DATA_HOME"] = old_xdg

    def test_remove_clean_disconnected_library_ignores_missing_keyring_backend(self):
        with tempfile.TemporaryDirectory() as td:
            old_xdg = os.environ.get("XDG_DATA_HOME")
            os.environ["XDG_DATA_HOME"] = td
            try:
                seed = ls.default_state()
                seed["libraries"] = [
                    {
                        "slug": "seattle",
                        "provider": "bibliocommons",
                        "name": "SPL",
                        "shortName": "SPL",
                        "accountState": "disconnected",
                        "accountGeneration": "gen-disc",
                        "enabled": True,
                    }
                ]
                ls.save_state(seed)
                with (
                    patch.object(ls.KeyringStore, "_backend_delete", side_effect=ls.KeyringUnavailableError("no keyring")),
                    patch("sys.stdout", new_callable=io.StringIO) as out_rm,
                ):
                    rc = ls.main(["remove-library", "--library=seattle"])
                self.assertEqual(rc, 0)
                rm_pub = json.loads(out_rm.getvalue())
                self.assertTrue(rm_pub["ok"])
                self.assertTrue(rm_pub["actionOk"])
                self.assertEqual(rm_pub["libraries"], [])
            finally:
                if old_xdg is None:
                    os.environ.pop("XDG_DATA_HOME", None)
                else:
                    os.environ["XDG_DATA_HOME"] = old_xdg

    def test_send_notification_returns_false_on_timeout(self):
        with patch("subprocess.run", side_effect=ls.subprocess.TimeoutExpired(["omarchy-notification-send"], 5)):
            self.assertFalse(ls._send_notification("Due today", "Book A", "critical"))


if __name__ == "__main__":
    unittest.main()
