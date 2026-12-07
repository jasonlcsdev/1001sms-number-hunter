#!/usr/bin/env python3
"""Keep trying to rent a number on 1001sms.com until one matches your rules,
then wait for the SMS and print the code.

Python port of sms-hunter.ps1, same options and behaviour.

Your session is read from environment variables, never from this file:
  SMS1001_TOKEN        value of the __Secure-next-auth.session-token cookie (required)
  SMS1001_EMAIL        account e-mail the site adds to cancel/check-sms calls (optional)
  SMS1001_FINGERPRINT  value of the x-device-fingerprint header (optional)

Examples:
  python sms_hunter.py --list-services telegram
  python sms_hunter.py --service apple --list-countries
  python sms_hunter.py --dry-run
  python sms_hunter.py --service apple --country turkey --reject-prefixes 510
"""
from __future__ import annotations

import argparse
import os
import random
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlparse

import requests

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:140.0) Gecko/20100101 Firefox/140.0"

COLORS = {"gray": "\033[90m", "green": "\033[92m", "yellow": "\033[93m",
          "red": "\033[91m", "cyan": "\033[96m"}
RESET = "\033[0m"


class SessionExpired(Exception):
    pass


@dataclass
class Order:
    id: str
    number: str
    price: float
    expires: datetime
    since: float = field(default_factory=time.monotonic)


@dataclass
class ApiResult:
    ok: bool
    data: dict | None = None
    error: str | None = None
    status: int | None = None


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--service", default="apple", help="service slug as in the site URL")
    p.add_argument("--country", default="turkey", help="country slug as in the site URL")
    p.add_argument("--dial-code", help="country code stripped before checking prefixes (looked up if omitted)")
    p.add_argument("--reject-prefixes", nargs="*", default=[], help="local prefixes to refund automatically, e.g. 510")
    p.add_argument("--exclude-providers", nargs="*", default=[],
                   help="'provider' or 'provider/operator' to skip, e.g. grizzlysms/default")
    p.add_argument("--max-price", type=float, default=3.75)
    p.add_argument("--per-minute", type=int, default=6, help="purchase attempts per minute")
    p.add_argument("--max-pending", type=int, default=3, help="rejected numbers awaiting refund at the same time")
    p.add_argument("--max-rejected", type=int, default=40, help="stop after this many rejected numbers")
    p.add_argument("--cancel-after", type=int, default=75, help="seconds before the first cancel attempt")
    p.add_argument("--no-watch", action="store_true", help="do not wait for the SMS")
    p.add_argument("--keep-if-no-sms", action="store_true", help="do not cancel the number if no SMS arrives")
    p.add_argument("--dry-run", action="store_true", help="list operators, buy nothing")
    p.add_argument("--list-services", nargs="?", const="", metavar="SEARCH",
                   help="list service slugs (popular ones, or those matching SEARCH) and exit")
    p.add_argument("--list-countries", action="store_true",
                   help="list countries for --service with price and stock, and exit")
    p.add_argument("--log-file", help="also write the log to this file")
    p.add_argument("--base-url", default="https://www.1001sms.com")
    return p.parse_args()


