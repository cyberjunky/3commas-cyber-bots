"""Cyberjunky's 3Commas bot helpers."""
import requests

API_URL = "https://api.assetfeed.com/api/v2"
DEFAULT_DAYS = 7
ALLOWED_DAYS = (3, 7, 14, 30, 90, 180, 365)


class AssetFeedError(Exception):
    """AssetFeed cannot be used now (key, rate limit, server or network)."""


def refusal_message(status, body):
    """Say why a request was refused and what to do, or None for other answers."""
    try:
        code = body["error"]["code"]
    except (KeyError, TypeError):
        code = None

    if status == 401 or code == "too_many_invalid_keys":
        return "AssetFeed: this key was not accepted, check ASSETFEED_API_KEY"
    if status == 403 and code == "tier_restricted":
        return "AssetFeed: this key does not include that many days, set days to 7 or fewer in assetfeed_mentions.ini"
    if status == 403:
        return "AssetFeed: this request was refused for this key"
    if status == 429:
        return "AssetFeed: this key has no requests left for now"
    return None


def assetfeed_request(apikey, name, params):
    """Call an AssetFeed endpoint and return its data, or None when it has none for this request."""

    try:
        result = requests.get(
            f"{API_URL}/{name}",
            params=params,
            headers={"Authorization": f"Bearer {apikey}"},
            timeout=(3.05, 30.0)
        )
    except requests.exceptions.RequestException as err:
        raise AssetFeedError(f"Request to AssetFeed failed: {err}") from err

    if result.status_code in (400, 404, 422):
        return None

    try:
        body = result.json()
    except ValueError:
        body = None

    refused = refusal_message(result.status_code, body)
    if refused:
        raise AssetFeedError(refused)

    try:
        if body["success"]:
            return body["data"]
        message = body["error"]["message"]
    except (KeyError, TypeError, ValueError):
        message = "unexpected answer"

    raise AssetFeedError(f"AssetFeed answered {result.status_code}: {message}")


def get_assetfeed_mentions(apikey, symbol, days=DEFAULT_DAYS):
    """Get the daily mention counts of a coin as {date: count}, or None if the coin is unknown."""

    coin = assetfeed_request(apikey, "get_crypto_details", {"identifier": symbol})
    if not coin:
        return None
    try:
        if coin["symbol"].upper() != symbol.upper():
            return None
    except (KeyError, TypeError, AttributeError) as err:
        raise AssetFeedError("AssetFeed answered with an unreadable coin") from err

    chart = assetfeed_request(
        apikey,
        "get_chart_data",
        {"class": "crypto", "identifier": symbol, "kind": "mentions", "days": days},
    )
    if not chart:
        return None

    # A day without a usable number is left out, it does not mean zero
    try:
        return {
            str(point["date"]): point["value"]
            for point in chart["series"]
            if type(point["value"]) is int and point["value"] >= 0
        }
    except (KeyError, TypeError) as err:
        raise AssetFeedError("AssetFeed answered with an unreadable series") from err
