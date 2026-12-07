import asyncio

from fakes import FakeConn, attach_event, settle

from winad.cdp.sessions import RESUME, SessionManager, TargetListener, TargetState


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def make(conn: FakeConn | None = None, **kwargs) -> tuple[SessionManager, FakeConn]:
    conn = conn or FakeConn()
    manager = SessionManager(conn, **kwargs)
    manager.register()
    return manager, conn


def test_resume_is_posted_without_waiting_for_enable_replies() -> None:
    """The Phase 0 freeze: Chromium holds a paused page's enable replies until it resumes."""
    held = {"Network.enable", "Runtime.enable", "Log.enable", "Page.enable"}

    async def scenario():
        manager, conn = make(FakeConn(held=held))
        conn.emit("Target.attachedToTarget", attach_event(type_="page"))
        # No awaiting at all: everything must already be on the wire, in order.
        methods = conn.methods("S1")
        assert methods == [
            "Target.setAutoAttach",
            "Network.enable",
            "Runtime.enable",
            "Log.enable",
            "Page.enable",
            RESUME,
        ]
        return manager

    asyncio.run(scenario())


def test_pause_time_measured_from_attach_to_resume_ack() -> None:
    clock = Clock()

    async def scenario():
        manager, conn = make(FakeConn(held={RESUME}), clock=clock)
        conn.emit("Target.attachedToTarget", attach_event())
        clock.now += 0.04
        conn.futures[-1].set_result({})
        await settle()
        return manager

    manager = asyncio.run(scenario())
    state = manager.targets["S1"]
    assert round(state.paused_ms or 0) == 40
    assert manager.pause_stats()["max_ms"] == 40.0


def test_resumes_even_when_setup_commands_fail() -> None:
    async def scenario():
        manager, conn = make(FakeConn(failing={"Log.enable", "Runtime.enable"}))
        conn.emit("Target.attachedToTarget", attach_event(type_="service_worker"))
        await settle()
        return manager, conn

    manager, conn = asyncio.run(scenario())
    methods = conn.methods("S1")
    assert "Page.enable" not in methods  # not page-like
    assert methods[-1] == RESUME
    errors = manager.targets["S1"].setup_errors
    assert any(e.startswith("Log.enable") for e in errors)
    assert manager.targets["S1"].paused_ms is not None


def test_no_resume_when_target_was_not_paused() -> None:
    async def scenario():
        manager, conn = make()
        conn.emit("Target.attachedToTarget", attach_event(waiting=False))
        await settle()
        return manager, conn

    manager, conn = asyncio.run(scenario())
    assert RESUME not in conn.methods("S1")
    assert manager.targets["S1"].paused_ms is None
    assert manager.pause_stats() == {"count": 0}


def test_duplicate_attach_is_resumed_and_dropped() -> None:
    async def scenario():
        manager, conn = make()
        conn.emit("Target.attachedToTarget", attach_event(session="S1", target="T1"))
        conn.emit("Target.attachedToTarget", attach_event(session="S2", target="T1"), "S1")
        await settle()
        return manager, conn

    manager, conn = asyncio.run(scenario())
    assert list(manager.targets) == ["S1"]
    assert conn.methods("S2") == [RESUME]
    assert ("Target.detachFromTarget", {"sessionId": "S2"}, None) in conn.sent
    assert manager.counters["duplicate_attach"] == 1


def test_child_targets_record_their_parent_session() -> None:
    async def scenario():
        manager, conn = make()
        conn.emit("Target.attachedToTarget", attach_event(session="P", target="TP", type_="page"))
        conn.emit(
            "Target.attachedToTarget", attach_event(session="C", target="TC", type_="iframe"), "P"
        )
        await settle()
        return manager

    manager = asyncio.run(scenario())
    assert manager.targets["C"].parent_session == "P"
    assert manager.targets["P"].parent_session is None


def test_start_attaches_to_targets_auto_attach_missed() -> None:
    results = {
        "Target.getTargets": {
            "targetInfos": [
                {"targetId": "T9", "type": "page", "url": "https://ads.example.com/"},
                {"targetId": "B1", "type": "browser", "url": ""},
            ]
        }
    }

    async def scenario():
        manager, conn = make(FakeConn(results=results), late_attach_delay=0)
        await manager.start()
        await asyncio.gather(*list(manager._background))
        return conn

    conn = asyncio.run(scenario())
    attaches = [p for m, p, _ in conn.sent if m == "Target.attachToTarget"]
    assert attaches == [{"targetId": "T9", "flatten": True}]


