import json
import struct
import zlib
import pytest
from bench import version


def test_sources(tmp_path):
    from bench.analytics import source

    m = dict(
        id="a", status="completed", meta={"harness": {"protocol_version": version.PROTOCOL_VERSION}}
    )
    f = tmp_path / "matches.jsonl"
    f.write_text(json.dumps(m) + "\n" + json.dumps(dict(m, id="b", status="archived")))
    assert [r["id"] for r in source.rows(tmp_path)["main"] if source.eligible(r)] == ["a"]
    f.write_text(json.dumps(dict(m, id="../x")))
    with pytest.raises(ValueError):
        source.rows(tmp_path)


def test_frames():
    from bench.analytics import source

    b = zlib.compress(b'{"state":{}}')
    data = struct.pack("<I", len(b)) + b
    assert list(source.decode(data)) == [{"state": {}}]
    with pytest.raises(ValueError):
        list(source.decode(data[:-1]))
