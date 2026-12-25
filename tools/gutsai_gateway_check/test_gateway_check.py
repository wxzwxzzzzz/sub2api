"""No running gateway, database, HTTP listener or credentials required."""

from dataclasses import replace
import unittest

if __package__:
    from . import gateway_check as check
else:
    import gateway_check as check


class RouteTests(unittest.TestCase):
    def test_current_public_post_registrations(self):
        result = check.self_check(check.ROUTES.read_text(encoding="utf-8"))
        self.assertEqual(result["synthetic_streams"], {"core": 3, "direct": 2})
        self.assertFalse(result["end_to_end_verified"])

    def test_get_only_does_not_satisfy_post(self):
        source = '''api := r.Group("/v1")
        api.GET("/responses", handler)
        api.POST("/chat/completions", handler)
        '''
        with self.assertRaises(check.ContractError):
            check.core_posts(source)

    def test_adapter_path_examples(self):
        for path in (check.RESPONSES, check.CHAT):
            for base, expected in (("", path), ("/v1", "/v1" + path), ("/", "/" + path)):
                with self.subTest(path=path, base=base):
                    self.assertEqual(check.relay_path(base, path), expected)
                    if base:
                        with self.assertRaises(check.ContractError):
                            check.checked_path({path}, base, path)
            query = path + "?fixture=yes"
            self.assertEqual(check.checked_path({path}, "", query), query)
        self.assertEqual(check.relay_path("", "/pg/chat/completions"), check.CHAT)
        self.assertEqual(check.relay_path("", check.CHAT, via_responses=True), check.RESPONSES)
        with self.assertRaises(check.ContractError):
            check.checked_path({check.CHAT}, "", "/v1/v1/chat/completions")


class StreamTests(unittest.TestCase):
    def test_byte_fragments_comments_and_crlf(self):
        for path in (check.RESPONSES, check.CHAT):
            wire = b": heartbeat\r\n\r\n" + check.fixture_stream(path)
            check.verify_stream(path, (wire[i:i + 1] for i in range(len(wire))))

    def test_wrong_format_missing_duplicate_or_failed_tail(self):
        chat = check.fixture_stream(check.CHAT)
        responses = check.fixture_stream(check.RESPONSES)
        for path, wire in (
            (check.CHAT, responses), (check.RESPONSES, chat),
            (check.CHAT, chat.split(b"data: [DONE]")[0]),
            (check.RESPONSES, responses.split(b"event: response.completed")[0]),
            (check.RESPONSES, responses.replace(b'"completed"', b'"failed"')),
            (check.RESPONSES, responses + responses),
            (check.CHAT, b"data: [DONE]\n\n"),
            (check.CHAT, chat.replace(b'"stop"', b'"length"')),
            (check.CHAT, chat + b"data: [DONE]\n\n"),
            (check.CHAT, chat.replace(b"fixture", b"")),
        ):
            with self.subTest(path=path, size=len(wire)), self.assertRaises(ValueError):
                check.verify_stream(path, [wire])

    def test_fragment_and_total_size_limits(self):
        for chunks in ([b":"] * 513, [b" " * 16385]):
            with self.assertRaises(check.ContractError):
                check.verify_stream(check.RESPONSES, chunks)


class EntryTests(unittest.TestCase):
    def setUp(self):
        self.entry = check.SyntheticEntry({check.CHAT, check.RESPONSES})
        self.scope = check.Scope("client-a", "pool-a", "shared-subject", "same-session")

    def test_completion_only_binds_once_and_scope_is_required(self):
        hop = self.entry.begin("core", check.RESPONSES, self.scope)
        with self.assertRaises(check.ContractError):
            self.entry.finish(hop, [], response="example")
        self.assertFalse(self.entry.owners)
        self.entry.finish(hop, [check.fixture_stream(check.RESPONSES)], response="example")
        for change in ({"client": "other"}, {"group": "other"},
                       {"core_user": "other"}, {"session": "other"}):
            with self.subTest(change=change), self.assertRaises(check.ContractError):
                self.entry.begin("core", check.RESPONSES, replace(self.scope, **change),
                                 previous="example")
        with self.assertRaises(check.ContractError):
            self.entry.begin("core", check.RESPONSES, self.scope, previous="missing")
        with self.assertRaises(check.ContractError):
            self.entry.finish(hop, [check.fixture_stream(check.RESPONSES)], response="example")
        self.assertEqual(self.entry.core_calls, 1)

    def test_fixed_entry_cutover_and_rollback(self):
        old = self.entry.begin("core", check.CHAT, self.scope)
        self.entry.active = "green"
        new = self.entry.begin("core", check.CHAT, self.scope)
        self.entry.active = "blue"
        again = self.entry.begin("core", check.CHAT, self.scope)
        self.assertEqual([h.version for h in (old, new, again)], ["blue", "green", "blue"])
        self.assertEqual({h.entry for h in (old, new, again)}, {"fixed-entry"})
        for h in (old, new, again):
            self.entry.finish(h, [check.fixture_stream(check.CHAT)])
        self.assertEqual(self.entry.core_calls, 3)

    def test_direct_never_enters_core(self):
        for version in ("blue", "green"):
            self.entry.active = version
            for path in (check.RESPONSES, check.CHAT):
                hop = self.entry.begin("direct", path, self.scope)
                self.assertEqual(hop.entry, "partner")
                self.entry.finish(hop, [check.fixture_stream(path)])
        self.assertEqual((self.entry.core_calls, self.entry.direct_calls), (0, 4))
        self.assertFalse(self.entry.owners)

    def test_invalid_requests_fail_before_dispatch(self):
        for kwargs in ({"stream": False}, {"stream": 1}, {"base_path": "/v1"},
                       {"base_path": "/blue"}, {"previous": "unknown"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(check.ContractError):
                self.entry.begin("core", check.CHAT, self.scope, **kwargs)
        with self.assertRaises(check.ContractError):
            self.entry.begin("unknown", check.CHAT, self.scope)
        self.assertEqual((self.entry.core_calls, self.entry.direct_calls), (0, 0))


if __name__ == "__main__":
    unittest.main()
