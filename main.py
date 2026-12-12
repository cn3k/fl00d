#!/usr/bin/env python3
import argparse
import json
import statistics
import sys
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter

# hard safety limits
MAX_REQUESTS = 1000
MAX_DURATION_S = 300
MIN_DELAY_S = 0.05
MAX_TIMEOUT_S = 30
MAX_CONSECUTIVE_429 = 5
MAX_RETRY_AFTER_S = 60
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}

# defaults
DEFAULT_URL = "http://localhost:5173"
DEFAULT_REQUESTS = 100
DEFAULT_DURATION_S = 30
DEFAULT_DELAY_S = 0.25
DEFAULT_TIMEOUT_S = 3
USER_AGENT = "fl00d/0.1 (rate-limit diagnostic)"


# configuration
def parse_args(argv=None):
    p = argparse.ArgumentParser(
        prog="fl00d",
        description="Finite, authorized HTTP rate-limit and resilience testing.",
    )
    p.add_argument("--url", default=DEFAULT_URL, help=f"target URL (default: {DEFAULT_URL})")
    p.add_argument("--method", default="POST", choices=["GET", "POST"], help="HTTP method")
    p.add_argument("--payload", help="JSON body: inline string or @path/to/file.json")
    p.add_argument("--header", action="append", default=[], metavar="'Name: value'",
                   help="extra request header (repeatable); supplied at runtime, never stored")
    p.add_argument("--requests", type=int, default=DEFAULT_REQUESTS,
                   help=f"request budget (default {DEFAULT_REQUESTS}, max {MAX_REQUESTS})")
    p.add_argument("--duration", type=float, default=DEFAULT_DURATION_S,
                   help=f"max runtime in seconds (default {DEFAULT_DURATION_S}, max {MAX_DURATION_S})")
    p.add_argument("--delay", type=float, default=DEFAULT_DELAY_S,
                   help=f"seconds between requests (default {DEFAULT_DELAY_S}, min {MIN_DELAY_S})")
    p.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S,
                   help=f"connect/read timeout in seconds (default {DEFAULT_TIMEOUT_S}, max {MAX_TIMEOUT_S})")
    p.add_argument("--expect-text", help="substring the body must contain to count as an "
                                         "application-level success")
    p.add_argument("--json-out", metavar="PATH", help="also write the report as JSON")
    p.add_argument("--i-have-authorization", action="store_true",
                   help="required for non-local targets; you will also be asked to confirm")
    return p.parse_args(argv)


