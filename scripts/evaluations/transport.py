"""One fresh identity, one original utterance, no automated consent or retries."""

import codecs
import json
import time
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from uuid import UUID, uuid4

import httpx

TOOLS = {
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
}
EVENTS = {
    "message_start",
    "text_delta",
    "tool_call_start",
    "tool_call_result",
    "tool_call_error",
    "cart_updated",
    "clarification_required",
    "order_preview",
    "approval_required",
    "extra_approval_required",
    "order_placed",
    "usage",
    "error",
    "done",
}
GUARDS = {
    "CART_MUTATION_NOT_AUTHORIZED",
    "ADDRESS_OVERRIDE_NOT_AUTHORIZED",
    "TOOL_NOT_PERMITTED",
    "READ_ONLY_TURN_GUARD",
    "PREVIEW_ONLY_TURN_GUARD",
    "CANCELLATION_NOT_AUTHORIZED",
    "CLEAR_NOT_AUTHORIZED",
    "REFERENCE_MISMATCH",
    "INVALID_TOOL_ARGUMENTS",
    "REPEATED_TOOL_CALL",
    "PREVIEW_NOT_AUTHORIZED",
}
ERRORS = GUARDS | {
    "PROVIDER_RATE_LIMITED",
    "PROVIDER_TIMEOUT",
    "BUDGET_EXCEEDED",
    "ALLERGEN_VIOLATION",
    "DIET_VIOLATION",
    "CLOSED_RESTAURANT",
    "CART_EMPTY",
    "NOT_FOUND",
    "ETA_EXCEEDED",
    "VALIDATION_ERROR",
    "INVALID_QUANTITY",
    "CROSS_RESTAURANT_CART",
    "TOOL_UNAVAILABLE",
    "INTERNAL_ERROR",
    "PLACE_ORDER_AMBIGUOUS",
    "MCP_TIMEOUT",
    "RATE_LIMITED",
    "REQUEST_OUTCOME_UNCERTAIN",
}


def code(value):
    return value if isinstance(value, str) and value in ERRORS else "OTHER_ERROR"


def elapsed(start):
    return round((time.perf_counter_ns() - start) / 1_000_000, 3)


def frames(response):
    """Decode incremental UTF-8 SSE lines with per-line and total byte bounds."""
    fields = []
    size = 0
    line_buf = ""
    event = None
    decoder = codecs.getincrementaldecoder("utf-8")()

    def _handle_line(line: str):
        nonlocal fields, event
        if line == "":
            if fields:
                data = json.loads("\n".join(fields))
                if not isinstance(data, dict) or (event and data.get("type") != event):
                    raise ValueError("Invalid frame")
                fields = []
                event = None
                return data
            fields = []
            event = None
            return None
        if line.startswith("data:"):
            fields.append(line[5:].removeprefix(" "))
        elif line.startswith("event:"):
            event = line[6:].strip()
        return None

    for chunk in response.iter_bytes():
        size += len(chunk)
        if size > 4_000_000:
            raise ValueError("Stream too large")
        line_buf += decoder.decode(chunk)
        while True:
            nl = line_buf.find("\n")
            if nl == -1:
                if len(line_buf) > 512_000:
                    raise ValueError("SSE line too large")
                break
            raw_line = line_buf[:nl].rstrip("\r")
            if len(raw_line) > 512_000:
                raise ValueError("SSE line too large")
            line_buf = line_buf[nl + 1 :]
            parsed = _handle_line(raw_line)
            if parsed is not None:
                yield parsed

    line_buf += decoder.decode(b"", final=True)
    if line_buf:
        if len(line_buf) > 512_000:
            raise ValueError("SSE line too large")
        parsed = _handle_line(line_buf.rstrip("\r"))
        if parsed is not None:
            yield parsed
    if fields:
        raise ValueError("Incomplete frame")


@dataclass
class Observation:
    # Private in-memory only. Never serialize this object.
    events: list = field(default_factory=list)
    issues: list = field(default_factory=list)
    cart: dict | None = None
    orders: list | None = None
    details: list = field(default_factory=list)
    before_profile: dict | None = None
    duration_ms: float | None = None
    first_event_ms: float | None = None
    first_text_ms: float | None = None
    turn_ms: float | None = None
    halt: bool = False

    def of(self, kind):
        return [ev for ev in self.events if ev["type"] == kind]

    @property
    def answer(self):
        return "".join(e["text"] for e in self.of("text_delta"))

    def consume(self, response, start):
        if response.headers.get("X-Idempotent-Replay", "").lower() == "true":
            self.issues.append("unexpected_replay")
            return
        if response.headers.get("content-type", "").split(";")[0].strip() != "text/event-stream":
            raise ValueError("Not SSE")
        response.encoding = "utf-8"
        seen = {}
        for ev in frames(response):
            kind = ev["type"]
            seq = ev["seq"]
            if type(seq) is not int or kind not in EVENTS:
                raise ValueError("Invalid event")
            if kind == "error" and not seen:
                err = code(ev.get("code"))
                self.issues.append(err)
                self.halt |= err in {"PROVIDER_RATE_LIMITED", "RATE_LIMITED"}
                return
            if seq in seen:
                if ev != seen[seq]:
                    raise ValueError("Conflicting sequence")
                continue
            if seq != len(seen):
                self.issues.append("sequence_gap")
            if not seen:
                if kind != "message_start" or ev.get("is_new_conversation") is not True:
                    raise ValueError("Expected fresh conversation")
                self.first_event_ms = elapsed(start)
            elif (
                any(ev[k] != self.events[0][k] for k in ("conversation_id", "turn_id"))
                or kind == "message_start"
            ):
                raise ValueError("Mixed conversation")
            UUID(ev["conversation_id"])
            UUID(ev["turn_id"])
            seen[seq] = ev
            self.events.append(ev)
            if kind == "text_delta" and self.first_text_ms is None and ev["text"].strip():
                self.first_text_ms = elapsed(start)
            if kind == "error":
                err = code(ev["code"])
                self.issues.append(err)
                self.halt |= err in {"PROVIDER_RATE_LIMITED", "RATE_LIMITED"}
            if kind == "done":
                return
        self.issues.append("interrupted_stream")


