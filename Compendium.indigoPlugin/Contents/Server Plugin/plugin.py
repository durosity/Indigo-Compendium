#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Compendium Plugin
# Author: Durosity

import indigo
import requests
import time
import hashlib
import random
import json
import os
import math
import calendar
import threading
import re
from datetime import datetime, timedelta, timezone, date
try:
    from zoneinfo import ZoneInfo
except ImportError:  # very old Python — fall back to UTC only
    ZoneInfo = None

# CONSTANTS
API_ROOT         = "https://api.api-ninjas.com"
MIN_REFRESH_MINS = 5
MAX_SHOWN_IDS    = 500  # cap per-content-type dedup memory

# Hard ceiling on API calls a single refresh may make (first call + at most
# one retry). Previously this was 5, and every failure or duplicate burned
# another billed call.
MAX_CALLS_PER_REFRESH = 2

# Ignore Send Status Request if the device refreshed less than this long ago.
STATUS_REQUEST_DEBOUNCE_SECS = 60

# Call sources, for the per-source usage breakdown
SRC_AUTO, SRC_START, SRC_ACTION, SRC_STATUS, SRC_RETRY = (
    "auto", "start", "action", "status", "retry",
)
SRC_MANUAL_SET = "manual"

# Time zones offered for the reset time. API Ninjas don't document theirs,
# so the user can pick whichever matches what they see on the dashboard.
RESET_TIMEZONES = (
    ("UTC",                 "UTC"),
    ("Europe/London",       "UK time (GMT/BST)"),
    ("America/New_York",    "US Eastern (ET)"),
    ("America/Los_Angeles", "US Pacific (PT)"),
)

SOURCE_LABELS = {
    SRC_MANUAL_SET: "set manually",
    SRC_AUTO: "auto", SRC_START: "device start", SRC_ACTION: "Refresh action",
    SRC_STATUS: "status request", SRC_RETRY: "retries",
}

# Headers that vendors commonly use to expose rate-limit info. API Ninjas
# doesn't officially document any, but if they (or a future proxy) start
# emitting one of these, we'll surface it in the log.
RATE_LIMIT_HEADER_HINTS = (
    "ratelimit", "rate-limit", "x-api-calls", "x-api-quota",
    "x-requests-remaining", "x-rate-remaining",
)

# Map device type IDs to (endpoint, current-state key, dedup-set attr)
DEVICE_TYPE_MAP = {
    "jokeDevice":     ("jokes",            "current_joke",    "shown_joke_ids"),
    "factDevice":     ("facts",            "current_fact",    "shown_fact_ids"),
    "riddleDevice":   ("riddles",          "current_content", "shown_riddle_ids"),
    "quoteDevice":    ("quotes",           "current_content", "shown_quote_ids"),
    "triviaDevice":   ("trivia",           "current_content", "shown_trivia_ids"),
    "historyDevice":  ("historicalevents", "current_content", "shown_history_ids"),
    "cocktailDevice": ("cocktail",         "current_content", "shown_cocktail_ids"),
    "adviceDevice":       ("advice",       "current_content", "shown_advice_ids"),
    "dadJokeDevice":      ("dadjokes",     "current_content", "shown_dadjoke_ids"),
    "wordOfTheDayDevice": ("randomword",   "current_content", "shown_word_ids"),
    "horoscopeDevice":    ("horoscope",    "current_content", "shown_horoscope_ids"),
    "dayInHistoryDevice": ("dayinhistory", "current_content", "shown_dayinhistory_ids"),
}

# Endpoints that don't live under /v1/<content_type>
ENDPOINT_PATHS = {
    "randomword": "v2/randomword",
}

# Devices refreshed once a day at a set hour instead of on an interval
DAILY_DEVICES = ("wordOfTheDayDevice", "horoscopeDevice", "dayInHistoryDevice")
DEFAULT_DAILY_HOUR = 9        # after midnight US Pacific, so "today" is today
DAILY_RETRY_MINS   = 60       # wait between attempts after a failure
MAX_STALE_RETRIES  = 3        # tries per day if the API hasn't rolled over yet

# Calls one refresh normally costs, for Distribute Calls' reservation
CALLS_PER_REFRESH_EST = {"wordOfTheDayDevice": 2}

# Endpoints whose results don't repeat meaningfully, so dedup is skipped
NO_DEDUP = ("horoscope",)

# Endpoints whose results are fixed for the day; a retry can't give anything new
DATE_FIXED = ("historicalevents", "dayinhistory", "horoscope")

ZODIAC_SIGNS = ("aries", "taurus", "gemini", "cancer", "leo", "virgo", "libra",
                "scorpio", "sagittarius", "capricorn", "aquarius", "pisces")

# Device types that pair a question/main item with an answer/details — these
# get the answer-history rotation alongside their text history.
DEVICES_WITH_ANSWERS = ("riddleDevice", "triviaDevice", "cocktailDevice", "wordOfTheDayDevice")

# Cocktail endpoint requires at least one search parameter. To approximate
# "random cocktail of the day", we rotate through common spirits — each
# returns up to 10 cocktails containing that ingredient.
COCKTAIL_SEARCH_SPIRITS = (
    "vodka", "gin", "rum", "tequila", "whiskey", "bourbon",
    "brandy", "vermouth", "campari", "champagne",
)

