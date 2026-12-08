import io
import json

from insurtech_gen.cdc_monitor import TopicStats, parse_debezium, percentile


def envelope(op, ts_ms, wrapped=False):
    body = {
        "before": None,
        "after": {"policy_id": "POL-1"},
        "op": op,
        "ts_ms": ts_ms + 50,
        "source": {"ts_ms": ts_ms, "db": "policyadmin", "table": "policies"},
    }
    return json.dumps({"schema": {}, "payload": body} if wrapped else body).encode()


def test_parse_debezium_variants():
    assert parse_debezium(envelope("u", 1000)) == ("u", 1000)
    assert parse_debezium(envelope("c", 2000, wrapped=True)) == ("c", 2000)
    assert parse_debezium(None) == ("tombstone", None)
    assert parse_debezium(b"not json") == (None, None)


def test_stats_lag_ignores_snapshot_reads_and_emits_emf():
    s = TopicStats()
    s.record("pas.public.policies", envelope("r", 0), now_ms=10_000_000)  # snapshot: no lag
    s.record("pas.public.policies", envelope("u", 9_000), now_ms=10_000)
    s.record("pas.public.policies", envelope("c", 8_000), now_ms=10_000)
    out = io.StringIO()
    report = s.flush(out)["pas.public.policies"]
    assert report["messages"] == 3 and report["ops"] == {"r": 1, "u": 1, "c": 1}
    assert report["lag_max_ms"] == 2000 and 1000 <= report["lag_p50_ms"] <= 2000
    emf = json.loads(out.getvalue().splitlines()[0])
    assert emf["_aws"]["CloudWatchMetrics"][0]["Namespace"] == "Insurtech/CDC"
    assert emf["Topic"] == "pas.public.policies"
    assert s.count == {}  # reset after flush


def test_percentile_edges():
    assert percentile([], 95) == 0.0
    assert percentile([5.0], 95) == 5.0
    assert 94 <= percentile([float(i) for i in range(1, 101)], 95) <= 96
