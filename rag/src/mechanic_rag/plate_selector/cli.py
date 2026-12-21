"""Command-line entry point for the selector registration lookup."""

from __future__ import annotations

import argparse
import json
import sys

from .client import Client
from .core import STATE_CODES


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="plate-selector",
        description="Look up a vehicle by registration (or VIN) through the selector JSON API.",
    )
    parser.add_argument("plates", nargs="?", default="", help="registration(s), comma-separated for a batch")
    parser.add_argument("-s", "--state", default="VIC", help="state: " + ", ".join(STATE_CODES) + " (default VIC)")
    parser.add_argument("--identifier", default="registration", choices=["registration", "vin"])
    parser.add_argument("--batch", action="store_true", help="look up a comma-separated list")
    parser.add_argument("--no-tor", action="store_true", help="do not fall back to Tor under a soft block")
    parser.add_argument("--tor-proxy", default="socks5h://127.0.0.1:9150")
    parser.add_argument("--tor-lanes", type=int, default=8)
    parser.add_argument("--serve", action="store_true", help="run the warm-lookup daemon (sub-second calls)")
    parser.add_argument("--socket", default=None, help="warm daemon Unix socket (default: temp dir)")
    parser.add_argument("--daemon", action="store_true", help="send the lookup to a running warm daemon")
    parser.add_argument("--no-daemon", action="store_true", help="do not auto-use a running warm daemon")
    args = parser.parse_args(argv)

    if args.serve:
        from .warm import WarmDaemon

        daemon = WarmDaemon(args.socket, lanes=args.tor_lanes)
        print(f"plate-selector warm daemon listening on {daemon.socket_path}", flush=True)
        daemon.serve_forever()
        return 0

    if not (args.daemon or args.no_daemon):
        from . import warm

        args.daemon = warm.daemon_running(args.socket)

    if args.daemon:
        from . import warm

        try:
            if args.batch:
                plates = [p.strip() for p in args.plates.split(",") if p.strip()]
                results = [warm.request_lookup(p, args.state, args.identifier, socket_path=args.socket)
                           for p in plates]
                print(json.dumps(results, indent=2))
                return 0 if any(r.get("found") for r in results) else 2
            result = warm.request_lookup(args.plates, args.state, args.identifier, socket_path=args.socket)
            print(json.dumps(result, indent=2))
            return 0 if result.get("found") or result.get("candidates") else 2
        except (OSError, RuntimeError) as exc:
            print(json.dumps({"error": f"warm daemon unavailable: {exc}"}, indent=2), file=sys.stderr)
            return 1

    client = Client(
        use_tor=not args.no_tor,
        tor_proxy=args.tor_proxy,
        tor_lanes=args.tor_lanes,
    )
    try:
        if args.batch:
            plates = [p.strip() for p in args.plates.split(",") if p.strip()]
            results = client.lookup_many([(p, args.state) for p in plates])
            print(json.dumps(results, indent=2))
            return 0 if any(r.get("found") for r in results) else 2
        result = client.lookup(args.plates, args.state, args.identifier)
        print(json.dumps(result, indent=2))
        if result.get("error") and not result.get("candidates"):
            return 1
        return 0 if result.get("found") or result.get("candidates") else 2
    except ValueError as exc:
        print(json.dumps({"error": str(exc)}, indent=2), file=sys.stderr)
        return 1
    finally:
        client.close()
