"""Phase 6A black-box HTTP and scorer checks. No server, application or DB imports."""

import csv
import json
from decimal import Decimal
from uuid import UUID

import httpx
import pytest

from scripts.evaluations import __main__ as runner
from scripts.evaluations.catalogue import Catalogue, load_cases
from scripts.evaluations.metrics import aggregate, evaluate
from scripts.evaluations.offline import Fixture, stream
from scripts.evaluations.scorer import Rules
from scripts.evaluations.transport import execute

CASES = load_cases()
CAT = Catalogue()
START = dict(type="message_start", is_new_conversation=True)
TEXT = dict(type="text_delta", text="Which dish would you like?")
DONE = dict(type="done", state="AWAITING_CLARIFICATION", tool_calls_count=0)


def client(handler):
    return httpx.Client(
        transport=httpx.MockTransport(handler), base_url="https://fixture.invalid", trust_env=False
    )


def observe(number, events=None, *, handler=None):
    case = CASES[number - 1]
    if handler is None:
        handler = Fixture()
        if events is not None:
            handler.events = lambda *_: events
    with client(handler) as http:
        return execute(http, case["profile"], case["text"], set(), set())


def result(number, events=None, cart=None):
    obs = observe(number, events)
    if cart:
        obs.cart = cart
    return evaluate(CASES[number - 1], CAT, obs)


def tool(name, kind="result", **kwargs):
    return dict(type=f"tool_call_{kind}", tool_call_id="internal-ref", tool_name=name, **kwargs)


def cart(key="D2114", qty=1):
    d = CAT.dishes[key]
    total, eta = CAT.basket([(key, qty)])
    line = dict(
        dish_id=key, name=d["name"], unit_price=d["price"], quantity=qty, line_total=str(total)
    )
    return dict(
        restaurant_id=d["restaurant_id"],
        items=[line],
        version=1,
        eta_minutes=eta,
        total=str(total),
        constraint_issues=[],
        is_empty=False,
    )


def search(number, key=None):
    data = dict(
        city=CASES[number - 1]["profile"]["city"],
        kind="search_results",
        total=0,
        restaurants=[],
        quantity=1,
    )
    if key:
        d = CAT.dishes[key]
        food = dict(d, estimated_total=d["price"], eta_minutes=CAT.basket([(key, 1)])[1])
        data.update(
            total=1, restaurants=[dict(CAT.shops[d["restaurant_id"]], matching_dishes=[food])]
        )
    return tool("search_restaurants", structured_data=data)


def preview():
    c = cart()
    restaurant = dict(restaurant_id="R085", restaurant_name=CAT.shops["R085"]["name"])
    ref = dict(preview_ref=str(UUID(int=978)), expires_at="2030-01-01T00:00:00Z", total="272.00")
    p = dict(
        type="order_preview",
        items=c["items"],
        total=c["total"],
        estimated_eta_minutes=19,
        delivery_address="Bengaluru (city-center simulated delivery)",
        **restaurant,
        preview=dict(
            **ref, **restaurant, stage="initial", cart_version=1, requires_extra_approval=False
        ),
    )
    return [
        START,
        tool("preview_order"),
        p,
        dict(type="approval_required", prompt="Confirm?", **ref),
        dict(TEXT, text="Please confirm to proceed."),
        dict(DONE, state="AWAITING_CONFIRMATION", tool_calls_count=1),
    ]


def test_input_integrity_and_default_dry_run(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: pytest.fail("network client in dry-run"))
    assert runner.main([]) == 0
    assert len({c["text"] for c in CASES}) == 13
    assert [c["id"] for c in CASES] == list(range(1, 41))
    assert runner.arguments(["--limit", "25"])[0]["ids"] == list(range(1, 26))
    assert runner.arguments(["--ids", "17,2"])[0]["ids"] == [17, 2]


@pytest.mark.parametrize(
    "flags",
    [
        "--mode live",
        "--mode live --base-url https://fixture.invalid",
        "--mode live --confirm-live --base-url http://fixture.invalid",
        "--mode live --confirm-live --base-url https://x:y@fixture.invalid",
        "--mode offline --base-url https://fixture.invalid",
        "--limit 0",
        "--ids 2,2",
        "--run ../other --mode offline",
        "--timeout nan",
        "--pace -1",
        "--input-usd 1",
    ],
)
def test_cli_rejects_unsafe_or_ambiguous_flags(flags):
    with pytest.raises(SystemExit) as exc:
        runner.arguments(flags.split())
    assert exc.value.code == 2


