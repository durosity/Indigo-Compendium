# Compendium Plugin for Indigo

Display jokes, facts, riddles, quotes, and trivia in your Indigo home automation system, powered by the [API Ninjas](https://api-ninjas.com/) API.

## Features

- Twelve device types: Joke, Dad Joke, Fact, Riddle, Quote, Trivia, Advice, On This Day, Cocktail of the Day, plus daily Word of the Day, Horoscope and Day in History
- Auto-refresh at configurable intervals (minimum 5 minutes)
- **Monthly call-budget management** — set your monthly API cap and distribute it evenly across all devices with one click
- **Local usage counter** — tracks calls against your monthly budget, resetting on the day your allowance renews, with a per-source breakdown
- **Budget enforcement** — auto-refresh is paced across the period and pauses at the budget; nothing is called past the hard cap
- Per-content-type deduplication to avoid repeats within a session
- History tracking (last 3 items)
- Cycle back through history
- Send Status Request from Indigo triggers a fresh fetch
- Graceful network and HTTP error handling
- Debug logging toggle

## Setup

1. Get a free API key from [API Ninjas](https://api-ninjas.com/)
2. Install the plugin (the bundled `requirements.txt` will be picked up by Indigo)
3. Enter your API key in the plugin configuration
4. Set your monthly API call cap (default: 3000) and click **Distribute Calls** to spread it across your devices
5. Create one or more devices from the device library

## Budget management

Set **Allowance resets on**, **At** and **Time zone** to match when your API Ninjas allowance renews (UTC, UK, US Eastern or US Pacific). The period runs from that moment to the same day and time next month; the last day of the month is used where the day doesn't exist (e.g. the 31st in February), and DST is handled automatically. The status line shows the next reset in that zone and in UK time.

The usage counter is stored in `Preferences/Plugins/com.durosity.indigoplugin.compendium.usage.json` and written after every call, so it survives crashes and restarts. The config dialog shows the total and a breakdown by source (auto, device start, Refresh action, status request, retries), so unexpected callers are easy to spot.

**Distribute Calls** works out a per-device interval from your cap and buffer, assuming a 31-day period so it's safe in every month, and applies it to every enabled device.

Safeguards:

- Each refresh makes at most two calls (one retry, and only when a duplicate came back or the network failed before reaching the server). HTTP errors are never retried.
- Auto-refresh holds off whenever usage is ahead of a straight-line pace through the period, and stops entirely once the budget (cap minus buffer) is used.
- Manual refreshes can use the buffer, but nothing is sent once the hard cap is reached.
- Disabled devices don't poll.
- Send Status Request is debounced (60 s) and can be turned off.

**Set Counter** sets the count to the figure you enter, e.g. the "Calls this cycle" number from your API Ninjas dashboard. **Reset Counter** zeroes it.

## Daily devices

Word of the Day, Horoscope and Day in History refresh once a day at a time you choose (default 09:00). The API is US-based, so earlier than that you may get yesterday's content; the plugin spots this for Horoscope and Day in History and retries hourly, up to three times, before showing what it has. Word of the Day uses two calls (word plus definition), or up to four if the first word has no definition. Distribute Calls reserves a month of calls for daily devices before spreading the rest across the interval-based ones.

## Requirements

- Indigo 2024.1+ (Server API 3.0)
- Python `requests` (declared in `requirements.txt`)

## Actions

- **Refresh Content** — fetch a new item immediately
- **Cycle Back Through History** — surface the most recent previous item

## Device States

| Device                  | States                                                                                  |
| ----------------------- | --------------------------------------------------------------------------------------- |
| Joke                    | `current_joke`, `previous_1..3`, `last_updated`                                         |
| Fact                    | `current_fact`, `previous_1..3`, `last_updated`                                         |
| Riddle / Trivia         | `current_content`, `current_answer`, `previous_1..3`, `last_updated`                    |
| Quote / Advice / Dad Joke / Day in History | `current_content`, `previous_1..3`, `last_updated`                   |
| Word of the Day         | `current_content` (word), `current_answer` (definition), `previous_1..3`, `previous_answer_1..3`, `last_updated` |
| Horoscope               | `current_content`, `sign`, `horoscope_date`, `previous_1..3`, `last_updated`             |

## Version

1.2.13 — Author: Durosity
