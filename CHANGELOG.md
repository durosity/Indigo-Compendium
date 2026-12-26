# Changelog

## 1.2.14 — 2026-12-26

### Fixed
- **Pacing message logged dozens of times a day:** when usage sat right on the monthly pace, every pause and resume was logged, with rounded figures that looked contradictory ("919 used, ~919 expected"). It now logs one plain-English line per day with exact figures; individual pauses and resumes go to the debug log.

### Changed
- **Distribute Calls allows for retries:** it now uses this period's real calls-per-refresh (retries included, capped at 2) once there are at least 50 calls of data, so the intervals it sets fit the budget without the pacer having to trim them.

## 1.2.13 — 2026-12-04

### Added
- **New devices:** Advice and Dad Joke (interval-refreshed); Word of the Day, Horoscope and Day in History (refreshed once a day at a chosen hour).
- **Allowance reset schedule:** day of month, hour and time zone (UTC, UK, US Eastern, US Pacific), with DST handled.
- **Set Counter** to set the usage count to a specific figure, e.g. from the API Ninjas dashboard.
- **Calls by source** breakdown (auto, device start, Refresh action, status request, retries, set manually).
- Option to stop Send Status Request fetching new content.
- `CFBundleURLTypes` in Info.plist for the Indigo Plugin Store.

### Fixed
- **On This Day stopped working:** API Ninjas renamed the event field from `text` to `event`, so every result was discarded. Both names are now accepted.
- **API calls far above budget:** a refresh could make up to five billed calls on any error or duplicate; On This Day alone used almost half a 3,000-call month. Refreshes now make at most two calls, HTTP errors are never retried, and date-fixed endpoints never retry for duplicates.
- **Usage counter under-counted:** it lived in plugin prefs, which Indigo only saves on a clean shutdown and which the config dialog overwrote with a stale copy on Save. It now lives in its own file, written after every call (the old count is migrated).
- **The monthly cap was never enforced.** Auto-refresh is now paced through the period, pauses at the budget, and no call is sent past the cap.
- **Disabled devices kept polling.**
- **Failed refreshes looked successful:** old content stayed and "Updated at" still changed. Failures now set the device's error state and leave `last_updated` alone.
- An unexpected exception during a refresh could make the device retry every minute.

### Changed
- Distribute Calls counts enabled devices only, assumes a 31-day period, and reserves calls for daily devices first.
- Send Status Request is debounced to 60 seconds.