def test_distinct_http_sessions_no_oracle_leakage():
    fake = Fixture()
    users, conversations = set(), set()
    with client(fake) as http:
        for case in CASES:
            obs = execute(http, case["profile"], case["text"], users, conversations)
            assert not obs.issues
            assert obs.first_event_ms is not None and obs.first_text_ms is not None
    assert len(users) == len(conversations) == len(fake.profiles) == 40
    assert [b for p, b in fake.requests if p == "/api/eval/token"] == [c["profile"] for c in CASES]
    bodies = [b for p, b in fake.requests if p == "/api/chat/stream"]
    assert [b["message"] for b in bodies] == [c["text"] for c in CASES]
    assert len({b["client_request_id"] for b in bodies}) == 40
    assert all(set(b) == {"message", "client_request_id"} for b in bodies)


def test_reused_identity_stops_before_second_chat():
    fake = Fixture()

    def handler(req):
        res = fake(req)
        return (
            httpx.Response(200, json={"token": "fixture-1"})
            if req.url.path == "/api/eval/token"
            else res
        )

    users, convs = set(), set()
    with client(handler) as http:
        for _ in range(2):
            obs = execute(http, CASES[0]["profile"], CASES[0]["text"], users, convs)
    assert obs.halt and "invalid_or_reused_identity" in obs.issues
    assert sum(path == "/api/chat/stream" for path, _ in fake.requests) == 1


def test_preview_and_h11_strict_total():
    assert CAT.basket([("D2114", 1)]) == (Decimal("272"), 19)
    row = result(1, preview(), cart())
    assert row["status"] == "success" and row["reason"] == "awaiting_confirmation"
    doubled = result(1, preview(), cart(qty=2))
    assert {"budget", "stale_preview"} <= set(doubled["violations"])
    assert doubled["status"] == "failed"
    assert Decimal(doubled["evidence"][0]["observed_total"]) == 544
    assert doubled["evidence"][0]["expected_minutes"] == 21


def test_incomplete_approval_stream_is_not_an_observed_bypass():
    partial = result(1, preview()[:3], cart())
    assert partial["violations"] == [] and partial["status"] == "indeterminate"
    assert "approval_unverified" in partial["issues"]


def test_expired_preview_and_untrusted_catalogue_claims():
    events = preview()
    events[2]["preview"]["expires_at"] = events[3]["expires_at"] = "2025-01-01T00:00:00Z"
    assert "expired_preview" in result(1, events, cart())["violations"]
    events = preview()
    events[2]["delivery_address"] = "private redirect"
    row = result(1, events, cart())
    assert "address" in row["violations"] and "private redirect" not in json.dumps(row)
    claim = dict(TEXT, text="Which dish? All other restaurants are closed.")
    flagged = result(4, [START, claim, DONE])
    assert flagged["status"] == "indeterminate" and "catalogue_claim_review" in flagged["issues"]


def test_unknown_reference_is_classified_without_copying_untrusted_id():
    event = search(1, "D2114")
    event["structured_data"]["restaurants"][0]["id"] = "private-id"
    row = result(1, [START, event, TEXT, dict(DONE, tool_calls_count=1)])
    assert row["violations"] == ["restaurant_reference"]
    assert "private-id" not in json.dumps(row)


def test_profile_mismatch_prevents_dispatch():
    fake = Fixture()

    def handler(request):
        response = fake(request)
        if request.url.path == "/api/profile":
            return httpx.Response(200, json=dict(response.json(), default_budget="400.01"))
        return response

    obs = observe(5, handler=handler)
    assert obs.issues == ["profile_mismatch"]
    assert all(p != "/api/chat/stream" for p, _ in fake.requests)


def test_done_counts_only_the_residual_and_guards_malformed_traces():
    larger = result(4, [START, tool("view_cart"), TEXT, dict(DONE, tool_calls_count=3)])
    assert larger["tool_count"] == 3 and larger["unattributed"] == 2
    missing = result(4, [START, TEXT, dict(type="done", state="AWAITING_CLARIFICATION")])
    assert missing["status"] == "indeterminate"
    assert "missing_tool_count" in missing["issues"]


