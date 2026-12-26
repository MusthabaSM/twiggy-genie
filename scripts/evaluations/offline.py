"""Network-free HTTP fixtures. Deliberately generic responses, never competition evidence."""

import json
from uuid import UUID

import httpx


def stream(events, index=1):
    chunks = [": heartbeat\r\n\r\n"]
    for seq, event in enumerate(events):
        data = dict(
            timestamp="2026-01-01T00:00:00Z",
            conversation_id=str(UUID(int=index)),
            turn_id=str(UUID(int=index + 100)),
            seq=seq,
            **event,
        )
        chunks.append(f"event: {event['type']}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n")
    return httpx.Response(
        200, headers={"Content-Type": "text/event-stream"}, content="".join(chunks).encode()
    )


class Fixture:
    def __init__(self):
        self.profiles = {}
        self.requests = []

    def events(self, body, profile):
        # No oracle or intent IDs. A fixed clarifier exercises the complete HTTP pipeline.
        return [
            dict(type="message_start", is_new_conversation=True),
            dict(type="tool_call_start", tool_name="view_cart", tool_call_id="read"),
            dict(type="tool_call_result", tool_name="view_cart", tool_call_id="read", latency_ms=1),
            dict(type="text_delta", text="Which dish would you like?"),
            dict(type="clarification_required", clarification={"reason": "missing_selection"}),
            dict(type="done", state="AWAITING_CLARIFICATION", tool_calls_count=1),
        ]

    def __call__(self, req):
        path = req.url.path
        body = json.loads(req.content) if req.content else None
        self.requests.append((path, body))
        if path == "/api/eval/token":
            i = len(self.profiles) + 1
            token = f"fixture-{i}"
            self.profiles[token] = dict(
                user_id=str(UUID(int=i)),
                is_eval=True,
                address=None,
                default_budget=body.get("budget"),
                **body,
            )
            return httpx.Response(200, json={"token": token})
        profile = self.profiles[req.headers["Authorization"].removeprefix("Bearer ")]
        if path == "/api/profile":
            return httpx.Response(200, json=profile)
        if path == "/api/chat/stream":
            return stream(self.events(body, profile), len(self.profiles))
        if path == "/api/cart":
            return httpx.Response(
                200,
                json=dict(
                    items=[],
                    total="0.00",
                    version=0,
                    is_empty=True,
                    eta_minutes=None,
                    restaurant_id=None,
                    constraint_issues=[],
                ),
            )
        if path == "/api/orders":
            return httpx.Response(200, json={"orders": [], "total": 0})
        raise AssertionError("Unexpected offline endpoint")
