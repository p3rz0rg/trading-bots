#!/usr/bin/env python3
"""
healthcheck.py — is a bot's loop still alive?

    python3 healthcheck.py crypto              # exit 0 = healthy, 1 = not
    python3 healthcheck.py etf --max-age 900

Reads heartbeat_<name> in the current folder (written by the bot every loop).
Docker runs this as the container healthcheck; Synology's Container Manager
shows the result as Healthy / Unhealthy. You can also run it from cron.
"""
import argparse
import sys

import ops


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Check a bot's heartbeat")
    ap.add_argument("name", help="crypto, etf, etf_alpaca or reconcile")
    ap.add_argument("--max-age", type=int, default=600, help="seconds (default 600)")
    args = ap.parse_args(argv)
    age = ops.heartbeat_age(args.name)
    if age is None:
        print(f"{args.name}: no heartbeat yet")
        return 1
    if age > args.max_age:
        print(f"{args.name}: last heartbeat {age:.0f} s ago (limit {args.max_age} s)")
        return 1
    print(f"{args.name}: healthy, last heartbeat {age:.0f} s ago")
    return 0


if __name__ == "__main__":
    sys.exit(main())