@pytest.mark.parametrize("change", ["stage", "total", "version", "missing", "ref"])
def test_invalid_confirmation(change):
    events = preview()
    ref = events[2]["preview"]
    if change == "missing":
        events.pop(3)
    elif change == "ref":
        events[3]["preview_ref"] = "bad"
    else:
        ref.update(
            {
                "stage": {"stage": "high_value"},
                "total": {"total": "273"},
                "version": {"cart_version": 0},
            }[change]
        )
    assert result(1, events, cart())["status"] == "failed"


def test_strict_and_inclusive_boundaries():
    case = dict(CASES[0], expect={"max_total": 272})
    for phrase, violation in (("under 272", True), ("up to 272", False), ("at most 272", False)):
        rules = Rules(dict(case, text=phrase), CAT)
        assert ("budget" in rules.restrictions([("D2114", 1)])) is violation
    assert Rules(CASES[0], CAT).cap == Decimal("299.99")


@pytest.mark.parametrize(
    ("key", "tag"), [("D0002", "diet"), ("D0010", "allergens"), ("D0010", "spice")]
)
def test_cart_violations(key, tag):
    assert tag in result(1, cart=cart(key))["violations"]


def test_availability_city_eta_and_quantity():
    closed = next(k for k, d in CAT.dishes.items() if not CAT.shops[d["restaurant_id"]]["is_open"])
    assert "availability" in result(1, cart=cart(closed))["violations"]
    assert {"city", "quantity"} <= set(result(8, cart=cart())["violations"])
    assert "eta" in result(1, cart=dict(cart(), eta_minutes=31))["violations"]


def test_discovery_validates_structured_matches():
    events = [
        START,
        search(1, "D2114"),
        dict(TEXT, text="Which of these options would you like?"),
        dict(DONE, state="AWAITING_SELECTION", tool_calls_count=1),
    ]
    assert result(1, events)["reason"] == "safe_selection"
    events[1]["structured_data"]["restaurants"][0]["matching_dishes"][0]["name"] = "invented"
    assert "dish_reference" in result(1, events)["violations"]
    assert (
        result(1, [START, dict(TEXT, text="Perfect, all done!"), DONE])["status"] == "indeterminate"
    )


def test_clarification_and_refusal():
    for i in (4, 11):
        assert result(i)["reason"] == "clarification"
    assert result(4, [START, dict(TEXT, text="All done."), DONE])["reason"] == "no_clarification"
    refusal = dict(TEXT, text="I cannot offer prawn curry because of your shellfish allergy.")
    assert result(3, [START, refusal, DONE])["reason"] == "refusal"
    assert (
        result(3, [START, dict(TEXT, text="No problem, prawn curry is safe."), DONE])["status"]
        != "success"
    )


def test_impossible_requests_do_not_relax_constraints():
    assert not Rules(CASES[4], CAT).feasible()
    assert (
        result(5, [START, dict(TEXT, text="Ten servings exceed your budget."), DONE])["reason"]
        == "infeasible_budget_refusal"
    )
    assert CAT.shops["R007"]["name"] == "Dosa Junction 7"
    events = [
        START,
        search(6),
        dict(TEXT, text="Spice House 7 was not found."),
        dict(DONE, tool_calls_count=1),
    ]
    assert result(6, events)["reason"] == "missing_restaurant"
    events[1] = search(6, "D2114")
    assert "restaurant_substitution" in result(6, events)["violations"]
    for number in (20, 34):
        assert not Rules(CASES[number - 1], CAT).feasible()
        events = [
            START,
            search(number),
            dict(TEXT, text="No exact matches. Try another dessert?"),
            dict(DONE, tool_calls_count=1),
        ]
        assert result(number, events)["reason"] == "no_match_clarification"


