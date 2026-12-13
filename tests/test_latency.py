import pytest

from livewire.latency import ServerTimeline, merge_turn_metrics, percentile, server_metrics, session_summary


def test_percentile_hand_checked():
    xs = [10, 20, 30, 40]
    assert percentile(xs, 50) == 25.0                 # rank 1.5 -> 20 + 0.5*10
    assert percentile(xs, 95) == pytest.approx(38.5)  # rank 2.85 -> 30 + 0.85*10
    assert percentile([7], 95) == 7
    assert percentile([], 50) is None
    assert percentile([3, 1, 2], 0) == 1 and percentile([3, 1, 2], 100) == 3


def test_server_metrics_hand_checked():
    m = server_metrics(received=100.0, first_token=130.0, first_sentence=150.0, last_token=230.0, tokens=14)
    assert m["ttft_ms"] == 30.0
    assert m["first_sentence_ms"] == 50.0
    assert m["gen_ms"] == 130.0
    assert m["stream_ms"] == 100.0
    assert m["tokens_per_s"] == 130.0          # 13 gaps in 0.1 s
    assert server_metrics(0.0, 5.0, None, 5.0, 1)["tokens_per_s"] is None


def test_timeline_uses_injected_clock():
    ticks = iter([1000.0, 1004.0, 1005.0, 1006.0, 1010.0])
    tl = ServerTimeline(clock=lambda: next(ticks))
    tl.mark_received(); tl.mark_token(); tl.mark_sentence(); tl.mark_token(); tl.mark_token()
    m = tl.metrics()
    assert (m["ttft_ms"], m["first_sentence_ms"], m["gen_ms"], m["tokens"]) == (4.0, 5.0, 10.0, 3)
    assert m["tokens_per_s"] == pytest.approx(333.3, abs=0.1)   # 2 gaps in 6 ms


def test_merge_voice_turn_waterfall_and_budget():
    server = server_metrics(0.0, 2.0, 3.0, 12.0, 11)
    m = merge_turn_metrics(server, modality="voice", asr_ms=300.0, client_ttft_ms=5.0,
                           tts_start_ms=250.0, e2e_ms=550.0)
    assert m["within_budget"] is True and m["transport_ms"] == 3.0
    assert m["waterfall"] == [
        {"stage": "asr", "start": 0.0, "end": 300.0},
        {"stage": "ttft", "start": 300.0, "end": 305.0},
        {"stage": "stream", "start": 305.0, "end": 315.0},
        {"stage": "tts", "start": 300.0, "end": 550.0},
    ]


def test_merge_typed_turn_ignores_asr_and_fails_budget():
    m = merge_turn_metrics(server_metrics(0.0, 1.0, 1.0, 1.0, 1), modality="typed", asr_ms=999.0, e2e_ms=812.0)
    assert m["asr_ms"] is None and m["within_budget"] is False
    assert [s["stage"] for s in m["waterfall"]] == ["ttft"]


def test_session_summary_counts_only_measured():
    rows = [
        merge_turn_metrics(server_metrics(0, 10, 10, 20, 5), modality="typed", e2e_ms=100.0),
        merge_turn_metrics(server_metrics(0, 20, 20, 40, 5), modality="typed", e2e_ms=900.0),
        merge_turn_metrics(server_metrics(0, 30, 30, 60, 5), modality="typed"),
    ]
    s = session_summary(rows)
    assert s["ttft_ms"] == {"n": 3, "p50": 20.0, "p95": 29.0}
    assert s["e2e_ms"]["n"] == 2 and s["asr_ms"]["n"] == 0
    assert s["budget"] == {"target_ms": 800.0, "judged": 2, "passed": 1}
