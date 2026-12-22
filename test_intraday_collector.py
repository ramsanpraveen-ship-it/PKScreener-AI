from datetime import date
import json

import pytest

from scripts.collect_intraday_history import collect, merge_candles


def sample_candle(timestamp="2026-12-14T04:00:00Z"):
    return {"timestamp": timestamp, "open": 100, "high": 102,
            "low": 99, "close": 101, "volume": 1200}


def test_merge_is_idempotent_and_normalizes_to_exchange_timezone(tmp_path):
    archive = tmp_path / "NSE_TEST_5minute.csv"
    assert merge_candles(archive, [sample_candle()]) == 1
    assert merge_candles(archive, [sample_candle()]) == 1
    text = archive.read_text()
    assert text.count("2026-12-14T09:30:00+05:30") == 1
    assert "kite_historical_unverified" in text


def test_merge_rejects_impossible_ohlc(tmp_path):
    bad = sample_candle()
    bad["high"] = 99.5
    with pytest.raises(ValueError, match="impossible"):
        merge_candles(tmp_path / "bad.csv", [bad])


def test_collection_manifest_keeps_history_unverified_and_merges_chunks(tmp_path):
    class Response:
        status_code = 200

        def json(self):
            return {"status": "INGESTED", "source": "kite_connect",
                    "candles": [sample_candle()]}

    class Session:
        def __init__(self):
            self.calls = []

        def post(self, url, **kwargs):
            self.calls.append((url, kwargs))
            return Response()

    session = Session()
    from unittest.mock import patch

    with patch("scripts.collect_intraday_history.requests.Session", return_value=session):
        manifest = collect("http://127.0.0.1:8000", "test-token", ["TEST"],
                           date(2026, 12, 14), date(2026, 12, 14), tmp_path,
                           delay_seconds=0)
    assert manifest["backtest_eligible"] is False
    assert manifest["point_in_time_universe_verified"] is False
    assert manifest["candle_rows_written"] == {"TEST": 1}
    assert len(session.calls) == 1
    stored = json.loads((tmp_path / "collection_manifest.json").read_text())
    assert stored["live_orders_enabled"] is False
