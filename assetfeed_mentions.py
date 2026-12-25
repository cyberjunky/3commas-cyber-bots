#!/usr/bin/env python3
"""Cyberjunky's 3Commas bot helpers."""
import argparse
import configparser
import os
import sys
import time
from pathlib import Path

from helpers.assetfeed import (
    ALLOWED_DAYS,
    DEFAULT_DAYS,
    AssetFeedError,
    get_assetfeed_mentions,
)
from helpers.logging import Logger, NotificationHandler
from helpers.misc import remove_prefix, wait_time_interval
from helpers.threecommas import (
    get_threecommas_account_marketcode,
    init_threecommas_api,
)

PROGRAM = Path(__file__).stem

# The counts are daily, so they are asked for again only after a day
CACHE_SECONDS = 24 * 60 * 60


def load_config(datadir):
    """Create default or load existing config file."""

    cfg = configparser.ConfigParser()
    if cfg.read(f"{datadir}/{PROGRAM}.ini"):
        return cfg

    cfg["settings"] = {
        "timezone": "Europe/Amsterdam",
        "timeinterval": 0,
        "debug": False,
        "logrotate": 7,
        "3c-apikey": "Your 3Commas API Key",
        "3c-apisecret": "Your 3Commas API Secret",
        "3c-apikey-path": "",
        "maxpairs": 10,
        "days": DEFAULT_DAYS,
        "notifications": False,
        "notify-urls": ["notify-url1"],
    }

    cfg["bot_12345"] = {
        "comment": "Just a description of the bot(s)",
    }

    with open(f"{datadir}/{PROGRAM}.ini", "w") as cfgfile:
        cfg.write(cfgfile)

    return None


def pair_coin(marketcode, pair):
    """Get the coin symbol of a 3Commas pair."""

    base, coin = pair.split("_", 1)

    # Futures pairs carry a suffix, see format_pair()
    if marketcode == "binance_futures" and coin.endswith(base):
        return coin[:-len(base)]
    if coin.endswith("-PERP"):
        return coin[:-len("-PERP")]

    return coin


def report_bot_mentions(logger, apikey, thebot, marketcode, maxpairs, days, cache):
    """List the pairs of a bot, most mentioned coin first."""

    pairs = thebot["pairs"]
    mentions = {}
    unknown = []

    for pair in pairs[:maxpairs]:
        coin = pair_coin(marketcode, pair)
        if coin not in cache:
            cache[coin] = get_assetfeed_mentions(apikey, coin, days)

        if cache[coin] is None:
            unknown.append(pair)
        else:
            mentions[pair] = cache[coin]

    # Every pair is compared on the same day: the latest one which has arrived
    day = max((date for series in mentions.values() for date in series), default=None)

    ranked = sorted(
        (pair for pair in mentions if day in mentions[pair]),
        key=lambda pair: (-mentions[pair][day], pair),
    )
    nonumber = [pair for pair in mentions if day not in mentions[pair]]

    name = thebot["name"]
    if ranked:
        logger.info(f"AssetFeed mentions on {day} for the pairs of bot '{name}', most mentioned first:", True)
        for rank, pair in enumerate(ranked, start=1):
            coin = pair_coin(marketcode, pair).lower()
            numbers = mentions[pair].values()
            average = round(sum(numbers) / len(numbers))
            logger.info(
                f"{rank}. {pair} ({coin}): {mentions[pair][day]}, "
                f"average {average} over {len(numbers)} days", True
            )
    else:
        logger.info(f"No AssetFeed mention counts for the pairs of bot '{name}'", True)

    if nonumber:
        missing = f"No number for {day}" if day else "No numbers in the last days"
        logger.info(f"{missing}: {', '.join(nonumber)}", True)
    if unknown:
        logger.info(f"Not found on AssetFeed: {', '.join(unknown)}", True)
    if pairs[maxpairs:]:
        logger.info(f"Not checked (maxpairs = {maxpairs}): {', '.join(pairs[maxpairs:])}", True)


def report_bots(logger, api, config, apikey, days, cache):
    """Run the report for every configured bot."""

    maxpairs = config.getint("settings", "maxpairs", fallback=10)

    for section in config.sections():
        # Each section is a bot
        if not section.startswith("bot_"):
            continue

        botid = remove_prefix(section, "bot_")
        boterror, botdata = api.request(entity="bots", action="show", action_id=str(botid))
        if not botdata:
            logger.error(
                f"Error occurred fetching bot '{botid}': {(boterror or {}).get('msg', 'unknown error')}"
            )
            continue

        marketcode = get_threecommas_account_marketcode(logger, api, botdata["account_id"])
        if not marketcode:
            continue

        report_bot_mentions(logger, apikey, botdata, marketcode, maxpairs, days, cache)


def main(argv=None):
    """Start application."""

    parser = argparse.ArgumentParser(description="Cyberjunky's 3Commas bot helper.")
    parser.add_argument(
        "-d", "--datadir", help="directory to use for config and logs files", type=str
    )
    args = parser.parse_args(argv)
    datadir = args.datadir if args.datadir else os.getcwd()

    # Create or load configuration file
    config = load_config(datadir)
    if not config:
        # Initialise temp logging
        logger = Logger(datadir, PROGRAM, None, 7, False, False)
        logger.info(
            f"Created example config file '{datadir}/{PROGRAM}.ini', edit it and restart the program"
        )
        sys.exit(0)

    # Handle timezone
    if hasattr(time, "tzset"):
        os.environ["TZ"] = config.get("settings", "timezone", fallback="Europe/Amsterdam")
        time.tzset()

    # Init notification handler
    notification = NotificationHandler(
        PROGRAM,
        config.getboolean("settings", "notifications"),
        config.get("settings", "notify-urls"),
    )

    # Initialise logging
    logger = Logger(
        datadir,
        PROGRAM,
        notification,
        int(config.get("settings", "logrotate", fallback=7)),
        config.getboolean("settings", "debug"),
        config.getboolean("settings", "notifications"),
    )

    logger.info(f"Loaded configuration from '{datadir}/{PROGRAM}.ini'")

    apikey = os.environ.get("ASSETFEED_API_KEY")
    if not apikey:
        logger.error("Set the environment variable ASSETFEED_API_KEY to your AssetFeed API key")
        notification.send_notification()
        sys.exit(1)

    # Initialize 3Commas API
    api = init_threecommas_api(logger, config)
    if not api:
        sys.exit(1)

    cache = {}
    cached_at = 0
    cached_days = None

    while True:
        # Reload config file to catch changes
        config = load_config(datadir)

        days = config.get("settings", "days", fallback=str(DEFAULT_DAYS)).strip()
        if days not in [str(allowed) for allowed in ALLOWED_DAYS]:
            logger.error(
                f"days in {PROGRAM}.ini must be one of {', '.join(map(str, ALLOWED_DAYS))}"
            )
            notification.send_notification()
            sys.exit(1)

        if int(days) != cached_days or time.time() - cached_at >= CACHE_SECONDS:
            cache = {}
            cached_at = time.time()
            cached_days = int(days)

        try:
            report_bots(logger, api, config, apikey, cached_days, cache)
        except AssetFeedError as err:
            logger.error(str(err))

        timeint = int(config.get("settings", "timeinterval"))
        if not wait_time_interval(logger, notification, timeint):
            break


if __name__ == "__main__":
    main()