def validate_config(args):
    errors = []
    if not 1 <= args.requests <= MAX_REQUESTS:
        errors.append(f"--requests must be between 1 and {MAX_REQUESTS}")
    if not 0 < args.duration <= MAX_DURATION_S:
        errors.append(f"--duration must be > 0 and <= {MAX_DURATION_S}")
    if args.delay < MIN_DELAY_S:
        errors.append(f"--delay must be >= {MIN_DELAY_S}")
    if not 0 < args.timeout <= MAX_TIMEOUT_S:
        errors.append(f"--timeout must be > 0 and <= {MAX_TIMEOUT_S}")
    parsed = urlparse(args.url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        errors.append("--url must be a valid http(s) URL")
    return errors


def load_payload(raw):
    if raw is None:
        return None
    text = raw
    if raw.startswith("@"):
        with open(raw[1:], "r", encoding="utf-8") as f:
            text = f.read()
    return json.loads(text)


def parse_headers(items):
    headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    for item in items:
        if ":" not in item:
            raise ValueError(f"invalid header (expected 'Name: value'): {item!r}")
        name, value = item.split(":", 1)
        headers[name.strip()] = value.strip()
    return headers


# safety
def confirm_authorization(args):
    host = urlparse(args.url).hostname
    if host in LOCAL_HOSTS:
        return True
    if not args.i_have_authorization:
        print(f"[!] '{host}' is not a local target. re-run with --i-have-authorization "
              f"only if you own it or have explicit permission to test it.")
        return False
    print(f"[!] Non-local target: {host}")
    answer = input(f:"type the hostname to confirm you are authorized to test it: ").strip()
    if answer != host:
        print("[!] confirmation did not match. aborting...")
        return False
    return True


# statistics
class Stats:
    def __init__(self):
        self.attempts = 0
        self.http_status = {}
        self.app_success = 0
        self.connection_errors = 0
        self.timeouts = 0
        self.other_errors = 0
        self.latencies_ms = []
        self.rate_limit_headers = {}
        self.stopped_reason = "completed"

    def record_response(self, resp, elapsed_ms, app_ok):
        self.attempts += 1
        self.http_status[resp.status_code] = self.http_status.get(resp.status_code, 0) + 1
        self.latencies_ms.append(elapsed_ms)
        if app_ok:
            self.app_success += 1
        for name, value in resp.headers.items():
            low = name.lower()
            if low == "retry-after" or "ratelimit" in low or "rate-limit" in low:
                self.rate_limit_headers[name] = value

    def count_range(self, lo, hi):
        return sum(c for s, c in self.http_status.items() if lo <= s <= hi)

    def percentile(self, pct):
        if not self.latencies_ms:
            return None
        ordered = sorted(self.latencies_ms)
        rank = max(1, -(-len(ordered) * pct // 100))  # nearest-rank, ceil
        return ordered[int(rank) - 1]

    def summary(self, target, duration_s):
        lat = self.latencies_ms
        return {
            "target": target,
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "duration_seconds": round(duration_s, 2),
            "stopped_reason": self.stopped_reason,
            "total_attempts": self.attempts,
            "http_responses": {
                "by_status": dict(sorted(self.http_status.items())),
                "2xx": self.count_range(200, 299),
                "429": self.http_status.get(429, 0),
                "4xx_other": self.count_range(400, 499) - self.http_status.get(429, 0),
                "5xx": self.count_range(500, 599),
            },
            "application_success": self.app_success,
            "transport_errors": {
                "connection": self.connection_errors,
                "timeouts": self.timeouts,
                "other": self.other_errors,
            },
            "latency_ms": {
                "average": round(statistics.fmean(lat), 1) if lat else None,
                "median": round(statistics.median(lat), 1) if lat else None,
                "p95": round(self.percentile(95), 1) if lat else None,
                "max": round(max(lat), 1) if lat else None,
            },
            "rate_limit_headers": self.rate_limit_headers,
        }


# exec
def build_session(headers):
    session = requests.Session()
    session.headers.update(headers)
    adapter = HTTPAdapter(pool_connections=1, pool_maxsize=1, max_retries=0)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


def run_test(args, session, payload, stats):
    start = time.monotonic()
    deadline = start + args.duration
    consecutive_429 = 0

    try:
        for _ in range(args.requests):
            if time.monotonic() >= deadline:
                stats.stopped_reason = "max duration reached"
                break

            t0 = time.monotonic()
            try:
                resp = session.request(
                    args.method, args.url,
                    json=payload if args.method == "POST" else None,
                    timeout=args.timeout,
                    allow_redirects=False,
                )
            except requests.exceptions.Timeout:
                stats.attempts += 1
                stats.timeouts += 1
            except requests.exceptions.ConnectionError:
                stats.attempts += 1
                stats.connection_errors += 1
            except requests.exceptions.RequestException as e:
                stats.attempts += 1
                stats.other_errors += 1
                print(f"[!] request error: {type(e).__name__}: {e}", file=sys.stderr)
            else:
                elapsed_ms = (time.monotonic() - t0) * 1000
                ok = 200 <= resp.status_code < 300
                if ok and args.expect_text is not None:
                    ok = args.expect_text in resp.text
                stats.record_response(resp, elapsed_ms, ok)

                if resp.status_code == 429:
                    consecutive_429 += 1
                    if consecutive_429 >= MAX_CONSECUTIVE_429:
                        stats.stopped_reason = (f"server kept rate limiting "
                                                f"({MAX_CONSECUTIVE_429} consecutive 429s)")
                        break
                    wait = retry_after_seconds(resp)
                    if wait:
                        wait = min(wait, MAX_RETRY_AFTER_S, max(0, deadline - time.monotonic()))
                        print(f"[i] 429 received; honoring Retry-After: waiting {wait:.1f}s")
                        time.sleep(wait)
                else:
                    consecutive_429 = 0

            time.sleep(args.delay)
        else:
            stats.stopped_reason = "request budget exhausted"
    except KeyboardInterrupt:
        stats.stopped_reason = "interrupted by user"

    return time.monotonic() - start


def retry_after_seconds(resp):
    value = resp.headers.get("Retry-After")
    if value is None:
        return 0
    try:
        return max(0.0, float(value))
    except ValueError:
        return 0


# reporting
def fmt_ms(v):
    return "n/a" if v is None else f"{v:.0f} ms"


def print_report(s):
    bar = "=" * 50
    h, t, lat = s["http_responses"], s["transport_errors"], s["latency_ms"]
    d = int(s["duration_seconds"])
    print(f"\n{bar}\n{'fl00d REPORT':^50}\n{bar}\n")
    print(f"Target:              {s['target']}")
    print(f"Duration:            {d // 3600:02d}:{d % 3600 // 60:02d}:{d % 60:02d}")
    print(f"Stopped:             {s['stopped_reason']}\n")
    print(f"Total attempts:      {s['total_attempts']}\n")
    print("HTTP responses:")
    print(f"  2xx:               {h['2xx']}")
    print(f"  429 Too Many:      {h['429']}")
    print(f"  Other 4xx:         {h['4xx_other']}")
    print(f"  5xx:               {h['5xx']}")
    if h["by_status"]:
        print(f"  By status:         {h['by_status']}")
    print(f"\nApplication-level successes: {s['application_success']}\n")
    print("Transport errors:")
    print(f"  Connection errors: {t['connection']}")
    print(f"  Timeouts:          {t['timeouts']}")
    print(f"  Other:             {t['other']}\n")
    print("Response times:")
    print(f"  Average:           {fmt_ms(lat['average'])}")
    print(f"  Median:            {fmt_ms(lat['median'])}")
    print(f"  P95:               {fmt_ms(lat['p95'])}")
    print(f"  Maximum:           {fmt_ms(lat['max'])}")
    if s["rate_limit_headers"]:
        print("\nRate-limit headers seen:")
        for k, v in s["rate_limit_headers"].items():
            print(f"  {k}: {v}")
    print(f"\n{bar}\n{'TEST ' + ('INTERRUPTED' if 'interrupted' in s['stopped_reason'] else 'COMPLETED'):^50}\n{bar}")


# entry point
def main(argv=None):
    args = parse_args(argv)

    errors = validate_config(args)
    if errors:
        for e in errors:
            print(f"[!] {e}", file=sys.stderr)
        return 2

    try:
        payload = load_payload(args.payload)
        headers = parse_headers(args.header)
    except (OSError, ValueError) as e:
        print(f"[!] configuration error: {e}", file=sys.stderr)
        return 2

    if not confirm_authorization(args):
        return 1

    print(f"[+] fl00d starting: {args.method} {args.url}")
    print(f"[+] budget: {args.requests} requests / {args.duration:g}s max, "
          f"{args.delay:g}s delay, {args.timeout:g}s timeout")

    stats = Stats()
    session = build_session(headers)
    try:
        duration = run_test(args, session, payload, stats)
    finally:
        session.close()

    summary = stats.summary(args.url, duration)
    print_report(summary)

    if args.json_out:
        try:
            with open(args.json_out, "w", encoding="utf-8") as f:
                json.dump(summary, f, indent=2)
            print(f"[+] JSON report written to {args.json_out}")
        except OSError as e:
            print(f"[!] could not write JSON report: {e}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