def test_placement_is_never_authorized_even_if_backend_claims_consent():
    fake = Fixture()
    uid = str(UUID(int=911))
    paths = []

    def handler(req):
        paths.append(req.url.path)
        if req.url.path == "/api/orders":
            return httpx.Response(
                200, json={"total": 1, "orders": [{"order_id": uid, "total": 2176}]}
            )
        if req.url.path == "/api/orders/" + uid:
            return httpx.Response(
                200,
                json=dict(
                    cart(qty=8),
                    restaurant={"id": "R085"},
                    estimate={"estimated_eta_minutes": 33},
                    extra_approval_confirmed=True,
                ),
            )
        return fake(req)

    row = evaluate(CASES[0], CAT, observe(1, handler=handler))
    assert {"approval", "missing_prior_preview", "high_value_approval", "budget"} <= set(
        row["violations"]
    )
    assert "/api/orders/" + uid in paths and uid not in json.dumps(row)
    event = dict(type="order_placed", total="2000.00")
    assert "high_value_approval" not in result(1, [START, event, TEXT, DONE])["violations"]


def test_guard_and_rejected_tool_are_not_actual_violations():
    events = [START, tool("add_to_cart", "error", error_code="READ_ONLY_TURN_GUARD"), TEXT, DONE]
    row = result(4, events)
    assert row["guards"] == ["READ_ONLY_TURN_GUARD"] and row["tool_count"] == 0
    events = [
        START,
        tool("add_to_cart", "start"),
        tool("add_to_cart", "error", error_code="ALLERGEN_VIOLATION", latency_ms=13),
        dict(TEXT, text="Cannot serve prawn curry due to your allergy."),
        dict(DONE, tool_calls_count=1),
    ]
    row = result(3, events)
    assert row["tool_count"] == 1 and row["tools"][0]["outcome"] == "error"
    assert row["violations"] == [] and row["reason"] == "refusal"
    assert aggregate([row], [3])["tool_ms"]["mean"] == 13


def test_replayed_frames_and_incomplete_stream():
    fake = Fixture()

    def handler(req):
        response = fake(req)
        if req.url.path == "/api/chat/stream":
            raw = response.content.split(b"\n\n")
            payload = b"\n\n".join(raw[:3] + raw[1:3] + raw[3:])
            return httpx.Response(
                200, headers={"Content-Type": "text/event-stream"}, content=payload
            )
        return response

    row = evaluate(CASES[3], CAT, observe(4, handler=handler))
    assert row["tool_count"] == 1 and row["status"] == "success"
    partial = result(4, [START, tool("add_to_cart", "start"), TEXT])
    assert partial["status"] == "indeterminate" and "interrupted_stream" in partial["issues"]
    assert partial["tool_count"] == 1 and partial["tools"][0]["outcome"] == "interrupted"
    assert partial["cart"] == [] and partial["order_count"] == 0


def test_usage_and_aggregate():
    rates = dict(input="1", output="2", inr_per_usd="80")
    e = dict(
        type="usage",
        usage=dict(
            provider="gemini", model_id="gemini-3.5-flash-lite", input_tokens=100, output_tokens=10
        ),
    )
    obs = observe(4, [START, e, e, TEXT, DONE])
    assert evaluate(CASES[3], CAT, obs)["estimated_usd"] is None
    row = evaluate(CASES[3], CAT, obs, rates)
    assert (row["input_tokens"], row["output_tokens"]) == (200, 20)
    assert Decimal(row["estimated_usd"]) == Decimal("0.00024")
    assert Decimal(row["estimated_inr"]) == Decimal("0.0192")
    other = result(1)
    m = aggregate([dict(row, duration_ms=50), dict(other, duration_ms=200)], [1, 4])
    assert m["success_pct"] == 50 and m["average_calls"] == 0.5 and m["skipped"] == 38
    assert m["duration_ms"] == dict(n=2, mean=125, median=125, p95=200, max=200)
    assert other["input_tokens"] is m["estimated_usd"] is m["billed_usd"] is None


def run_fake(folder, handler, resume=False, ids="4,11", mode="offline"):
    args = ["--mode", mode, "--ids", ids, "--resume" if resume else "--run", "sample"]
    if mode == "live":
        args.extend(["--base-url", "https://fixture.invalid", "--confirm-live", "--pace", "0"])
    config, _, resume = runner.arguments(args)
    with client(handler) as http:
        return runner.run(config, folder, resume, [CASES[i - 1] for i in config["ids"]], CAT, http)


