# Compendium — Indigo Plugin

An Indigo plugin that surfaces jokes, facts, riddles, quotes, trivia, advice, historical events, horoscopes, a word of the day and cocktail recipes from the [API Ninjas](https://api-ninjas.com/) API as device states. Useful for Control Page tiles, speech actions, daily triggers, or just adding a bit of personality to your home automation.

## Features

- **Twelve device types.** Interval-refreshed: Joke, Dad Joke, Fact, Riddle, Quote, Trivia, Advice, On This Day, Cocktail of the Day. Refreshed once a day: Word of the Day, Horoscope, Day in History.
- **Monthly call-budget management.** Set your cap and when your allowance renews; one button spreads the budget across your devices.
- **Budget enforcement.** Auto-refresh is paced evenly through the period, pauses at the budget, and nothing is sent past the hard cap.
- **Accurate usage counter.** Written to disk after every call, with a per-source breakdown and a Set Counter button to match the API Ninjas dashboard.
- **History** of the last three items per device, with paired answer history for riddles, trivia, cocktails and word definitions.
- **Visible failures.** A failed refresh puts the device into Indigo's error state rather than silently keeping old content.
- **Cycle Back action**, **Send Status Request** support, and debug logging.
- **No bundled vendor libraries.** Dependencies are declared in `requirements.txt` and resolved by Indigo.

## Requirements

- Indigo 2024.1+ (Server API 3.0)
- A free API key from [API Ninjas](https://api-ninjas.com/)

## Installation

1. Download `Compendium.indigoPlugin.zip` from the latest [release](../../releases).
2. Unzip and double-click `Compendium.indigoPlugin` to install, then enable it.
3. In the plugin configuration, paste in your API key, set your monthly cap and buffer, and set when your allowance resets.
4. Create your devices, then click **Distribute Calls**.

## Configuration

### Plugin-level

| Setting | Purpose |
| --- | --- |
| API Ninjas API Key | Required. |
| Max API calls per month | Your monthly cap (default 3000). |
| Safety buffer (%) | Headroom kept back for manual refreshes (default 10). |
| Allowance resets on / At / Time zone | When your API Ninjas allowance renews: day of month, hour, and zone (UTC, UK, US Eastern, US Pacific). Shown on your API Ninjas dashboard as the usage cycle. |
| Distribute Calls | Works out a safe auto-refresh interval and applies it to every enabled interval-based device, after reserving calls for daily devices. |
| Status / Calls by source | Live usage against the cap, the next reset, and which callers used the calls. |
| Calls already used + Set Counter | Set the counter to a figure, e.g. "Calls this cycle" from your dashboard. |
| Refresh / Reset Counter | Recompute the status, or zero the counter. |
| Send Status Request fetches new content | Untick if something else sends status requests to every device. |
| Enable Debug Logging | Verbose output for troubleshooting. |

### Device-level

| Device type | Settings |
| --- | --- |
| Interval-based | Auto-refresh Interval (minutes): `0` disables, minimum `5`. |
| Word of the Day, Day in History | Refresh daily at (hour, default 09:00). |
| Horoscope | Zodiac sign, and Refresh daily at. |

## Budget management

The usage period runs from the reset day and time you set to the same point next month; the last day of the month is used where the day doesn't exist, and daylight saving is handled. The counter is stored in `Preferences/Plugins/com.durosity.indigoplugin.compendium.usage.json`.

Safeguards:

- Each refresh makes at most two calls: one retry, and only after a duplicate or a network failure that never reached the server. HTTP errors are never retried.
- Endpoints whose content is fixed for the day (On This Day, Day in History, Horoscope) never retry for a duplicate.
- Auto-refresh holds off when usage is ahead of a straight-line pace through the period, and stops at the budget (cap minus buffer). Manual refreshes can use the buffer; nothing is sent past the cap.
- Disabled devices don't poll, and Send Status Request is debounced to 60 seconds.

**Distribute Calls** assumes a 31-day period, so its intervals are safe in every month. Daily devices are given about 31 calls a month each (62 for Word of the Day) before the rest is shared out.

## Daily devices

Word of the Day, Horoscope and Day in History refresh once a day, at 09:00 by default. The API is US-based, so earlier than that it may still serve yesterday's content; Horoscope and Day in History check the date they're given and retry hourly, up to three times, before showing what they have.

- **Word of the Day** picks a random word and looks up its first dictionary definition: two calls, or up to four if the first word isn't in the dictionary (it's an older dictionary, so some modern words aren't).
- **Day in History** gives one event for today's date (the free tier returns one event per call). For several events through the day, use On This Day instead.

## Device states

| Device | States |
| --- | --- |
| Joke | `current_joke`, `previous_1..3`, `last_updated` |
| Fact | `current_fact`, `previous_1..3`, `last_updated` |
| Quote, Advice, Dad Joke, On This Day, Day in History | `current_content`, `previous_1..3`, `last_updated` |
| Riddle, Trivia | `current_content`, `current_answer`, `previous_1..3`, `previous_answer_1..3`, `last_updated` |
| Cocktail | `current_content` (name), `current_answer` (recipe), plus history and `last_updated` |
| Word of the Day | `current_content` (word), `current_answer` (definition), plus history and `last_updated` |
| Horoscope | `current_content`, `sign`, `horoscope_date`, `previous_1..3`, `last_updated` |

`last_updated` is `YYYY-MM-DD HH:MM:SS` and only changes when new content arrives; its UI value reads `Updated at HH:MM on DD Mon YYYY`.

## Actions

| Action | What it does |
| --- | --- |
| Refresh Content | Fetches a fresh item now and shifts the previous one into history. |
| Cycle Back Through History | Brings `previous_1` (and its paired answer) back to current and rotates the chain. |
| Send Status Request | Triggers a fresh fetch (debounced, and can be turned off). |

## Examples

### Trivia question via speech

1. Create a Trivia device.
2. In a trigger or schedule: **Refresh Content**, wait 2 seconds, speak `%%d:DEVICE_ID:state:current_content%%`, wait 5 seconds, then speak `The answer is: %%d:DEVICE_ID:state:current_answer%%`.

### Morning briefing

Speak `%%d:DEVICE_ID:state:current_content%%` from your Day in History, Word of the Day and Horoscope devices in your morning routine; with a 09:00 refresh, schedule the routine for after that.

## Notes and limitations

- The usage counter only sees this plugin's calls. Use **Set Counter** to match the API Ninjas dashboard if the key is used elsewhere.
- Deduplication is in memory; restarting the plugin clears it.
- The Cocktail device rotates through common spirits because the API needs a search term.
- Several API Ninjas parameters are premium-only (for example Word of the Day's word-type filter and Day in History's result limit), so the plugin only uses free-tier options.

## Author

Built by [Durosity](https://github.com/durosity). Bug reports and PRs welcome via [Issues](../../issues).

## License

MIT — see [LICENSE](LICENSE).
