import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import create_app
from tests.conftest import local_brain, recv_until

CAPS = {"type": "caps", "mic": "granted", "asr": "available", "tts": "available"}


def client(pace=0.0, debug=False):
    return TestClient(create_app(lambda: local_brain(pace), debug=debug))


def handshake(ws, session_id=None, last_seq=0):
    ws.send_json({"type": "hello", "session_id": session_id, "last_seq": last_seq})
    hello = ws.receive_json()
    assert hello["type"] == "session"
    return hello


def test_full_typed_turn_over_websocket():
    with client() as c, c.websocket_connect("/ws") as ws:
        h = handshake(ws)
        assert h["resumed"] is False and h["state"] == "idle" and h["brain"]["active"] == "local"
        ws.send_json(CAPS)
        assert ws.receive_json()["type"] == "degradation"
        ws.send_json({"type": "text_input", "text": "what is a websocket"})
        evs = recv_until(ws, lambda e: e["type"] == "metrics")
        kinds = [e["type"] for e in evs]
        assert kinds[0] == "final_transcript" and kinds[-2:] == ["turn_end", "metrics"]
        m = evs[-1]["turn"]
        assert m["ttft_ms"] > 0 and m["tokens"] == sum(1 for k in kinds if k == "token")


def test_malformed_message_gets_error_and_socket_survives():
    with client() as c, c.websocket_connect("/ws") as ws:
        handshake(ws)
        ws.send_text('{"type":"text_input"}')
        assert ws.receive_json()["code"] == "bad_message"
        ws.send_json({"type": "ping", "t": 1})
        assert ws.receive_json()["type"] == "pong"


@pytest.mark.parametrize("first", [{"type": "text_input", "text": "hi"}, {"type": "hello", "protocol": 99}])
def test_handshake_must_come_first_and_match_protocol(first):
    with client() as c, c.websocket_connect("/ws") as ws:
        ws.send_json(first)
        assert ws.receive_json()["code"] == "bad_handshake"
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()


def test_socket_drop_mid_reply_then_resume_loses_nothing():
    with client(pace=12) as c:
        with c.websocket_connect("/ws") as ws:
            sid = handshake(ws)["session_id"]
            ws.send_json({"type": "text_input", "text": "explain graceful degradation"})
            first = recv_until(ws, lambda e: e["type"] == "token" and e["i"] == 3)
        # socket gone mid-reply; generation keeps running server-side
        last_seq = first[-1]["seq"]
        with c.websocket_connect("/ws") as ws2:
            hello = handshake(ws2, sid, last_seq)
            assert hello["resumed"] is True and hello["session_id"] == sid and not hello["gap"]
            rest = recv_until(ws2, lambda e: e["type"] == "metrics")
        allev = first + rest
        assert [e["seq"] for e in allev] == list(range(1, len(allev) + 1))      # no gaps, no dupes
        tokens = "".join(e["text"] for e in allev if e["type"] == "token")
        assert tokens == next(e for e in rest if e["type"] == "turn_end")["reply"]


def test_unknown_session_starts_fresh_and_index_health_serve():
    with client() as c:
        with c.websocket_connect("/ws") as ws:
            h = handshake(ws, "does-not-exist", 7)
            assert h["resumed"] is False and h["session_id"] != "does-not-exist"
        assert "LIVEWIRE" in c.get("/").text
        health = c.get("/api/health").json()
        assert health["ok"] and health["brain"]["active"] == "local" and health["sessions"] == 1


def test_export_contains_turns_timings_and_degradations():
    with client() as c:
        with c.websocket_connect("/ws") as ws:
            sid = handshake(ws)["session_id"]
            ws.send_json({**CAPS, "mic": "denied"})
            ws.receive_json()
            ws.send_json({"type": "text_input", "text": "hello"})
            recv_until(ws, lambda e: e["type"] == "metrics")
        r = c.get(f"/api/sessions/{sid}/export")
        assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
        data = r.json()
        assert data["turns"][0]["user"] == "hello" and data["turns"][0]["metrics"]["ttft_ms"] is not None
        assert data["degradations"][0]["ladder"]["input"] == "typed"
        assert c.get("/api/sessions/nope/export").status_code == 404


def test_debug_drop_only_when_enabled():
    with client() as c:
        assert c.post("/api/debug/drop/x").status_code in (404, 405)
    with client(debug=True) as c, c.websocket_connect("/ws") as ws:
        sid = handshake(ws)["session_id"]
        assert c.post(f"/api/debug/drop/{sid}").json() == {"dropped": sid}
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()


@pytest.mark.anyio
async def test_browser_engine_link_save_restore_resume():
    """web.py (the Pyodide transport) on CPython: same gateway, saved session survives a 'reload'."""
    import asyncio
    import json

    import web

    got, saved = [], {}
    web.configure(lambda sid, data: saved.update({sid: data}))
    link = web.new_link(lambda m: got.append(json.loads(m)), lambda code, reason: None)
    link.send(json.dumps({"type": "hello"}))
    link.send(json.dumps({"type": "caps", "mic": "unknown", "asr": "unsupported", "tts": "unsupported"}))
    link.send(json.dumps({"type": "text_input", "text": "what is dns"}))
    for _ in range(200):
        if saved:
            break
        await asyncio.sleep(0.01)
    sid = got[0]["session_id"]
    assert got[0]["type"] == "session" and any(e["type"] == "turn_end" for e in got)
    link.close()
    web.gateway.manager.sessions.clear()                      # the page reloads: the engine starts empty
    assert web.restore(saved[sid]) == sid
    got.clear()
    link = web.new_link(lambda m: got.append(json.loads(m)), lambda code, reason: None)
    link.send(json.dumps({"type": "hello", "session_id": sid}))
    link.send(json.dumps({"type": "text_input", "text": "tell me more"}))
    for _ in range(200):
        if any(e["type"] == "turn_end" for e in got):
            break
        await asyncio.sleep(0.01)
    hello = got[0]
    assert hello["resumed"] and hello["turns"][0]["reply"].startswith("DNS is")
    assert hello["turns"][0]["metrics"]["ttft_ms"] is not None          # recorded timings, not recomputed
    follow = next(e for e in got if e["type"] == "turn_end")
    assert follow["turn_id"] == 2 and follow["reply"].startswith("Your device asks a resolver")  # context kept
    link.close()
    web.configure(None)
