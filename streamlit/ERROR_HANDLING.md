# Subway Pulse error-handling audit

## Findings and resolution

| Area | Finding | Current behavior |
| --- | --- | --- |
| Startup | Default Streamlit error details could reveal the exception type and stack. The loading screen depended on the map and chart completing. | The app runs inside an outer boundary. The project config sets `client.showErrorDetails="none"`, turns off help links and leaves the optional agent API disabled. A blocking notice releases the loader. A missing train illustration can be skipped. |
| Weather | A raw exception caption could expose a URL, coordinates or a response. One message speculated about three unrelated causes. | The request, units, location, hours, finite values and ranges are checked. An unavailable weather feed gets a weather message. A failing model gets a station forecast message. Neither exposes provider content. |
| Daily forecast | Read failures could look identical to a day outside the saved snapshot. | Empty dates, unavailable files and invalid station-hour coverage are distinguished. The selected station can still run on demand. The map withholds missing totals. An invalid new publication never replaces the last good file. |
| Model | Imports and loading errors could disable views that do not need on-demand prediction. | Load inference dependencies when needed. Check output dates, station identity and finite values. Preserve the trained model, preprocessing, prediction method and display floor for valid negative estimates. |
| Station inventory and date controls | Missing or duplicate stations, invalid coordinates or an empty date could stop the page. | Validate identities, labels, coordinates and service ranges. Reject unrecognised map picks. Preserve navigation and offer recovery when the inventory cannot load. |
| Historical performance | Partial data could produce a false daily total or peak. Empty observations could be interpreted as zero. | Preserve hourly gaps. Withhold a full-day total and peak when predictions are incomplete. Identify partial observations and calculate mean absolute error only for paired hours. An entirely missing value reads —. |
| Map | Failure to retrieve a style or tile could leave the initial screen waiting. | Use bounded loads and a compact Retry map action. Retain marker selection and camera position when the basemap fails. A renderer failure leaves the search and station panel available. |
| Chart and table | Presentation failures could break the remaining panel. | Isolate the chart and dialog. A failed chart does not prevent reading independent metrics or exporting their data. |
| CSV | Generation ran in the main rendering path and the browser depended on a separate media request. | Guard generation, restrict exported columns to the station data schema and prepare the file with the selected day. A browser Blob supplies a local download. Creation errors get an inline retry. The browser controls saving after the download starts. |
| Browser modules | Streamlit's React error boundary could display a separate JS stack even with Python details disabled. | Handle preload errors, rejected promises and browser errors. Replace framework diagnostic content with a scoped notice and an accessible recovery action. Relay only fixed failure codes when the component bridge is available. |
| Database and jobs | PostgreSQL connection errors and API failures could escape the offline job entry points. | Only the offline ETL job uses PostgreSQL. Bound its initial connection, keep SQL parameters hidden, avoid replaying writes, dispose resources and exit nonzero on failure. The daily job and historical data builder also use the shared failure policy. |

The dashboard reads local Parquet files. It has no custom public database or REST API. The separate training experiment in `mta_demand_prediction.py` is an offline research script and is not a dashboard request path. The app does not control host startup, delivery of Streamlit itself, or browser and operating-system errors before any app code has loaded.

## Retry and freshness rules

- Idempotent HTTP reads and the initial database connection get at most three attempts total. The normal backoffs are 350 and 700 ms. Only transient failures qualify, including timeouts, interrupted connections, HTTP 408, 425, 429, 500, 502, 503 and 504. A short Retry-After takes precedence. Longer or unrecognised waits end the automatic attempt sequence.
- Live weather uses a 2-second connect timeout and a 5-second read timeout. The offline weather job uses 6 and 30 seconds. Large ETL pages use 8 and 60 seconds. PostgreSQL gets an 8-second connection timeout. The browser bounds each app-managed CARTO fetch, including its response body, at 4.5 seconds.
- A timed rerun can try a transient failure again after five minutes. Other failures wait for a relevant input or file change, explicit recovery or a new session. Timers do not replay writes.
- A live failure first uses the validated daily station forecast when available. The notice names that source and its retrieval time. Daily weather older than 30 hours is marked stale, allowing for the daily publishing schedule.
- On-demand weather retains the existing 30-minute cache. A previously validated on-demand result can serve as a labelled stale fallback for up to three hours if the station, location, borough, service date, mode and model file revisions still match.
- The session retains at most one successful snapshot per file source for up to 24 hours after a failed read. Full-day datasets are keyed by service day and station inventory. The selected station and hour are sliced afresh from those records. Historical and daily sources have separate keys. Retrieval times are shown in New York time.
- Missing numbers display as em dashes. CSV cells with missing values are empty. Genuine measured zeroes remain zero.

## Diagnostics and operations

`resilience.py` separates public message codes from structured diagnostic records. Search the server log for `subway_pulse`. Each record contains UTC time, component, category, available station and service context, retry attempt, exception types and the complete frame sequence for chained exceptions. HTTP status, operating system error numbers, SQLSTATE and fixed validation reasons are included when available. Raw third-party messages, response bodies, SQL text, request URLs, source lines, full file paths, local variables and arbitrary browser payloads are excluded. Restricted log access and retention must be configured on the host. Error code delivery from the browser depends on a working connection to Streamlit.

Keep the root `.streamlit/config.toml` with the app. Launch Streamlit from the repository root. To change copy or retry policy, edit `resilience.py`. The frontend has a small fixed vocabulary in `assets/recovery.js`. Keep both vocabularies free of exception interpolation.

## Visual review

The design keeps the station, route bullets, chart and map as the focus. The original failure panel combined a generic red alert, a technical caption and a separate retry button. Network and history failures used different treatments. The revised messages sit directly beside the affected feature.

| Pass | Treatment |
| --- | --- |
| Spacing | Group the notice and action with an 8 px gap and 12 px inset. |
| Color | Use muted amber for recoverable interruptions, restrained red for blocked features and neutral secondary text for information. |
| Icons | Keep existing weather and download symbols. Add no warning badges. |
| Copy | Identify the affected function. Name the fallback and its time only when relevant. |
| Type | Retain the dashboard font and use compact 14 px notice text. |
| Layout | Keep the selected station, metrics, chart space and actions in their usual positions. |
| Details | Use a short rule, keyboard-operable actions, visible focus and alert or status semantics. |
| Visuals | Preserve the transit map, station route circles and hourly peak. |
| Motion | Release the arrival screen on a blocking failure. Retry the affected operation without replaying the arrival. |

Design review used [Unslop by Damir Sokolovsky](https://github.com/heydamir/unslop), licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).

## Verification

Run the offline tests from the project root with app dependencies installed. Install SQLAlchemy and python-dotenv to include the simulated PostgreSQL outage. The browser suites require Python Playwright and Chromium. Set `STREAMLIT_PYTHON` to the app interpreter if it is outside `.venv`.

```sh
python -m unittest discover -s tests -p 'test_*.py'
python tests/check_recovery.py
python tests/check_arrival.py
python tests/check_theme_motion.py http://localhost:8501
```

The last check expects a running Streamlit server. The recovery suite starts a separate loopback server, injects failures, checks that planted sensitive strings do not reach UI or logs and tests desktop and mobile layouts in both color schemes. Its temporary fixture is never enabled in the production app. The database test uses a simulated driver error and makes no production connection.