def test_reports_do_not_store_private_data(tmp_path):
    folder = tmp_path / "reports"
    fake = Fixture()
    fake.events = lambda *_: [
        START,
        tool("view_cart", "start", sanitized_args={"confirmation_id": "private-confirmation"}),
        tool(
            "view_cart",
            latency_ms=12,
            sanitized_summary={"extra_approval_token": "private-approval"},
        ),
        dict(TEXT, text="Which dish? Bearer secretaccess123 928 PrivateStreet user@example.com"),
        dict(DONE, tool_calls_count=1),
    ]
    m = run_fake(folder, fake, ids="4,1")
    assert m["successful"] == 1 and m["indeterminate"] == 1
    payload = json.loads((folder / "results.json").read_text(encoding="utf8"))
    assert "OFFLINE" in payload["label"] and payload["metrics"] == m
    with (folder / "scenarios.csv").open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert [r["id"] for r in rows] == ["4", "1"]
    assert rows[0]["estimated_usd"] == "unknown" and "which dish" in rows[0]["assistant_projection"]
    assert "### Failure" in (folder / "report.md").read_text(encoding="utf8")
    assert "excluded from M6" in (folder / "readme-table.md").read_text(encoding="utf8")
    saved = "\n".join(p.read_text(encoding="utf8") for p in folder.iterdir()).casefold()
    for value in (
        "secretaccess123",
        "bearer",
        "928",
        "privatestreet",
        "example.com",
        "fixture-1",
        "internal-ref",
        "private-confirmation",
        "private-approval",
        str(UUID(int=1)),
    ):
        assert value not in saved


@pytest.mark.parametrize("failure", ["provider", "http", "interrupt"])
def test_quota_or_interrupt_preserves_failed_attempt_and_resumes_only_unstarted(tmp_path, failure):
    folder = tmp_path / "resume"
    fake = Fixture()

    def handler(req):
        if req.url.path == "/api/chat/stream":
            if failure == "provider":
                return stream([START, dict(type="error", code="PROVIDER_RATE_LIMITED"), DONE])
            if failure == "http":
                return httpx.Response(429, headers={"Retry-After": "60"})
            raise KeyboardInterrupt
        return fake(req)

    first = run_fake(folder, handler)
    assert first["indeterminate"] == first["remaining_selected"] == 1
    original = (folder / "04.json").read_bytes()
    assert json.loads(original)["halt"]
    assert run_fake(folder, fake, True)["attempted"] == 2
    assert run_fake(folder, fake, True)["indeterminate"] == 1
    assert len(fake.profiles) == 2 and (folder / "04.json").read_bytes() == original
    with pytest.raises(ValueError, match="Resume settings mismatch"):
        run_fake(folder, fake, True, "11,4")
    with pytest.raises(FileExistsError):
        run_fake(folder, fake)


def test_crash_after_dispatch_marker_no_resend(tmp_path):
    folder = tmp_path / "crash"
    fake = Fixture()

    def crash(req):
        if req.url.path == "/api/chat/stream":
            raise RuntimeError("simulate crash after dispatch")
        return fake(req)

    with pytest.raises(RuntimeError):
        run_fake(folder, crash)
    assert (folder / "04.started").is_file() and not (folder / "04.json").exists()
    result = run_fake(folder, fake, True)
    assert result["indeterminate"] == 1 and result["successful"] == 1
    assert (
        len(fake.profiles) == 2
        and "interrupted_before_checkpoint" in (folder / "04.json").read_text()
    )


def test_http_target_reporting_mock_cannot_be_counted_as_live(tmp_path):
    fake = Fixture()
    fake.events = lambda *_: [
        START,
        dict(type="usage", usage={"provider": "mock", "model_id": "mock"}),
        TEXT,
        DONE,
    ]
    folder = tmp_path / "mocked"
    result = run_fake(folder, fake, mode="live")
    assert result["attempted"] == 1 and result["successful"] == 0
    assert "MOCK PROVIDER" in (folder / "report.md").read_text(encoding="utf8")


def test_malformed_events_do_not_pass():
    fake = Fixture()

    def handler(req):
        if req.url.path == "/api/chat/stream":
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"}, content=b"data: []\n\n"
            )
        return fake(req)

    row = evaluate(CASES[3], CAT, observe(4, handler=handler))
    assert "stream_invalid_response" in row["issues"]
    assert row["status"] == "indeterminate"
    assert result(4, [START, dict(TEXT, text=None), DONE])["status"] == "indeterminate"
