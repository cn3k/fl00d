# fl00d

a tiny python script that pokes your own app with a limited number of HTTP requests and tells you how it holds up. rate limits, errors, timeouts, how slow things get, all in one little report.

it's a measuring tool, not a flooding tool. the limits are built in on purpose.

## Disclaimer

[!] only use this on stuff you own or have explicit permission to test. don't use it for anything malicious, it's not made for that and it won't help you with it anyway.

## Features

- every run is finite: a request budget and a max duration, no endless mode
- hard caps you can't raise from the command line
- a 429 is treated as "ok, slow down", not as something to get around
- no retries, no proxy or identity rotation, no evasion tricks
- http responses and connection problems are counted separately
- average, median, P95 and max response times
- ctrl+c prints a partial report instead of throwing your numbers away
- optional JSON export
- one file, one dependency (`requests`)

## Usage

```
git clone https://github.com/cn3k/fl00d.git
cd fl00d
pip install requests
python fl00d.py --url http://localhost:8000
```

some more examples:

```
python fl00d.py --url http://localhost:5173 --payload @payload.json --requests 200
python fl00d.py --url http://localhost:8000 --payload '{"a": 1}' --expect-text ok
python fl00d.py --url http://localhost:8000 --header "Authorization: Bearer xyz" --json-out report.json
```

## Options

| Option | Default | What it does |
|---|---|---|
| `--url` | `http://localhost:5173` | what to test |
| `--method` | `POST` | `GET` or `POST` |
| `--payload` | none | JSON body, inline or `@file.json` |
| `--header` | none | extra header like `"Name: value"`, can be repeated |
| `--requests` | `100` | how many requests to send (max `1000`) |
| `--duration` | `30` | max runtime in seconds (max `300`) |
| `--delay` | `0.25` | seconds between requests (min `0.05`) |
| `--timeout` | `3` | seconds before a request counts as timed out (max `30`) |
| `--expect-text` | none | text the response must contain to count as a real success |
| `--json-out` | none | also save the report as a JSON file |
| `--i-have-authorization` | off | needed for anything that isn't localhost |

### Other targets

localhost just works. anything else needs `--i-have-authorization` and you'll have to type the hostname to confirm.
if the server keeps answering 429, fl00d gives up after a few in a row and honors `Retry-After` while it waits.

## Example

```
==================================================
                   fl00d REPORT
==================================================

Target:              http://localhost:8000
Duration:            00:00:08
Stopped:             request budget exhausted

Total attempts:      30

HTTP responses:
  2xx:               20
  429 Too Many:      4
  Other 4xx:         0
  5xx:               3

Transport errors:
  Connection errors: 0
  Timeouts:          3

Response times:
  Average:           2 ms
  Median:            2 ms
  P95:               2 ms
  Maximum:           2 ms

==================================================
                  TEST COMPLETED
==================================================
```

## License

[MIT](LICENSE)