################################################################################
def _as_bool(value, default=False):
    """Indigo checkbox values can come back as 'true'/'false' strings.
    Coerce safely to a real bool."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() == "true"
    if value is None:
        return default
    return bool(value)

################################################################################
class Plugin(indigo.PluginBase):

    def __init__(self, plugin_id, plugin_display_name, plugin_version, plugin_prefs):
        super(Plugin, self).__init__(plugin_id, plugin_display_name, plugin_version, plugin_prefs)
        self.debug   = _as_bool(plugin_prefs.get("debugLogging", False))
        self.api_key = (plugin_prefs.get("apiKey", "") or "").strip()

        # Per-content-type dedup sets so content types don't cross-contaminate.
        self.shown_joke_ids     = set()
        self.shown_fact_ids     = set()
        self.shown_riddle_ids   = set()
        self.shown_quote_ids    = set()
        self.shown_trivia_ids   = set()
        self.shown_history_ids  = set()
        self.shown_cocktail_ids = set()
        self.shown_advice_ids       = set()
        self.shown_dadjoke_ids      = set()
        self.shown_word_ids         = set()
        self.shown_horoscope_ids    = set()
        self.shown_dayinhistory_ids = set()
        self._stale_tries = {}   # (dev.id, date) -> attempts that got yesterday's content

        # Usage counter lives in its own JSON file, written on every call.
        # It used to live in pluginPrefs, which Indigo only persists on a clean
        # shutdown, and which the config dialog overwrote with a stale copy
        # every time you pressed Save — both of which made it under-count.
        self._usage_lock  = threading.RLock()
        self._usage_path  = os.path.join(
            indigo.server.getInstallFolderPath(), "Preferences", "Plugins",
            f"{plugin_id}.usage.json",
        )
        self._usage       = None
        self._cap_warned  = None   # period key we last warned about the cap in
        self._pace_paused = False
        # Time of the last refresh *attempt* per device. Failures are recorded
        # here instead of in last_updated, so the device's "Updated at" only
        # ever reflects content that actually arrived.
        self._last_attempt = {}
        self.reset_day, self.reset_hour, self.reset_tz = self._get_reset_settings(plugin_prefs)

    ########################################
    def startup(self):
        self.log("Compendium plugin started")
        self._load_usage()
        self._reset_usage_if_new_period()
        start, end = self._period_bounds()
        self.log(
            f"Usage period {self._fmt_local(start)} → {self._fmt_local(end)}, "
            f"{self._usage['count']} call(s) used so far"
        )
        if not self.api_key:
            self.log(
                "API Ninjas API key not configured. Open the plugin configuration "
                "and paste in your key (get a free one at https://api-ninjas.com).",
                level="WARNING",
            )
        else:
            self.log(f"API key configured (length {len(self.api_key)} chars)", level="DEBUG")

    ########################################
    def shutdown(self):
        self.log("Compendium plugin stopped")

    ########################################
    def closedPrefsConfigUi(self, values_dict, user_cancelled):
        if user_cancelled:
            return
        self.debug   = _as_bool(values_dict.get("debugLogging", False))
        self.api_key = (values_dict.get("apiKey", "") or "").strip()

        new_settings = self._get_reset_settings(values_dict)
        if new_settings != (self.reset_day, self.reset_hour, self.reset_tz):
            self.reset_day, self.reset_hour, self.reset_tz = new_settings
            # Re-stamp the current period under the new settings WITHOUT
            # zeroing — changing the schedule shouldn't wipe real usage.
            with self._usage_lock:
                self._usage["period"] = self._current_period_key()
                self._save_usage()
            self._pace_paused = False
            start, end = self._period_bounds()
            self.log(
                f"Reset schedule changed. Current period is now "
                f"{self._fmt_local(start)} → {self._fmt_local(end)}; count kept at "
                f"{self._usage['count']} (use Set Counter if that's wrong)."
            )
        self.log(
            f"Plugin configuration updated. Debug={self.debug}, "
            f"API key present={bool(self.api_key)}",
            level="DEBUG",
        )

    ########################################
    def deviceStartComm(self, dev):
        self.log(f"Starting device: {dev.name}")
        if dev.deviceTypeId not in DEVICE_TYPE_MAP:
            return

        # Tell Indigo to re-read this device's state list from Devices.xml.
        # Without this, devices created under an older plugin version don't
        # automatically pick up newly-added states when the plugin upgrades.
        # Safe to call unconditionally — it's a no-op when nothing changed.
        try:
            dev.stateListOrDisplayStateIdChanged()
        except Exception as e:
            self.log(f"State-list refresh failed for {dev.name}: {e}", level="DEBUG")

        # Hide the built-in sensor on/off display — these aren't real sensors,
        # so the default "Off" in the state column isn't meaningful. A single
        # space passes through Indigo without falling back to the default text.
        try:
            dev.updateStateOnServer("onOffState", False, uiValue=" ")
            dev.updateStateImageOnServer(indigo.kStateImageSel.NoImage)
        except Exception as e:
            self.log(f"Could not clear onOffState display for {dev.name}: {e}", level="DEBUG")

        # Only refresh if there's nothing useful to show. This avoids burning
        # API calls every time the user clicks "Distribute" (which triggers
        # a deviceStop/Start cycle per device).
        _ct, current_key, _shown = DEVICE_TYPE_MAP[dev.deviceTypeId]
        existing = dev.states.get(current_key, "") or ""
        if not existing or existing.startswith("[error]"):
            self.refresh_device_content(dev, source=SRC_START)
        else:
            self.log(
                f"{dev.name} already has content; skipping refresh on start",
                level="DEBUG",
            )

    ########################################
    def deviceStopComm(self, dev):
        self.log(f"Stopping device: {dev.name}")

    ########################################
    def runConcurrentThread(self):
        try:
            while True:
                for dev in indigo.devices.iter("self"):
                    try:
                        self._check_auto_refresh(dev)
                    except Exception as e:
                        # Never let one device's failure kill the thread
                        self.log(
                            f"Error during auto-refresh check for {dev.name}: {e}",
                            level="ERROR",
                        )
                self.sleep(60)  # check every minute
        except self.StopThread:
            pass

    ########################################
    def _check_auto_refresh(self, dev):
        # Disabled devices were previously still polled every interval
        if not dev.enabled:
            return

        if dev.deviceTypeId in DAILY_DEVICES:
            if not self._daily_due(dev):
                return
            if not self._auto_refresh_allowed():
                return
            self.log(f"Daily refresh for {dev.name}", level="DEBUG")
            self.refresh_device_content(dev, source=SRC_AUTO)
            return

        try:
            interval = int(dev.pluginProps.get("autoRefreshInterval", 0) or 0)
        except (TypeError, ValueError):
            interval = 0

        if interval < MIN_REFRESH_MINS:
            return

        last_updated = self._last_updated(dev)
        if last_updated and datetime.now() < last_updated + timedelta(minutes=interval):
            return

        # Budget checks happen only once a refresh is actually due
        if not self._auto_refresh_allowed():
            return

        self.log(f"Auto-refreshing {dev.name}", level="DEBUG")
        self.refresh_device_content(dev, source=SRC_AUTO)

    ########################################
    def _daily_hour(self, dev):
        try:
            return max(0, min(23, int(dev.pluginProps.get("dailyRefreshHour", DEFAULT_DAILY_HOUR))))
        except (TypeError, ValueError):
            return DEFAULT_DAILY_HOUR

    ########################################
    def _daily_due(self, dev):
        """Due once per local day, at or after the device's refresh hour."""
        now = datetime.now()
        if now.hour < self._daily_hour(dev):
            return False
        s = dev.states.get("last_updated", "")
        try:
            success = datetime.strptime(s, "%Y-%m-%d %H:%M:%S") if s else None
        except ValueError:
            success = None
        if success and success.date() == now.date() and success.hour >= self._daily_hour(dev):
            return False
        attempt = self._last_attempt.get(dev.id)
        if attempt and now - attempt < timedelta(minutes=DAILY_RETRY_MINS):
            return False
        return True

    ########################################
    def _last_updated(self, dev):
        """Later of the last successful update and the last attempt."""
        attempt = self._last_attempt.get(dev.id)
        s = dev.states.get("last_updated", "")
        if not s:
            return attempt
        try:
            success = datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            # Unparseable: treat as "just updated" so we don't fire every minute
            self.log(f"Could not parse last_updated '{s}' for {dev.name}", level="DEBUG")
            return datetime.now()
        return max(success, attempt) if attempt else success

    ########################################
    def _auto_refresh_allowed(self):
        """Hard cap + pacing guard for scheduled refreshes.

        Scheduled refreshes stop at the usable budget (cap minus buffer), and
        are also held back whenever usage is ahead of a straight-line pace
        through the period. Manual refreshes use the buffer; nothing passes
        the hard cap.
        """
        max_calls, usable = self._budget()
        if max_calls <= 0:
            return True  # no cap configured

        used       = self._usage_count()
        start, end = self._period_bounds()
        if used >= usable:
            self._warn_cap_once(f"Auto-refresh paused: {used} of {max_calls} calls used "
                                f"(usable budget {usable:.0f}). Resumes {end:%d %b %Y}.")
            return False

        now      = datetime.now(timezone.utc)
        fraction = (now - start).total_seconds() / max(1.0, (end - start).total_seconds())
        grace    = max(1, self._enabled_auto_device_count())
        allowed  = usable * fraction + grace
        if used >= allowed:
            if not self._pace_paused:
                self._pace_paused = True
                msg = (f"Pacing auto-refreshes to stay within budget: {used} calls used, "
                       f"{allowed:.1f} allowed by now")
                today = datetime.now().date()
                if getattr(self, "_pace_logged_on", None) != today:
                    self._pace_logged_on = today
                    self.log(msg + ". Refreshes will run a little less often than set "
                             "(shown once a day).")
                else:
                    self.log(msg, level="DEBUG")
            return False
        if self._pace_paused:
            self.log("Pacing: auto-refresh resumed", level="DEBUG")
            self._pace_paused = False
        return True

    ########################################
    def _enabled_auto_device_count(self):
        n = 0
        for dev in indigo.devices.iter("self"):
            try:
                if not dev.enabled:
                    continue
                if (dev.deviceTypeId in DAILY_DEVICES
                        or int(dev.pluginProps.get("autoRefreshInterval", 0) or 0) >= MIN_REFRESH_MINS):
                    n += 1
            except (TypeError, ValueError):
                pass
        return n

    ########################################
    def _warn_cap_once(self, msg):
        key = self._current_period_key()
        if self._cap_warned != key:
            self.log(msg, level="WARNING")
            self._cap_warned = key

    ########################################
    # LOGGING
    ########################################
    def log(self, message, level="INFO"):
        if level == "DEBUG" and not self.debug:
            return
        indigo.server.log(f"[{datetime.now().strftime('%H:%M:%S')}] {message}", level=level)

    ########################################
    # API METHODS
    ########################################
    def fetch_from_api(self, endpoint, params=None, source=SRC_AUTO):
        """Generic API fetch. Returns (data, error_string, retryable).
        Exactly one of data/error is None. retryable is True only when the
        request never reached the server.
        """
        if not self.api_key:
            return None, "API key not configured", False

        max_calls, _usable = self._budget()
        if max_calls > 0 and self._usage_count() >= max_calls:
            return None, f"Monthly cap of {max_calls} calls reached; no call made", False

        url = f"{API_ROOT}/{ENDPOINT_PATHS.get(endpoint, 'v1/' + endpoint)}"
        self.log(f"GET {url}  params={params}  [{source}]", level="DEBUG")

        try:
            response = requests.get(
                url,
                headers={"X-Api-Key": self.api_key},
                params=params,
                timeout=10,
            )
        except requests.exceptions.ConnectionError as e:
            # Never reached the server — not billed, safe to retry once
            return None, f"Network error: {e}", True
        except requests.exceptions.Timeout:
            # The request was sent, so assume it was billed
            self._increment_usage_counter(source)
            return None, "API request timed out after 10 seconds", False
        except requests.exceptions.RequestException as e:
            self._increment_usage_counter(source)
            return None, f"Request error: {e}", False

        # Count every response, including errors — API Ninjas bills them too.
        self._increment_usage_counter(source)
        self.log(f"  → HTTP {response.status_code}", level="DEBUG")
        self._log_rate_limit_headers(response.headers)

        if response.status_code != 200:
            try:
                body = response.json()
                err  = body.get("error") or body.get("message") or response.text[:200]
            except Exception:
                err  = response.text[:200]
            if response.status_code == 429:
                self.log("API Ninjas says the quota is exhausted (HTTP 429)", level="WARNING")
            # HTTP errors are never retried: a retry would get the same answer
            # and cost another call.
            return None, f"HTTP {response.status_code}: {err}", False

        try:
            data = response.json()
        except Exception as e:
            return None, f"Could not parse JSON response: {e}", False

        self.log(f"  → payload: {str(data)[:300]}", level="DEBUG")
        return data, None, False

    ########################################
    @staticmethod
    def _stable_id(*parts):
        """Process-stable hash so dedup sets could survive restarts if persisted."""
        joined = "||".join(p or "" for p in parts)
        return hashlib.md5(joined.encode("utf-8")).hexdigest()

    ########################################
    def _parse_item(self, content_type, item_data):
        """Normalise a single API item into {text, answer, id}."""
        if content_type == "jokes":
            text = item_data.get("joke", "")
            return {"text": text, "answer": "", "id": self._stable_id(text)}

        if content_type == "facts":
            text = item_data.get("fact", "")
            return {"text": text, "answer": "", "id": self._stable_id(text)}

        if content_type == "riddles":
            q = item_data.get("question", "")
            a = item_data.get("answer", "")
            return {"text": q, "answer": a, "id": self._stable_id(q, a)}

        if content_type == "quotes":
            q = item_data.get("quote", "")
            a = item_data.get("author", "")
            text = f'"{q}" — {a}' if q and a else q
            return {"text": text, "answer": "", "id": self._stable_id(text)}

        if content_type == "trivia":
            q = item_data.get("question", "")
            a = item_data.get("answer", "")
            return {"text": q, "answer": a, "id": self._stable_id(q, a)}

        if content_type == "advice":
            text = item_data.get("advice", "") or ""
            return {"text": text, "answer": "", "id": self._stable_id(text)}

        if content_type == "dadjokes":
            text = item_data.get("joke", "") or ""
            return {"text": text, "answer": "", "id": self._stable_id(text)}

        if content_type == "randomword":
            word = (item_data.get("word", "") or "").strip()
            return {"text": word, "answer": "", "id": self._stable_id(word.lower())}

        if content_type == "horoscope":
            text = (item_data.get("horoscope", "") or "").strip()
            sign = (item_data.get("sign", "") or "").strip().title()
            hdate = str(item_data.get("date", "") or "")
            return {
                "text": text, "answer": "", "id": self._stable_id(sign, hdate, text),
                "for_date": hdate[:10] or None,
                "extra": [
                    {"key": "sign",           "value": sign},
                    {"key": "horoscope_date", "value": hdate[:10]},
                ],
            }

        if content_type in ("historicalevents", "dayinhistory"):
            year  = str(item_data.get("year") or "").lstrip("0") or "?"
            # API Ninjas renamed "text" to "event"; accept either
            event = item_data.get("event") or item_data.get("text") or ""
            # Render negative years as e.g. "45 BC" for readability
            if year.startswith("-"):
                year = f"{year[1:]} BC"
            text  = f"{year}: {event}" if event else ""
            item  = {"text": text, "answer": "", "id": self._stable_id(text)}
            if content_type == "dayinhistory":
                try:
                    item["for_date"] = f"{int(item_data.get('month')):02d}-{int(item_data.get('day')):02d}"
                except (TypeError, ValueError):
                    pass
            return item

        if content_type == "cocktail":
            name         = item_data.get("name", "")
            ingredients  = item_data.get("ingredients", []) or []
            instructions = item_data.get("instructions", "")
            recipe_parts = []
            if ingredients:
                recipe_parts.append("Ingredients:")
                recipe_parts.extend(f"• {item}" for item in ingredients)
            if instructions:
                if recipe_parts:
                    recipe_parts.append("")  # blank line
                recipe_parts.append("Instructions:")
                recipe_parts.append(instructions)
            return {
                "text":   name,
                "answer": "\n".join(recipe_parts),
                "id":     self._stable_id(name),
            }

        return {"text": "", "answer": "", "id": ""}

    ########################################
    def _params_for(self, content_type, dev=None):
        """Build the query params needed for endpoints that require them.
        Returns None for endpoints that don't take parameters."""
        props = dev.pluginProps if dev is not None else {}
        if content_type == "horoscope":
            sign = props.get("zodiac", "aries")
            return {"zodiac": sign if sign in ZODIAC_SIGNS else "aries"}
        if content_type == "historicalevents":
            now = datetime.now()
            return {"month": now.month, "day": now.day}
        if content_type == "cocktail":
            # Pick a random spirit so successive calls vary
            return {"ingredients": random.choice(COCKTAIL_SEARCH_SPIRITS)}
        return None

    ########################################
    def fetch_candidates(self, content_type, source, dev=None):
        """One API call. Returns (list_of_parsed_items, error, retryable)."""
        data, err, retryable = self.fetch_from_api(
            content_type, params=self._params_for(content_type, dev), source=source,
        )
        if err:
            return None, err, retryable

        raw   = data if isinstance(data, list) else [data]
        if content_type == "randomword":
            # v2 returns a bare list of strings
            raw = [{"word": w} if isinstance(w, str) else w for w in raw]
        items = [self._parse_item(content_type, r) for r in raw if isinstance(r, dict)]
        items = [i for i in items if i["text"]]
        if not items:
            return None, "API returned no usable items", False
        return items, None, False

    ########################################
    def get_next_content(self, content_type, shown_ids, source, dev=None,
                         max_calls=MAX_CALLS_PER_REFRESH):
        """Fetch a non-duplicate item using at most MAX_CALLS_PER_REFRESH calls.

        Multi-result endpoints (On This Day, cocktails) pick an unseen item
        from the response locally instead of calling again. If everything is
        a repeat after the retry, a repeat is shown rather than spending more.
        """
        last_err = None
        fallback = None
        chosen   = None
        for attempt in range(max_calls):
            src_tag = source if attempt == 0 else SRC_RETRY
            items, err, retryable = self.fetch_candidates(content_type, src_tag, dev)
            if err:
                last_err = err
                self.log(f"Attempt {attempt + 1}: {err}", level="DEBUG")
                if not retryable:
                    break
                time.sleep(2)
                continue

            if content_type in NO_DEDUP:
                return items[0], None

            fresh = [i for i in items if i["id"] not in shown_ids]
            if fresh:
                chosen = random.choice(fresh)
                break
            fallback = random.choice(items)
            # Date-fixed endpoints return the same thing all day, so a retry
            # can't produce anything new; don't pay for one.
            if content_type in DATE_FIXED:
                break
            self.log(f"Attempt {attempt + 1}: duplicate", level="DEBUG")

        if chosen is None:
            if fallback is None:
                return None, last_err or f"Could not fetch {content_type}"
            self.log(f"No fresh {content_type} found; showing a repeat", level="DEBUG")
            chosen = fallback

        if len(shown_ids) > MAX_SHOWN_IDS:
            shown_ids.clear()
        shown_ids.add(chosen["id"])
        return chosen, None

    ########################################
    @staticmethod
    def _first_sense(definition, max_len=300):
        """The dictionary (an older Webster's) returns every sense as
        "1. ... 2. ...", often with literary quotations. Keep sense 1, and
        trim it to whole sentences within max_len."""
        text = re.split(r"\s2\.\s", definition.strip(), maxsplit=1)[0]
        text = re.sub(r"^1\.\s*", "", text).strip()
        if len(text) <= max_len:
            return text
        cut = text[:max_len]
        end = max(cut.rfind(". "), cut.rfind("; "))
        return (cut[:end + 1] if end > 80 else cut.rstrip() + "…").rstrip(";")

    ########################################
    def _get_word_of_the_day(self, shown_ids, source, dev):
        """Random word + dictionary definition. Tries a second word if the
        first has no definition; at most four calls in total."""
        last_err, fallback = None, None
        for attempt in range(2):
            src_tag = source if attempt == 0 else SRC_RETRY
            item, err = self.get_next_content("randomword", shown_ids, src_tag, dev, max_calls=1)
            if err:
                return (fallback, None) if fallback else (None, err)
            data, err, _r = self.fetch_from_api(
                "dictionary", params={"word": item["text"]}, source=src_tag,
            )
            if err:
                last_err = err
                fallback = fallback or item
                continue
            definition = (data or {}).get("definition", "") if isinstance(data, dict) else ""
            if (data or {}).get("valid", True) and definition.strip():
                item["answer"] = self._first_sense(definition)
                return item, None
            self.log(f"No definition for '{item['text']}'", level="DEBUG")
            fallback = fallback or item
        if fallback:
            fallback["answer"] = "(no definition found)"
            return fallback, None
        return None, last_err or "Could not get a word with a definition"

    ########################################
    def _friendly_timestamp(self, dt=None):
        """UI-friendly version of a timestamp. Underlying state value stays
        machine-readable; this is only shown via uiValue."""
        dt = dt or datetime.now()
        # e.g. "Updated at 14:30 on 14 Jun 2026"
        return dt.strftime("Updated at %H:%M on %d %b %Y")

    ########################################
    def refresh_device_content(self, dev, source=SRC_ACTION):
        """Fetch a new item and shift the previous current into history.

        A failed attempt is recorded in memory (so the auto-refresh loop waits
        a full interval before trying again) and shown as an Indigo error
        state; last_updated is only changed when new content arrives.
        """
        if dev.deviceTypeId not in DEVICE_TYPE_MAP:
            self.log(f"Unknown device type: {dev.deviceTypeId}", level="ERROR")
            return
        try:
            self._refresh_device_content(dev, source)
        except Exception as e:
            self.log(f"Unexpected error refreshing {dev.name}: {e}", level="ERROR")
            self._mark_failed(dev, f"unexpected error: {e}")

    ########################################
    def _refresh_device_content(self, dev, source):
        content_type, current_key, shown_attr = DEVICE_TYPE_MAP[dev.deviceTypeId]
        shown_ids = getattr(self, shown_attr)

        if content_type == "randomword":
            item, err = self._get_word_of_the_day(shown_ids, source, dev)
        else:
            item, err = self.get_next_content(content_type, shown_ids, source, dev)
        now        = datetime.now()
        now_str    = now.strftime("%Y-%m-%d %H:%M:%S")
        ui_stamp   = self._friendly_timestamp(now)

        if err:
            # Log loudly; don't silently overwrite good content with an error
            if "cap" in err and "reached" in err:
                self._warn_cap_once(f"{err}. Further calls blocked until the period resets.")
            else:
                self.log(f"Refresh failed for {dev.name}: {err}", level="ERROR")
            existing = dev.states.get(current_key, "")
            if not existing or existing.startswith("[error]"):
                dev.updateStateOnServer(current_key, f"[error] {err}")
            self._mark_failed(dev, err)
            return

        # Daily content the API hasn't rolled over yet (it's still "yesterday"
        # on their server): try again later, a limited number of times.
        expected = {"horoscope": now.strftime("%Y-%m-%d"),
                    "dayinhistory": now.strftime("%m-%d")}.get(content_type)
        if expected and item.get("for_date") and item["for_date"] != expected:
            key   = (dev.id, now.date())
            tries = self._stale_tries.get(key, 0) + 1
            self._stale_tries = {k: v for k, v in self._stale_tries.items() if k[1] == now.date()}
            self._stale_tries[key] = tries
            if tries < MAX_STALE_RETRIES:
                self.log(f"{dev.name}: API still has content for {item['for_date']}; "
                         f"will retry in {DAILY_RETRY_MINS} min")
                self._last_attempt[dev.id] = now
                return
            self.log(f"{dev.name}: API hasn't rolled over to today after "
                     f"{tries} tries; showing what it has")

        has_answers = dev.deviceTypeId in DEVICES_WITH_ANSWERS

        current = dev.states.get(current_key, "")
        prev_1  = dev.states.get("previous_1", "")
        prev_2  = dev.states.get("previous_2", "")

        states_to_update = [
            {"key": current_key,   "value": item["text"]},
            {"key": "previous_1",  "value": current},
            {"key": "previous_2",  "value": prev_1},
            {"key": "previous_3",  "value": prev_2},
            {"key": "last_updated", "value": now_str, "uiValue": ui_stamp},
        ]

        if has_answers:
            current_a = dev.states.get("current_answer",    "")
            prev_a_1  = dev.states.get("previous_answer_1", "")
            prev_a_2  = dev.states.get("previous_answer_2", "")
            states_to_update.extend([
                {"key": "current_answer",    "value": item["answer"]},
                {"key": "previous_answer_1", "value": current_a},
                {"key": "previous_answer_2", "value": prev_a_1},
                {"key": "previous_answer_3", "value": prev_a_2},
            ])

        states_to_update.extend(item.get("extra", []))
        dev.updateStatesOnServer(states_to_update)
        self._last_attempt[dev.id] = now
        if dev.errorState:
            try:
                dev.setErrorStateOnServer(None)
            except Exception:
                pass
        self.log(f"Refreshed {dev.name}", level="DEBUG")

    ########################################
    def _mark_failed(self, dev, err):
        self._last_attempt[dev.id] = datetime.now()
        try:
            dev.setErrorStateOnServer("error")
        except Exception:
            pass

    ########################################
    # ACTION CALLBACKS
    ########################################
    def actionRefreshContent(self, action, dev):
        """Action UI: Refresh Content."""
        self.log(f"Refresh Content action for {dev.name}", level="DEBUG")
        self.refresh_device_content(dev, source=SRC_ACTION)

    ########################################
    def actionControlSensor(self, action, dev):
        """Indigo built-in 'Send Status Request' for sensor devices.
        Wired to refresh content so users can trigger a new item from the
        device's right-click menu or from the home screen.
        """
        if action.sensorAction == indigo.kSensorAction.RequestStatus:
            if not _as_bool(self.pluginPrefs.get("statusRequestFetches", True), True):
                self.log(f"Status request for {dev.name} ignored (disabled in plugin config)",
                         level="DEBUG")
                return
            last = self._last_updated(dev)
            if last and (datetime.now() - last).total_seconds() < STATUS_REQUEST_DEBOUNCE_SECS:
                self.log(f"Status request for {dev.name} ignored (refreshed under "
                         f"{STATUS_REQUEST_DEBOUNCE_SECS}s ago)", level="DEBUG")
                return
            self.log(f"Status request received for {dev.name}", level="DEBUG")
            self.refresh_device_content(dev, source=SRC_STATUS)
        else:
            self.log(
                f"Unhandled sensor action {action.sensorAction} for {dev.name}",
                level="DEBUG",
            )

    ########################################
    # USAGE TRACKING
    ########################################
    @staticmethod
    def _get_reset_settings(prefs):
        """(day 1-31, hour 0-23, tz name) from prefs, with safe defaults."""
        try:
            day = max(1, min(31, int(prefs.get("resetDay", 1) or 1)))
        except (TypeError, ValueError):
            day = 1
        try:
            hour = max(0, min(23, int(prefs.get("resetHour", 0) or 0)))
        except (TypeError, ValueError):
            hour = 0
        tz = prefs.get("resetTimezone", "UTC") or "UTC"
        if tz not in dict(RESET_TIMEZONES):
            tz = "UTC"
        return day, hour, tz

    ########################################
    def _tz(self):
        if self.reset_tz == "UTC" or ZoneInfo is None:
            return timezone.utc
        try:
            return ZoneInfo(self.reset_tz)
        except Exception:
            return timezone.utc

    ########################################
    @staticmethod
    def _clamped(year, month, day):
        """date(year, month, day) with day clamped to the month's last day."""
        return date(year, month, min(day, calendar.monthrange(year, month)[1]))

    ########################################
    def _period_bounds(self):
        """(start, end) of the current usage period as tz-aware datetimes in
        the reset time zone.

        The period starts at the reset hour on the reset day (or the last day
        of the month if the reset day doesn't exist, e.g. 31st in February).
        DST is handled by zoneinfo.
        """
        tz  = self._tz()
        now = datetime.now(tz)

        def at(y, m):
            d = self._clamped(y, m, self.reset_day)
            return datetime(d.year, d.month, d.day, self.reset_hour, tzinfo=tz)

        def prev_month(y, m):
            return (y - 1, 12) if m == 1 else (y, m - 1)

        def next_month(y, m):
            return (y + 1, 1) if m == 12 else (y, m + 1)

        start = at(now.year, now.month)
        if now < start:
            start = at(*prev_month(now.year, now.month))
        end = at(*next_month(start.year, start.month))
        return start, end

    ########################################
    def _current_period_key(self):
        """Start date of the current period, in the reset time zone."""
        return self._period_bounds()[0].strftime("%Y-%m-%d")

    ########################################
    def _fmt_local(self, dt):
        """Format a period boundary in the reset zone, plus UK time if different."""
        label = dt.strftime("%d %b %Y %H:%M %Z")
        if ZoneInfo is not None and self.reset_tz != "Europe/London":
            try:
                uk = dt.astimezone(ZoneInfo("Europe/London"))
                label += uk.strftime(" (%H:%M %Z UK)")
            except Exception:
                pass
        return label

    ########################################
    def _budget(self):
        """(max_calls, usable_after_buffer)."""
        try:
            max_calls = int(self.pluginPrefs.get("maxApiCalls", "0") or 0)
        except (TypeError, ValueError):
            max_calls = 0
        try:
            buffer_pct = float(self.pluginPrefs.get("bufferPct", "10") or 10)
        except (TypeError, ValueError):
            buffer_pct = 10.0
        buffer_pct = max(0.0, min(95.0, buffer_pct))
        return max_calls, max_calls * (1.0 - buffer_pct / 100.0)

    ########################################
    def _load_usage(self):
        with self._usage_lock:
            data = None
            try:
                with open(self._usage_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except FileNotFoundError:
                pass
            except Exception as e:
                self.log(f"Could not read usage file, starting fresh: {e}", level="WARNING")

            if not isinstance(data, dict):
                # Migrate the old pluginPrefs counter, if there is one
                try:
                    legacy = int(self.pluginPrefs.get("usageCount", "0") or 0)
                except (TypeError, ValueError):
                    legacy = 0
                data = {"period": self._current_period_key(), "count": legacy, "sources": {}}
                if legacy:
                    self.log(f"Migrated {legacy} call(s) from the old usage counter")

            data.setdefault("count", 0)
            data.setdefault("sources", {})
            data.setdefault("period", self._current_period_key())
            self._usage = data
            for k in ("usageCount", "usagePeriodStart"):
                if k in self.pluginPrefs:
                    del self.pluginPrefs[k]
            self._save_usage()

    ########################################
    def _save_usage(self):
        tmp = self._usage_path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._usage, f, indent=2)
            os.replace(tmp, self._usage_path)
        except Exception as e:
            self.log(f"Could not write usage file: {e}", level="ERROR")

    ########################################
    def _reset_usage_if_new_period(self):
        """Roll the counter over when we cross into a new usage period."""
        with self._usage_lock:
            if self._usage is None:
                self._load_usage()
            now_key = self._current_period_key()
            if self._usage.get("period") != now_key:
                old = self._usage.get("count", 0)
                self._usage = {"period": now_key, "count": 0, "sources": {}}
                self._save_usage()
                self._pace_paused = False
                self.log(f"Usage counter rolled over for period starting {now_key} "
                         f"(previous period used {old})")

    ########################################
    def _usage_count(self):
        with self._usage_lock:
            self._reset_usage_if_new_period()
            return int(self._usage.get("count", 0))

    ########################################
    def _increment_usage_counter(self, source=SRC_AUTO, by=1):
        try:
            with self._usage_lock:
                self._reset_usage_if_new_period()
                self._usage["count"] = int(self._usage.get("count", 0)) + by
                src = self._usage["sources"]
                src[source] = int(src.get(source, 0)) + by
                self._usage["lastCall"] = datetime.now().isoformat(timespec="seconds")
                self._save_usage()
        except Exception as e:
            self.log(f"Could not update usage counter: {e}", level="ERROR")

    ########################################
    def _log_rate_limit_headers(self, headers):
        if not headers:
            return
        found = {
            k: v for k, v in headers.items()
            if any(hint in k.lower() for hint in RATE_LIMIT_HEADER_HINTS)
        }
        if found:
            self.log(f"  → rate-limit headers: {found}", level="DEBUG")

    ########################################
    def _format_usage_status(self):
        """Human-readable status line shown in the config dialog."""
        used       = self._usage_count()
        max_calls, usable = self._budget()
        _start, end = self._period_bounds()
        resets = f"resets {self._fmt_local(end)}"
        if max_calls > 0:
            pct = (used / max_calls) * 100
            return f"{used} of {max_calls} used ({pct:.1f}%), {resets}"
        return f"{used} calls this period, no cap set, {resets}"

    ########################################
    def _format_usage_breakdown(self):
        with self._usage_lock:
            sources = dict(self._usage.get("sources", {}))
        if not sources:
            return "No calls yet this period"
        parts = [f"{SOURCE_LABELS.get(k, k)} {v}" for k, v in
                 sorted(sources.items(), key=lambda kv: -kv[1])]
        return ", ".join(parts)

    ########################################
    # PREFS UI HOOKS
    ########################################
    def getPrefsConfigUiValues(self):
        """Populate computed read-only fields when the config dialog opens."""
        values_dict, error_dict = super().getPrefsConfigUiValues()
        values_dict["usageDisplay"]   = self._format_usage_status()
        values_dict["usageBreakdown"] = self._format_usage_breakdown()
        return (values_dict, error_dict)

    ########################################
    def validatePrefsConfigUi(self, values_dict):
        errors = indigo.Dict()
        try:
            if int(values_dict.get("maxApiCalls", "0") or 0) < 0:
                raise ValueError
        except (TypeError, ValueError):
            errors["maxApiCalls"] = "Enter a whole number (0 = no cap)."
        try:
            b = float(values_dict.get("bufferPct", "10") or 10)
            if not 0 <= b <= 95:
                raise ValueError
        except (TypeError, ValueError):
            errors["bufferPct"] = "Enter a percentage between 0 and 95."
        if errors:
            return (False, values_dict, errors)
        return (True, values_dict)

    ########################################
    def dailyHourList(self, filter="", values_dict=None, type_id="", target_id=0):
        return [(str(h), f"{h:02d}:00") for h in range(24)]

    ########################################
    def resetHourList(self, filter="", values_dict=None, type_id="", target_id=0):
        return [(str(h), f"{h:02d}:00") for h in range(24)]

    ########################################
    def resetTimezoneList(self, filter="", values_dict=None, type_id="", target_id=0):
        return list(RESET_TIMEZONES)

    ########################################
    def resetDayList(self, filter="", values_dict=None, type_id="", target_id=0):
        def ordinal(n):
            suffix = "th" if 11 <= n % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
            return f"{n}{suffix}"
        items = [(str(d), ordinal(d)) for d in range(1, 29)]
        items += [(str(d), f"{ordinal(d)} (or last day of shorter months)") for d in (29, 30, 31)]
        return items

    ########################################
    # CONFIG BUTTON CALLBACKS
    ########################################
    def distributeApiCalls(self, values_dict, type_id="", dev_id=0):
        """Read max calls + buffer from the config dialog, count enabled devices,
        compute a safe per-device refresh interval, and apply it to every device.
        """
        try:
            max_calls = int(values_dict.get("maxApiCalls", "0") or 0)
        except (TypeError, ValueError):
            max_calls = 0
        try:
            buffer_pct = float(values_dict.get("bufferPct", "10") or 10)
        except (TypeError, ValueError):
            buffer_pct = 10.0

        if max_calls < 1:
            msg = "Set a positive 'Max API calls per month' value before distributing."
            self.log(msg, level="WARNING")
            values_dict["usageDisplay"] = f"⚠ {msg}"
            return values_dict

        buffer_pct = max(0.0, min(95.0, buffer_pct))  # clamp to sane range
        usable     = max_calls * (1.0 - buffer_pct / 100.0)

        # Distribute over enabled devices only (disabled ones no longer poll).
        # Use the longest possible period (31 days) so the same interval is
        # safe in every month, whatever the reset day.
        minutes_per_period = 31 * 24 * 60
        all_devices = list(indigo.devices.iter("self"))
        enabled     = [d for d in all_devices if d.enabled]
        daily       = [d for d in enabled if d.deviceTypeId in DAILY_DEVICES]
        devices     = [d for d in enabled if d.deviceTypeId not in DAILY_DEVICES]

        # Daily devices run on their own schedule; reserve their calls first
        reserved = sum(31 * CALLS_PER_REFRESH_EST.get(d.deviceTypeId, 1) for d in daily)
        usable  -= reserved

        n = len(devices)
        if n == 0:
            msg = "No enabled interval-based Compendium devices to distribute over."
            self.log(msg, level="WARNING")
            values_dict["usageDisplay"] = f"⚠ {msg}"
            return values_dict
        if usable <= 0:
            msg = (f"Daily devices need ~{reserved} calls/month, which uses the whole "
                   f"budget; nothing left to distribute.")
            self.log(msg, level="WARNING")
            values_dict["usageDisplay"] = f"⚠ {msg}"
            return values_dict

        # Retries mean a refresh can cost more than one call. Use this
        # period's real ratio once there's enough data (capped at 2, the
        # most a refresh can make).
        with self._usage_lock:
            total   = int(self._usage.get("count", 0))
            retries = int(self._usage.get("sources", {}).get(SRC_RETRY, 0))
        first_calls = total - retries
        factor = 1.0
        if first_calls >= 50:
            factor = max(1.0, min(2.0, total / first_calls))

        # Required per-device interval in minutes to stay under the usable cap
        interval = int(math.ceil(minutes_per_period * n * factor / usable))
        clamped  = False
        if interval < MIN_REFRESH_MINS:
            interval = MIN_REFRESH_MINS
            clamped  = True

        # Apply to every device
        applied = 0
        for dev in devices:
            try:
                props = dict(dev.pluginProps)
                props["autoRefreshInterval"] = str(interval)
                dev.replacePluginPropsOnServer(props)
                applied += 1
            except Exception as e:
                self.log(f"Could not update {dev.name}: {e}", level="ERROR")

        # Summary
        projected = (minutes_per_period / interval) * n * factor
        summary = (
            f"Distributed budget across {applied} enabled device(s): "
            f"every {interval} min/device → ~{projected:.0f} calls/month "
            f"(budget {usable:.0f}, buffer {buffer_pct:.0f}%"
            + (f", allowing {factor:.2f} calls per refresh for retries" if factor > 1.0 else "")
            + ")"
        )
        if daily:
            summary += f"; {reserved} reserved for {len(daily)} daily device(s)"
        if clamped:
            summary += (
                f" — clamped to {MIN_REFRESH_MINS} min minimum; "
                f"projected usage exceeds your cap"
            )
        if len(all_devices) > len(enabled):
            summary += (f" — re-run this if you enable any of the "
                        f"{len(all_devices) - len(enabled)} disabled device(s)")
        self.log(summary)
        values_dict["usageDisplay"] = summary
        return values_dict

    ########################################
    def resetUsageCounter(self, values_dict, type_id="", dev_id=0):
        """Manually reset the call counter for the current period."""
        with self._usage_lock:
            self._usage = {"period": self._current_period_key(), "count": 0, "sources": {}}
            self._save_usage()
        self._cap_warned  = None
        self._pace_paused = False
        self.log(f"Usage counter reset for period starting {self._current_period_key()}")
        values_dict["usageDisplay"]   = self._format_usage_status()
        values_dict["usageBreakdown"] = self._format_usage_breakdown()
        return values_dict

    ########################################
    def setUsageCounter(self, values_dict, type_id="", dev_id=0):
        """Set the call counter to a specific value, e.g. the figure shown on
        the API Ninjas dashboard."""
        raw = str(values_dict.get("setUsedCount", "") or "").strip()
        try:
            value = int(raw)
            if value < 0:
                raise ValueError
        except ValueError:
            values_dict["usageDisplay"] = "⚠ Enter a whole number of calls (0 or more) to set the counter"
            return values_dict

        with self._usage_lock:
            self._usage = {
                "period":  self._current_period_key(),
                "count":   value,
                "sources": {SRC_MANUAL_SET: value} if value else {},
            }
            self._save_usage()
        self._cap_warned  = None
        self._pace_paused = False
        self.log(f"Usage counter set to {value} for period starting {self._current_period_key()}")
        values_dict["setUsedCount"]   = ""
        values_dict["usageDisplay"]   = self._format_usage_status()
        values_dict["usageBreakdown"] = self._format_usage_breakdown()
        return values_dict

    ########################################
    def refreshUsageDisplay(self, values_dict, type_id="", dev_id=0):
        """Recompute the usage display fields without changing anything."""
        values_dict["usageDisplay"]   = self._format_usage_status()
        values_dict["usageBreakdown"] = self._format_usage_breakdown()
        return values_dict

    ########################################
    def actionCycleBack(self, action, dev):
        """Cycle backward through history.

        History flows one direction (newest → oldest as items age out).
        Cycling 'back' surfaces the most recent previous item into 'current'
        and rotates the chain along. For riddle/trivia devices the matching
        answer is rotated alongside its question to keep them paired.
        """
        if dev.deviceTypeId not in DEVICE_TYPE_MAP:
            return
        _ct, current_key, _shown = DEVICE_TYPE_MAP[dev.deviceTypeId]

        current = dev.states.get(current_key, "")
        prev_1  = dev.states.get("previous_1", "")
        prev_2  = dev.states.get("previous_2", "")
        prev_3  = dev.states.get("previous_3", "")

        if not prev_1:
            self.log(f"No history to cycle back through for {dev.name}", level="DEBUG")
            return

        updates = [
            {"key": current_key,  "value": prev_1},
            {"key": "previous_1", "value": prev_2},
            {"key": "previous_2", "value": prev_3},
            {"key": "previous_3", "value": current},
        ]

        if dev.deviceTypeId in DEVICES_WITH_ANSWERS:
            current_a = dev.states.get("current_answer",    "")
            prev_a_1  = dev.states.get("previous_answer_1", "")
            prev_a_2  = dev.states.get("previous_answer_2", "")
            prev_a_3  = dev.states.get("previous_answer_3", "")
            updates.extend([
                {"key": "current_answer",    "value": prev_a_1},
                {"key": "previous_answer_1", "value": prev_a_2},
                {"key": "previous_answer_2", "value": prev_a_3},
                {"key": "previous_answer_3", "value": current_a},
            ])

        dev.updateStatesOnServer(updates)
        self.log(f"Cycled back for {dev.name}", level="DEBUG")