class Hunter:
    def __init__(self, args: argparse.Namespace, token: str | None):
        self.a = args
        self.base = args.base_url.rstrip("/")
        self.http = requests.Session()
        self.http.headers.update({"User-Agent": UA, "Referer": f"{self.base}/", "Origin": self.base})
        fingerprint = os.environ.get("SMS1001_FINGERPRINT")
        if fingerprint:
            self.http.headers["x-device-fingerprint"] = fingerprint
        if token:
            self.http.cookies.set("__Secure-next-auth.session-token", token,
                                  domain=urlparse(self.base).hostname, path="/", secure=True)
        email = os.environ.get("SMS1001_EMAIL")
        self.email_query = f"?email={quote(email, safe='')}" if email else ""
        self.delay = max(1, 60 // max(1, args.per_minute))
        self.pending: list[Order] = []

    # ------------------------------------------------------------ helpers
    def log(self, msg: str, color: str = "gray") -> None:
        line = f"{datetime.now():%H:%M:%S} {msg}"
        print(f"{COLORS.get(color, '')}{line}{RESET}", flush=True)
        if self.a.log_file:
            with open(self.a.log_file, "a", encoding="utf-8") as f:
                f.write(line + "\n")

    def api(self, method: str, path: str, body: dict | None = None) -> ApiResult:
        try:
            r = self.http.request(method, self.base + path, json=body, timeout=30)
        except requests.RequestException as e:
            return ApiResult(False, error=str(e))
        if r.status_code == 401:
            raise SessionExpired("Session expired or invalid (401). Copy a fresh session cookie.")
        try:
            j = r.json()
        except ValueError:
            return ApiResult(False, error=f"HTTP {r.status_code}: {r.text[:200]}", status=r.status_code)
        if r.ok and j.get("success"):
            return ApiResult(True, data=j.get("data"), status=r.status_code)
        return ApiResult(False, error=j.get("error") or j.get("message") or f"HTTP {r.status_code}",
                         status=r.status_code)

    @staticmethod
    def parse_time(value: str) -> datetime:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone()

    def operators(self) -> list[dict]:
        r = self.api("GET", f"/api/pricing/operators?service={self.a.service}&country={self.a.country}"
                            f"&provider=all&lang=en")
        if not r.ok:
            self.log(f"Operator list failed: {r.error}", "yellow")
            return []
        ops = [o for o in r.data.get("operators", [])
               if o["count"] > 0 and o["price"] <= self.a.max_price
               and o["provider"] not in self.a.exclude_providers
               and f"{o['provider']}/{o['operator']}" not in self.a.exclude_providers]
        return sorted(ops, key=lambda o: o["price"])

    def get_json(self, path: str) -> dict | None:
        """GET for the catalogue endpoints, which do not use the {success, data} envelope."""
        try:
            r = self.http.get(self.base + path, timeout=60)
            r.raise_for_status()
            return r.json()
        except (requests.RequestException, ValueError) as e:
            self.log(f"{path} failed: {e}", "red")
            return None

    def services(self, search: str) -> list[dict]:
        j = self.get_json("/api/content/services?lang=en")
        items = (j or {}).get("services", [])
        if search:
            s = search.lower()
            items = [x for x in items if s in x["slug"].lower() or s in x["name"].lower()]
        else:
            items = [x for x in items if x.get("popular")]
        return sorted(items, key=lambda x: x.get("rank") or 10**9)

    def countries(self) -> list[dict]:
        j = self.get_json(f"/api/services/prices?product={quote(self.a.service)}&lang=en")
        rows = (j or {}).get("data") or []
        return sorted((r for r in rows if r.get("available")), key=lambda r: r["price"])

    def resolve_dial_code(self) -> None:
        if self.a.dial_code:
            return
        row = next((r for r in self.countries() if r["countrySlug"] == self.a.country), None)
        code = (row or {}).get("phoneCode", "").lstrip("+")
        if code:
            self.a.dial_code = code
            self.log(f"Dial code for {self.a.country}: +{code}")
        elif self.a.reject_prefixes:
            raise SystemExit(f"Could not find the dial code of '{self.a.country}', pass --dial-code.")
        else:
            self.a.dial_code = ""

    def rejected(self, number: str) -> bool:
        local = number.lstrip("+")
        if self.a.dial_code and local.startswith(self.a.dial_code):
            local = local[len(self.a.dial_code):]
        return any(local.startswith(p) for p in self.a.reject_prefixes)

    # ------------------------------------------------------------ refunds
    def cancel(self, o: Order) -> str:
        r = self.api("POST", f"/api/numbers/{o.id}/cancel{self.email_query}")
        if r.ok:
            self.log(f"   refunded {o.number}: +{r.data.get('refundAmount')}", "green")
            return "done"
        if r.error and "Already refunded" in r.error:
            self.log(f"   {o.number} was already refunded", "green")
            return "done"
        if r.error and "waiting period" in r.error:
            return "wait"
        self.log(f"   cancel {o.number}: {r.error}", "yellow")
        return "error"

    def update_pending(self) -> None:
        for o in list(self.pending):
            if time.monotonic() - o.since < self.a.cancel_after:
                continue
            if self.cancel(o) == "done":
                self.pending.remove(o)
            else:
                o.since = time.monotonic() - self.a.cancel_after + 20  # retry in ~20 s

    def wait_refunds(self) -> None:
        if not self.pending:
            return
        self.log(f"Waiting for {len(self.pending)} refund(s)...")
        end = time.monotonic() + 6 * 60
        while self.pending and time.monotonic() < end:
            self.update_pending()
            if self.pending:
                time.sleep(15)
        for o in self.pending:
            self.log(f"NOT REFUNDED: {o.number} (order {o.id}), cancel it on the website.", "red")

    # ------------------------------------------------------------ main steps
    def hunt(self) -> Order | None:
        n = rejected = 0
        try:
            while True:
                ops = self.operators()
                if not ops:
                    self.log(f"No operator with stock under {self.a.max_price}")
                    time.sleep(self.delay)
                    continue
                for op in ops:
                    self.update_pending()
                    if len(self.pending) >= self.a.max_pending:
                        self.log(f"{len(self.pending)} numbers awaiting refund, purchases paused")
                        time.sleep(15)
                        continue
                    n += 1
                    tag = f"[{n}] {op['provider']}/{op['operator']}"
                    r = self.api("POST", "/api/numbers/purchase", {
                        "country": self.a.country, "operator": op["operator"], "service": self.a.service,
                        "purchaseType": "activation", "provider": op["provider"], "lang": "en"})
                    if r.ok:
                        o = Order(r.data["id"], r.data["phoneNumber"], r.data.get("price"),
                                  self.parse_time(r.data["expiresAt"]))
                        if self.rejected(o.number):
                            rejected += 1
                            self.pending.append(o)
                            self.log(f"{tag} rejected prefix: {o.number} -> refund queued "
                                     f"({rejected}/{self.a.max_rejected})", "yellow")
                            if rejected >= self.a.max_rejected:
                                self.log("Too many rejected numbers, stopping.", "red")
                                return None
                        else:
                            self.log(f"{tag} GOT {o.number} ({o.price}), expires {o.expires:%H:%M}", "green")
                            self.log(f"Order id: {o.id}", "green")
                            print("\a", end="", flush=True)
                            return o
                    else:
                        self.log(f"{tag} : {r.error}")
                    time.sleep(self.delay + random.randint(0, 2))
        finally:
            self.wait_refunds()  # also runs on Ctrl+C

    def watch_sms(self, o: Order) -> None:
        self.log(f"Waiting for the SMS on {o.number} until {o.expires:%H:%M}...", "cyan")
        while datetime.now(timezone.utc) < o.expires:
            r = self.api("GET", f"/api/numbers/{o.id}/check-sms{self.email_query}")
            if r.ok and r.data.get("hasMessage"):
                for m in r.data.get("messages", []):
                    self.log(f"SMS from {m.get('sender')}: {m.get('message')}", "green")
                    if m.get("code"):
                        self.log(f"CODE: {m['code']}", "green")
                print("\a", end="", flush=True)
                return
            time.sleep(5)
        self.log("No SMS before expiry.", "yellow")
        if self.a.keep_if_no_sms:
            return
        for _ in range(10):
            if self.cancel(o) != "wait":
                return
            time.sleep(20)


def main() -> int:
    args = parse_args()
    token = os.environ.get("SMS1001_TOKEN")
    browsing = args.list_services is not None or args.list_countries
    if not token and not browsing:
        print("Set SMS1001_TOKEN to your session cookie first (see README).", file=sys.stderr)
        return 2
    if os.name == "nt":
        os.system("")  # enable ANSI colours in the Windows console
    h = Hunter(args, token)
    try:
        if args.list_services is not None:
            for s in h.services(args.list_services):
                print(f"{s['slug']:<28} {s['name'][:30]:<30} {', '.join(s.get('providers', []))}")
            return 0
        if args.list_countries:
            for c in h.countries():
                rate = f"{c['successRate']}%" if c.get("successRate") is not None else "-"
                print(f"{c['countrySlug']:<24} {c['phoneCode'] or '?':<6} {c['price']:>6} "
                      f"{c['count']:>10} {rate:>5}  {c['provider']}")
            return 0
        h.resolve_dial_code()
        if args.dry_run:
            for o in h.operators():
                print(f"{o['provider']:<12} {o['operator']:<10} {o['price']:>6} {o['count']:>7}")
            return 0
        order = h.hunt()
        if order and not args.no_watch:
            h.watch_sms(order)
        return 0 if order else 1
    except SessionExpired as e:
        h.log(str(e), "red")
        return 3
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
