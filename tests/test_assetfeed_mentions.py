"""Tests for assetfeed_mentions.py. No network: AssetFeed and 3Commas replies are faked."""
import configparser
import datetime
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import assetfeed_mentions  # noqa: E402

# Seven days, the last one being the day before yesterday
LAST_DAY = datetime.date.today() - datetime.timedelta(days=2)
DAYS = [(LAST_DAY - datetime.timedelta(days=offset)).isoformat() for offset in range(6, -1, -1)]

COINS = {"BTC": "Bitcoin", "ETH": "Ethereum", "ADA": "Cardano", "WBTC": "Wrapped Bitcoin"}


class FakeResponse:
    """The part of requests.Response the helper uses."""

    def __init__(self, status_code, body):
        self.status_code = status_code
        self.body = body

    def json(self):
        if self.body is None:
            raise ValueError("not JSON")
        return self.body


def ok(data):
    return FakeResponse(200, {"success": True, "data": data})


def fail(status_code, message):
    return FakeResponse(status_code, {"success": False, "error": {"code": "x", "message": message}})


class FakeAssetFeed:
    """Answers get_crypto_details and get_chart_data from a dict of series."""

    def __init__(self, series):
        self.series = series
        self.calls = []
        self.override = {}

    def get(self, url, params=None, headers=None, timeout=None):
        name = url.rsplit("/", 1)[-1]
        self.calls.append((name, dict(params), dict(headers)))
        identifier = params["identifier"]

        if identifier in self.override:
            return self.override[identifier]

        if name == "get_crypto_details":
            if identifier not in COINS:
                return fail(404, "Not found")
            return ok({"symbol": identifier, "name": COINS[identifier]})

        values = self.series[identifier]
        days = DAYS[-len(values):]
        return ok({"series": [{"date": day, "value": value} for day, value in zip(days, values)]})


class MentionsTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.datadir = self.tmp.name
        self.pairs = ["USDT_ADA", "USDT_BTC", "USDT_ETH"]
        self.marketcode = "binance"
        self.commas_calls = []
        self.feed = FakeAssetFeed({
            "BTC": [500, 500, 500, 500, 500, 500, 900],
            "ETH": [100, 100, 100, 100, 100, 100, 400],
            "ADA": [9000, 9000, 9000, 9000, 9000, 9000, 70],
            "WBTC": [1, 1, 1, 1, 1, 1, 5],
        })
        self.env = {"ASSETFEED_API_KEY": "test-key"}

    def tearDown(self):
        self.close_log()
        self.tmp.cleanup()

    @staticmethod
    def close_log():
        """The helpers' Logger adds handlers to the root logger on every start."""
        root = logging.getLogger()
        for handler in list(root.handlers):
            handler.close()
            root.removeHandler(handler)

    def write_config(self, maxpairs=10, days=None, timeinterval=0):
        cfg = configparser.ConfigParser()
        cfg["settings"] = {
            "timezone": "Europe/Amsterdam", "timeinterval": timeinterval, "debug": False, "logrotate": 7,
            "3c-apikey": "k", "3c-apisecret": "s", "3c-apikey-path": "",
            "maxpairs": maxpairs, "notifications": False, "notify-urls": '["x"]',
        }
        if days is not None:
            cfg["settings"]["days"] = str(days)
        cfg["bot_123"] = {"comment": "test bot"}
        with open(f"{self.datadir}/assetfeed_mentions.ini", "w") as cfgfile:
            cfg.write(cfgfile)

    def commas_request(self, entity, action="", action_id=None, **kwargs):
        self.commas_calls.append((entity, action))
        if (entity, action) == ("bots", "show"):
            return {}, {"id": 123, "name": "My bot", "account_id": 7, "pairs": self.pairs}
        if (entity, action) == ("accounts", "account_info"):
            return {}, {"market_code": self.marketcode}
        raise AssertionError(f"unexpected 3Commas call {entity} {action}")

    def run_helper(self):
        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch("helpers.assetfeed.requests.get", self.feed.get), \
                mock.patch("py3cw.request.Py3CW.request", new=lambda _api, **kw: self.commas_request(**kw)), \
                mock.patch("time.sleep"):
            try:
                assetfeed_mentions.main(["-d", self.datadir])
            except SystemExit:
                pass
        self.close_log()
        log = Path(self.datadir) / "logs" / "assetfeed_mentions.log"
        text = log.read_text(encoding="utf-8")
        log.unlink()
        return text

    def ranking(self, log):
        return [line.split(" - INFO - ")[1] for line in log.splitlines()
                if " - INFO - " in line and line.split(" - INFO - ")[1][:1].isdigit()
                and ". " in line.split(" - INFO - ")[1]]

    def test_sorts_bot_pairs_by_mentions_on_latest_day(self):
        self.write_config()
        log = self.run_helper()

        self.assertIn(f"AssetFeed mentions on {LAST_DAY.isoformat()}", log)
        self.assertEqual(
            self.ranking(log),
            [
                "1. USDT_BTC (btc): 900, average 557 over 7 days",
                "2. USDT_ETH (eth): 400, average 143 over 7 days",
                "3. USDT_ADA (ada): 70, average 7724 over 7 days",
            ],
        )

    def test_asks_for_seven_days_with_the_key_from_the_environment(self):
        self.write_config()
        self.run_helper()

        charts = [params for name, params, _ in self.feed.calls if name == "get_chart_data"]
        self.assertEqual(len(charts), 3)
        for params in charts:
            self.assertEqual((params["class"], params["kind"], params["days"]), ("crypto", "mentions", 7))
        self.assertEqual(sorted(params["identifier"] for params in charts), ["ADA", "BTC", "ETH"])
        for _, _, headers in self.feed.calls:
            self.assertEqual(headers["Authorization"], "Bearer test-key")

    def test_only_reads_from_3commas(self):
        self.write_config()
        self.run_helper()

        self.assertEqual(set(self.commas_calls), {("bots", "show"), ("accounts", "account_info")})

    def test_null_or_missing_day_is_not_zero(self):
        self.feed.series["ETH"] = [100, 100, 100, 100, 100, 100, None]
        self.write_config()
        original = self.feed.get

        def get(url, params=None, headers=None, timeout=None):
            if url.endswith("/get_chart_data") and params["identifier"] == "ADA":
                return ok({"series": [{"date": day, "value": 50} for day in DAYS[:-1]]})
            return original(url, params=params, headers=headers, timeout=timeout)

        self.feed.get = get
        log = self.run_helper()

        self.assertEqual(self.ranking(log), ["1. USDT_BTC (btc): 900, average 557 over 7 days"])
        self.assertIn(f"No number for {LAST_DAY.isoformat()}: USDT_ADA, USDT_ETH", log)

    def test_unusable_count_is_left_out(self):
        for bad in ("700", float("inf"), float("nan"), -5, True, 1.5):
            self.feed.series["ADA"] = [70] * 6 + [bad]
            self.write_config()
            log = self.run_helper()

            self.assertEqual(self.ranking(log), [
                "1. USDT_BTC (btc): 900, average 557 over 7 days",
                "2. USDT_ETH (eth): 400, average 143 over 7 days",
            ])
            self.assertIn(f"No number for {LAST_DAY.isoformat()}: USDT_ADA", log)

    def test_unreadable_answer_is_reported(self):
        for override in (ok({"name": "no symbol"}), ok({"symbol": 5}), ok("text")):
            self.feed.override["ADA"] = override
            self.write_config()
            log = self.run_helper()

            self.assertIn("AssetFeed answered with an unreadable coin", log)

        del self.feed.override["ADA"]
        get = self.feed.get
        for series in ({}, {"series": None}, {"series": [{"date": LAST_DAY.isoformat()}]}):
            def broken(url, params=None, headers=None, timeout=None, series=series):
                if url.endswith("get_chart_data"):
                    return ok(series or {"unit": "x"})
                return get(url, params, headers, timeout)

            self.feed.get = broken
            self.write_config()
            log = self.run_helper()

            self.assertIn("AssetFeed answered with an unreadable series", log)

    def test_unknown_coin_is_skipped(self):
        self.pairs = ["USDT_NOPE", "USDT_BTC"]
        self.write_config()
        log = self.run_helper()

        self.assertEqual(self.ranking(log), ["1. USDT_BTC (btc): 900, average 557 over 7 days"])
        self.assertIn("Not found on AssetFeed: USDT_NOPE", log)

    def test_rejected_ticker_does_not_stop_the_run(self):
        for status in (400, 422):
            self.feed.override["ADA"] = fail(status, "Unknown identifier")
            self.write_config()
            log = self.run_helper()

            self.assertEqual(self.ranking(log)[-2:], [
                "1. USDT_BTC (btc): 900, average 557 over 7 days",
                "2. USDT_ETH (eth): 400, average 143 over 7 days",
            ])
            self.assertIn("Not found on AssetFeed: USDT_ADA", log)

    def test_another_coin_under_the_same_answer_is_not_used(self):
        self.feed.override["ETH"] = ok({"symbol": "ETHX", "name": "other"})
        self.write_config()
        log = self.run_helper()

        self.assertIn("Not found on AssetFeed: USDT_ETH", log)

    def test_api_error_stops_the_run_without_a_list(self):
        self.feed.override["BTC"] = fail(429, "Too many requests")
        self.write_config()
        log = self.run_helper()

        self.assertIn("AssetFeed: this key has no requests left for now", log)
        self.assertEqual(self.ranking(log), [])
        self.assertEqual([p["identifier"] for _, p, _ in self.feed.calls][-1], "BTC")

    def test_refused_requests_say_what_to_do(self):
        cases = [
            (401, "invalid_api_key", "this key was not accepted, check ASSETFEED_API_KEY"),
            (403, "tier_restricted", "this key does not include that many days, set days to 7 or fewer"),
            (403, None, "this request was refused for this key"),
            (429, "credits_exhausted", "this key has no requests left for now"),
            (429, "insufficient_credits", "this key has no requests left for now"),
            (429, "rate_limited", "this key has no requests left for now"),
            (429, "too_many_invalid_keys", "this key was not accepted"),
        ]
        for status, code, expected in cases:
            body = {"error": "account_blocked"} if code is None else \
                {"success": False, "error": {"code": code, "message": "x"}}
            self.feed.override["BTC"] = FakeResponse(status, body)
            self.write_config()
            log = self.run_helper()

            self.assertIn(f"AssetFeed: {expected}", log, code)
            self.assertEqual(self.ranking(log), [], code)

    def test_days_can_be_raised_in_the_config(self):
        self.write_config(days=90)
        self.run_helper()

        charts = [params for name, params, _ in self.feed.calls if name == "get_chart_data"]
        self.assertEqual({params["days"] for params in charts}, {90})

    def test_unsupported_days_value_is_reported_without_a_request(self):
        for days in (10, "week"):
            self.write_config(days=days)
            log = self.run_helper()

            self.assertIn("days in assetfeed_mentions.ini must be one of", log)
            self.assertEqual(self.feed.calls, [])

    def test_repeated_lists_reuse_the_numbers_for_a_day(self):
        self.write_config(timeinterval=3600)
        waits = []

        def wait(logger, notification, interval, notify=True):
            waits.append(interval)
            return len(waits) < 3

        with mock.patch("assetfeed_mentions.wait_time_interval", wait):
            self.run_helper()

        self.assertEqual(len(waits), 3)
        self.assertEqual(len(self.feed.calls), 6)

    def test_answer_that_is_not_json_is_reported(self):
        self.feed.override["ADA"] = FakeResponse(200, None)
        self.write_config()
        log = self.run_helper()

        self.assertIn("AssetFeed answered 200", log)
        self.assertEqual(self.ranking(log), [])

    def test_missing_key_is_reported_and_nothing_is_requested(self):
        self.env = {}
        self.write_config()
        log = self.run_helper()

        self.assertIn("ASSETFEED_API_KEY", log)
        self.assertEqual(self.feed.calls, [])

    def test_futures_pair_suffix_is_removed(self):
        self.marketcode = "binance_futures"
        self.pairs = ["USDT_BTCUSDT", "USDT_ETHUSDT"]
        self.write_config()
        log = self.run_helper()

        self.assertEqual(self.ranking(log), [
            "1. USDT_BTCUSDT (btc): 900, average 557 over 7 days",
            "2. USDT_ETHUSDT (eth): 400, average 143 over 7 days",
        ])

    def test_spot_coin_ending_with_the_base_keeps_its_name(self):
        self.pairs = ["BTC_WBTC"]
        self.write_config()
        log = self.run_helper()

        self.assertEqual(self.ranking(log), ["1. BTC_WBTC (wbtc): 5, average 2 over 7 days"])

    def test_maxpairs_limits_the_requests(self):
        self.write_config(maxpairs=2)
        log = self.run_helper()

        self.assertEqual(len(self.ranking(log)), 2)
        self.assertEqual(len(self.feed.calls), 4)
        self.assertIn("Not checked (maxpairs = 2): USDT_ETH", log)

    def test_first_run_creates_an_example_config(self):
        log = self.run_helper()

        self.assertIn("Created example config file", log)
        self.assertEqual(self.feed.calls, [])
        ini = (Path(self.datadir) / "assetfeed_mentions.ini").read_text()
        self.assertIn("maxpairs = 10", ini)
        self.assertIn("days = 7", ini)


if __name__ == "__main__":
    unittest.main()