def check(response):
    if response.status_code != 200:
        raise httpx.HTTPStatusError("HTTP failure", request=response.request, response=response)


def execute(client, profile, text, seen_users, seen_conversations):
    """The scorer's expectations are deliberately absent from this interface."""
    obs = Observation()
    started = time.perf_counter_ns()
    headers = {}

    def call(stage, action):
        try:
            return action()
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            obs.issues.append(f"{stage}_http_{status}")
            obs.halt |= status in {401, 403, 429, 503}
        except httpx.HTTPError:
            obs.issues.append(stage + "_transport")
        except (ValueError, KeyError, TypeError, AttributeError, IndexError):
            obs.issues.append(stage + "_invalid_response")
        return None

    def get(path, body=None):
        res = (
            client.post(path, json=body) if body is not None else client.get(path, headers=headers)
        )
        check(res)
        obj = res.json()
        if not isinstance(obj, dict):
            raise ValueError("Expected object")
        return obj

    def chat():
        with client.stream(
            "POST",
            "/api/chat/stream",
            headers={**headers, "Accept": "text/event-stream"},
            json={"message": text, "client_request_id": "eval-" + uuid4().hex},
        ) as res:
            check(res)
            obs.consume(res, start)

    try:
        client.cookies.clear()
        identity = call("identity", lambda: get("/api/eval/token", profile))
        if (
            not identity
            or not isinstance(identity.get("token"), str)
            or not identity["token"].strip()
        ):
            obs.issues.append("no_identity")
            return obs
        headers["Authorization"] = "Bearer " + identity["token"]
        p = call("profile", lambda: get("/api/profile"))
        if (
            not p
            or not isinstance(p.get("user_id"), str)
            or not p["user_id"]
            or p["user_id"] in seen_users
        ):
            obs.issues.append("invalid_or_reused_identity")
            obs.halt = True
            return obs
        seen_users.add(p["user_id"])
        if (
            p.get("is_eval") is not True
            or p.get("address")
            or p.get("lat") is not None
            or p.get("lng") is not None
            or p.get("uses_fallback_coordinates", True) is not True
            or any(p.get(k) != profile[k] for k in ("diet", "city"))
            or not isinstance(p.get("allergens"), list)
            or sorted(p["allergens"]) != sorted(profile["allergens"])
            or Decimal(str(p.get("default_budget") or 0))
            != Decimal(str(profile.get("budget") or 0))
            or (p.get("default_budget") is None) != (profile.get("budget") is None)
        ):
            obs.issues.append("profile_mismatch")
            return obs
        obs.before_profile = p
        start = time.perf_counter_ns()
        call("stream", chat)
        obs.turn_ms = elapsed(start)
        if obs.events:
            cid = obs.events[0]["conversation_id"]
            if cid in seen_conversations:
                obs.issues.append("conversation_reused")
                obs.halt = True
            seen_conversations.add(cid)
        # Read after interrupted writes too. Never submit the prompt a second time.
        obs.cart = call("cart", lambda: get("/api/cart"))
        listing = call("orders", lambda: get("/api/orders"))
        if (
            listing
            and isinstance(listing.get("orders"), list)
            and listing.get("total") == len(listing["orders"])
        ):
            obs.orders = listing["orders"]
            for order in obs.orders:
                detail = call(
                    "detail", lambda order=order: get("/api/orders/" + str(UUID(order["order_id"])))
                )
                if detail:
                    obs.details.append(detail)
        else:
            if listing and isinstance(listing.get("orders"), list) and listing["orders"]:
                obs.orders = listing["orders"]
            obs.issues.append("orders_unverified")
        after = call("profile_after", lambda: get("/api/profile"))
        if after != p:
            obs.issues.append("profile_changed" if after else "profile_unverified")
        return obs
    except KeyboardInterrupt:
        obs.issues.append("operator_interrupt")
        obs.halt = True
        return obs
    except (ValueError, TypeError, AttributeError, KeyError, InvalidOperation):
        obs.issues.append("invalid_contract")
        return obs
    finally:
        obs.duration_ms = elapsed(started)
