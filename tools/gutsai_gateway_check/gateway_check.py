"""Offline route inventory and synthetic stream/ownership contracts."""

from dataclasses import dataclass
import json
from pathlib import Path
import re
import sys


RESPONSES = "/v1/responses"
CHAT = "/v1/chat/completions"
ROUTES = Path(__file__).resolve().parents[2] / "backend/internal/server/routes/gateway.go"


class ContractError(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise ContractError(reason)


def core_posts(source):
    """Inventory literal POST registrations in the checked-out public Go source."""
    group = re.search(r'(?m)^\s*(\w+)\s*:=\s*r\.Group\(\s*"/v1"\s*\)', source)
    require(group, "no literal v1 route group")
    handlers = re.findall(
        rf'(?m)^\s*{re.escape(group[1])}\.POST\(\s*"(/[^"]+)"\s*,',
        source[group.end():],
    )
    paths = {"/v1" + handler for handler in handlers}
    require({RESPONSES, CHAT} <= paths, "required Core POST route missing")
    return paths


def relay_path(base_path, request_uri, *, via_responses=False):
    """Model the path portion only, without a network destination or credentials."""
    path, sep, query = request_uri.partition("?")
    if path == "/pg/chat/completions":
        path = CHAT
    require(path in (RESPONSES, CHAT), "unsupported logical route")
    if via_responses:
        require(path == CHAT, "only Chat supports this conversion")
        return base_path + RESPONSES
    return base_path + path + sep + query


def checked_path(posts, base_path, request_uri, *, via_responses=False):
    result = relay_path(base_path, request_uri, via_responses=via_responses)
    # Deliberately keep malformed prefixes visible. A normalizing URL join
    # could hide double slashes or a duplicated API version.
    require(base_path == "", "fixed entry must have no path suffix")
    require(result.partition("?")[0] in posts, "Core has no matching POST")
    return result


def fixture_stream(path):
    if path == RESPONSES:
        return (
            b'event: response.output_text.delta\ndata: {"type":"response.output_text.delta",'
            b'"delta":"fixture"}\n\nevent: response.completed\ndata: {"type":"response.completed",'
            b'"response":{"status":"completed"}}\n\n'
        )
    require(path == CHAT, "unsupported stream protocol")
    return (
        b'data: {"choices":[{"delta":{"content":"fixture"},"finish_reason":null}]}\r\n\r\n'
        b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\r\n\r\ndata: [DONE]\r\n\r\n'
    )


def verify_stream(path, chunks):
    """Check the two bounded text-only SSE fixtures, including split frames."""
    require(path in (RESPONSES, CHAT), "unsupported stream protocol")
    pending = bytearray()
    seen_bytes = 0
    content = []
    stop = terminal = False
    event = None
    data = []
    for number, chunk in enumerate(chunks):
        require(number < 512 and isinstance(chunk, bytes), "invalid fixture fragment")
        seen_bytes += len(chunk)
        require(seen_bytes <= 16384, "fixture too large")
        pending.extend(chunk)
        while b"\n" in pending:
            end = pending.index(b"\n")
            line = bytes(pending[:end]).removesuffix(b"\r")
            del pending[:end + 1]
            if line.startswith(b":"):
                continue
            if line.startswith(b"event:"):
                event = line[6:].strip().decode("utf-8")
                continue
            if line.startswith(b"data:"):
                data.append(line[5:].lstrip())
                continue
            require(not line, "unknown fixture field")
            if not data:
                event = None
                continue
            require(not terminal, "extra frame after terminal")
            raw = b"\n".join(data)
            data.clear()
            if raw == b"[DONE]":
                require(path == CHAT and stop and event is None, "unexpected chat terminator")
                terminal = True
                continue
            record = json.loads(raw)
            require(isinstance(record, dict) and "error" not in record, "invalid SSE record")
            if path == RESPONSES:
                kind = record.get("type")
                require(event is None or event == kind, "SSE event name mismatch")
                if kind == "response.output_text.delta":
                    text = record.get("delta")
                    require(isinstance(text, str), "invalid text delta")
                    content.append(text)
                else:
                    response = record.get("response")
                    require(kind in ("response.completed", "response.done")
                            and isinstance(response, dict) and response.get("status") == "completed",
                            "unsuccessful Responses terminal")
                    terminal = True
            else:
                choices = record.get("choices")
                require(event is None and isinstance(choices, list) and len(choices) == 1 and not stop,
                        "unexpected Chat chunk")
                choice = choices[0]
                require(isinstance(choice, dict) and isinstance(choice.get("delta"), dict),
                        "missing Chat delta")
                text = choice["delta"].get("content", "")
                require(isinstance(text, str) and choice.get("finish_reason") in (None, "stop"),
                        "unexpected Chat finish reason")
                content.append(text)
                stop = choice.get("finish_reason") == "stop"
            event = None
    require(not pending and not data and event is None and terminal, "incomplete stream")
    require("".join(content) == "fixture", "missing, changed or duplicate output")


@dataclass(frozen=True)
class Scope:
    client: str
    group: str
    core_user: str
    session: str


@dataclass(frozen=True)
class Hop:
    entry: str
    version: str
    path: str
    scope: Scope


class SyntheticEntry:
    """Proposed routing assertions only. No service discovery or remote clients."""

    def __init__(self, posts):
        self.posts = posts
        self.active = "blue"
        self.core_calls = 0
        self.direct_calls = 0
        self.owners = {}

    def begin(self, route, uri, scope, *, previous=None, stream=True, base_path=""):
        require(stream is True, "a streaming request is required")
        require(route in ("core", "direct"), "unclassified channel")
        require(all(isinstance(value, str) and value.strip() for value in vars(scope).values()),
                "incomplete synthetic scope")
        if route == "direct":
            require(uri in (CHAT, RESPONSES) and previous is None, "invalid direct sample")
            self.direct_calls += 1
            return Hop("partner", "direct", uri, scope)
        path = checked_path(self.posts, base_path, uri).partition("?")[0]
        if previous is not None:
            require(path == RESPONSES and self.owners.get(previous) == scope,
                    "missing or mismatched synthetic response owner")
        self.core_calls += 1
        return Hop("fixed-entry", self.active, path, scope)

    def finish(self, hop, chunks, *, response=None):
        verify_stream(hop.path, chunks)
        if response is not None:
            require(hop.entry == "fixed-entry" and hop.path == RESPONSES,
                    "only a Core Responses turn can bind an owner")
            require(response and response not in self.owners, "response already bound")
            self.owners[response] = hop.scope


def self_check(source):
    posts = core_posts(source)
    for route in (CHAT, RESPONSES):
        require(checked_path(posts, "", route) == route, "unexpected path")
        require(relay_path("/v1", route) == "/v1" + route, "duplicate version hidden")
        require(relay_path("/", route) == "/" + route, "duplicate slash hidden")
        for prefix in ("/v1", "/"):
            try:
                checked_path(posts, prefix, route)
            except ContractError:
                continue
            raise ContractError("invalid prefix accepted")
    user = Scope("one", "pool", "subject", "same-session")
    other = Scope("two", "pool", "subject", "same-session")
    router = SyntheticEntry(posts)
    old = router.begin("core", RESPONSES, user)
    router.active = "green"
    fresh = router.begin("core", CHAT, other)
    require(old.entry == fresh.entry == "fixed-entry" and old.version == "blue"
            and fresh.version == "green", "in-flight ownership changed")
    for hop, result in ((old, "sample-turn"), (fresh, None)):
        raw = fixture_stream(hop.path)
        router.finish(hop, (raw[i:i + 7] for i in range(0, len(raw), 7)), response=result)
    try:
        router.begin("core", RESPONSES, other, previous="sample-turn")
    except ContractError:
        pass
    else:
        raise ContractError("same session label authorized a different client")
    follow = router.begin("core", RESPONSES, user, previous="sample-turn")
    require(follow.version == "green", "new request did not use active target")
    router.finish(follow, [fixture_stream(RESPONSES)])
    for route in (CHAT, RESPONSES):
        direct = router.begin("direct", route, user)
        require(direct.entry == "partner", "direct channel went through Core")
        router.finish(direct, [fixture_stream(route)])
    require(router.core_calls == 3 and router.direct_calls == 2, "unexpected dispatch count")
    return {
        "static_core_posts": sorted((CHAT, RESPONSES)),
        "synthetic_streams": {"core": router.core_calls, "direct": router.direct_calls},
        "invalid_base_suffixes_rejected": ["/v1", "/"],
        "fixed_entry_and_owner_policy": "synthetic_pass",
        "network_calls": 0,
        "end_to_end_verified": False,
    }


def main():
    if len(sys.argv) != 1:
        print("No arguments accepted. Only built-in fixtures are supported.", file=sys.stderr)
        return 2
    try:
        with ROUTES.open("rb") as handle:
            source = handle.read(1_048_577)
        require(len(source) <= 1_048_576, "unexpected route source size")
        result = self_check(source.decode("utf-8"))
    except (ValueError, OSError) as exc:
        reason = str(exc) if isinstance(exc, ContractError) else "unreadable local fixture or routes"
        print(json.dumps({"ok": False, "reason": reason}))
        return 1
    print(json.dumps({"ok": True, **result}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
