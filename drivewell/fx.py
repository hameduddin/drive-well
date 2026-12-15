"""Currency conversion through Frankfurter (no key; cached daily): the European Central Bank's reference rates where it has
them, and for the other currencies Frankfurter's average of central banks and other official sources."""

from __future__ import annotations

from . import cache, config, http

# the ones the European Central Bank publishes a rate for
ECB = ("AUD", "BRL", "CAD", "CHF", "CNY", "CZK", "DKK", "EUR", "GBP", "HKD", "HUF", "IDR", "ILS", "INR", "ISK", "JPY", "KRW", "MXN", "MYR",
       "NOK", "NZD", "PHP", "PLN", "RON", "SEK", "SGD", "THB", "TRY", "USD", "ZAR")


class FXError(ValueError):
    pass


def _url() -> str:
    return config.env("FX_URL", "https://api.frankfurter.dev/v1/latest")


def _wide_url() -> str:
    return config.env("FX_WIDE_URL", "https://api.frankfurter.dev/v2/rates")


def rates(force: bool = False) -> dict:
    def fetch():
        data = http.get_json(_url(), {"base": "USD"})
        if not isinstance(data, dict) or not isinstance(data.get("rates"), dict) or not data["rates"]:
            raise http.FetchError("Frankfurter returned no rates")
        try:
            parsed = {str(k): float(v) for k, v in data["rates"].items()}
        except (TypeError, ValueError) as e:
            raise http.FetchError("Frankfurter returned unreadable rates") from e
        return {"date": data.get("date"), "rates": {**parsed, "USD": 1.0}}
    return cache.cached("fx-usd", cache.DAY, fetch, force=force)


def wide_rates(force: bool = False) -> dict:
    """The same for nearly every currency."""
    def fetch():
        data = http.get_json(_wide_url(), {"base": "USD"})
        if not isinstance(data, list):
            raise http.FetchError("Frankfurter returned no rates")
        found = {}
        dates = []
        for x in data:
            if not isinstance(x, dict):
                continue
            if x.get("date"):
                dates.append(str(x["date"]))
            if x.get("rate") not in (None, "") and x.get("quote"):
                try:
                    found[str(x["quote"])] = float(x["rate"])
                except (TypeError, ValueError):
                    continue
        if not found:
            raise http.FetchError("Frankfurter returned no rates")
        return {"date": max(dates) if dates else "", "rates": {**found, "USD": 1.0}}
    return cache.cached("fx-usd-wide", cache.DAY, fetch, force=force)


def official(*codes: str) -> bool:
    """Whether the ECB has a rate for all of these."""
    return all(c.upper() in ECB for c in codes)


def convert(amount: float, frm: str, to: str) -> float:
    if not frm or not to or frm.upper() == to.upper():
        return amount
    a, b = frm.upper(), to.upper()
    table = (rates() if official(a, b) else wide_rates())["rates"]      # both sides from one table, so they fit together
    if a not in table or b not in table:
        raise FXError(f"no exchange rate for {a if a not in table else b}")
    return amount / table[a] * table[b]