def test_start_steps_run_in_order_with_the_given_timeout() -> None:
    timeouts: list[tuple[str, float]] = []

    async def scenario():
        manager, conn = make(FakeConn())
        send = conn.send

        async def recording_send(method, params=None, session_id=None, timeout=30.0):
            timeouts.append((method, timeout))
            return await send(method, params, session_id, timeout)

        conn.send = recording_send
        await manager.start(timeout=7.0)
        return conn

    conn = asyncio.run(scenario())
    assert [m for m, _, _ in conn.sent] == [
        "Target.setDiscoverTargets",
        "Target.setAutoAttach",
        "Target.getTargets",
    ]
    assert {t for _, t in timeouts} == {7.0}


def test_target_auto_attached_in_time_is_not_attached_again() -> None:
    results = {"Target.getTargets": {"targetInfos": [{"targetId": "T1", "type": "page"}]}}

    async def scenario():
        manager, conn = make(FakeConn(results=results), late_attach_delay=0)
        await manager.start()
        conn.emit("Target.attachedToTarget", attach_event(target="T1", type_="page"))
        await asyncio.gather(*list(manager._background))
        return manager, conn

    manager, conn = asyncio.run(scenario())
    assert "Target.attachToTarget" not in [m for m, _, _ in conn.sent]
    assert manager.counters["attached_late"] == 0


def test_listeners_see_attach_navigation_and_detach() -> None:
    seen: list[tuple[str, str]] = []

    class Spy(TargetListener):
        def target_attached(self, state: TargetState) -> None:
            seen.append(("attached", state.url))

        def target_changed(self, state: TargetState, old_url: str) -> None:
            seen.append(("changed", f"{old_url} -> {state.url}"))

        def target_detached(self, state: TargetState) -> None:
            seen.append(("detached", state.url))

    async def scenario():
        manager, conn = make()
        manager.listen(Spy())
        conn.emit("Target.attachedToTarget", attach_event(type_="page", url=""))
        info = {"targetId": "T1", "type": "page", "url": "https://medal.tv/ads/x", "title": ""}
        conn.emit("Target.targetInfoChanged", {"targetInfo": info})
        conn.emit("Target.targetInfoChanged", {"targetInfo": info})  # no change: no event
        conn.emit("Target.detachedFromTarget", {"sessionId": "S1"})
        conn.emit("Target.detachedFromTarget", {"sessionId": "S1"})  # repeated: ignored
        return manager

    manager = asyncio.run(scenario())
    assert seen == [
        ("attached", ""),
        ("changed", " -> https://medal.tv/ads/x"),
        ("detached", "https://medal.tv/ads/x"),
    ]
    assert manager.live() == []
    assert manager.targets["S1"].detached


def test_a_reattached_target_gets_a_fresh_session() -> None:
    async def scenario():
        manager, conn = make()
        conn.emit("Target.attachedToTarget", attach_event(session="S1", target="T1"))
        conn.emit("Target.detachedFromTarget", {"sessionId": "S1"})
        conn.emit("Target.attachedToTarget", attach_event(session="S2", target="T1"))
        await settle()
        return manager

    manager = asyncio.run(scenario())
    assert [s.session_id for s in manager.live()] == ["S2"]
    assert manager.counters["duplicate_attach"] == 0


def test_closed_connection_does_not_raise_from_attach() -> None:
    async def scenario():
        manager, conn = make()
        conn.closed.set()
        conn.emit("Target.attachedToTarget", attach_event())
        return manager

    manager = asyncio.run(scenario())
    assert "S1" in manager.targets


def test_app_ui_page_label() -> None:
    state = TargetState("S", "T", "page", "file:///C:/Medal/app.asar/renderer.html", "")
    assert state.label == "[page app]"


def test_under_page_walks_up_the_target_tree() -> None:
    async def scenario():
        manager, conn = make()
        ad = "https://medal.tv/ads/billboard?x=1"
        conn.emit("Target.attachedToTarget", attach_event("P", "TP", "page", url=ad))
        conn.emit(
            "Target.attachedToTarget",
            attach_event("C", "TC", "iframe", url="https://c.example/"),
            "P",
        )
        conn.emit(
            "Target.attachedToTarget",
            attach_event("G", "TG", "iframe", url="https://g.example/"),
            "C",
        )
        conn.emit(
            "Target.attachedToTarget", attach_event("U", "TU", "page", url="file:///app/index.html")
        )
        await settle()
        return manager

    manager = asyncio.run(scenario())
    parts = ("medal.tv/ads/",)
    assert [manager.under_page(s, parts) for s in ("P", "C", "G", "U", None)] == [
        True, True, True, False, False,
    ]  # fmt: skip
