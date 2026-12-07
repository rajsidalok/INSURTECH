import io
import json

from insurtech_gen.model import CITIES, haversine_km, home_city, other_city, stable_int
from insurtech_gen.sinks import FileStore, KinesisSink, StdoutSink, sign_webhook, verify_webhook


def test_home_city_is_deterministic_and_other_city_differs():
    for i in range(200):
        vid = f"VEH-{i:012d}"
        assert home_city(vid) == home_city(vid)
        assert other_city(vid) != home_city(vid)
    assert stable_int("abc") == stable_int("abc")


def test_location_mismatch_is_far():
    vid = "VEH-ABCDEF123456"
    h, o = home_city(vid), other_city(vid)
    assert haversine_km(h.lat, h.lon, o.lat, o.lon) > 100
    assert len({c.name for c in CITIES}) == len(CITIES)


def test_webhook_signature_roundtrip_and_tamper():
    body = b'{"event_id":"evt_1"}'
    header = sign_webhook("s3cret", body, 1_700_000_000)
    assert verify_webhook("s3cret", body, header, now=1_700_000_010)
    assert not verify_webhook("s3cret", body + b" ", header, now=1_700_000_010)
    assert not verify_webhook("wrong", body, header, now=1_700_000_010)
    assert not verify_webhook("s3cret", body, header, now=1_700_009_999)  # replay outside tolerance
    assert not verify_webhook("s3cret", body, "garbage")


def test_stdout_sink_writes_json_lines():
    out = io.StringIO()
    StdoutSink(out).send([{"a": 1}, {"b": 2}])
    assert [json.loads(line) for line in out.getvalue().splitlines()] == [{"a": 1}, {"b": 2}]


class FakeKinesis:
    def __init__(self, fail_first: int) -> None:
        self.calls = []
        self.fail_first = fail_first

    def put_records(self, StreamName, Records):  # noqa: N803 (boto3 signature)
        self.calls.append(len(Records))
        results = [{"ErrorCode": "ProvisionedThroughputExceededException"}] * min(self.fail_first, len(Records))
        results += [{"SequenceNumber": "1"}] * (len(Records) - len(results))
        self.fail_first = 0
        return {"FailedRecordCount": sum("ErrorCode" in r for r in results), "Records": results}


def test_kinesis_sink_batches_and_retries_only_failed():
    fake = FakeKinesis(fail_first=3)
    sink = KinesisSink("s", partition_key="vehicle_id", client=fake)
    sink.send([{"vehicle_id": f"V{i}"} for i in range(1200)])
    assert fake.calls == [500, 3, 500, 200]


def test_file_store_local(tmp_path):
    path = FileStore(str(tmp_path)).put("a/b/c.csv", b"x")
    assert (tmp_path / "a/b/c.csv").read_bytes() == b"x"
    assert path.endswith("c.csv")
