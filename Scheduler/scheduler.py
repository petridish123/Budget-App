#!/usr/bin/env python3
"""Command-line entry point for the Raspberry Pi scheduler."""

from __future__ import annotations

import argparse
import ipaddress
import os
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

from http_api import make_handler
from job_scheduler import JobScheduler
from storage import SchedulerStore


def main() -> None:
    parser = argparse.ArgumentParser(description="Run a persistent Raspberry Pi file scheduler")
    parser.add_argument("--host", default=os.environ.get("SCHEDULER_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("SCHEDULER_PORT", "8080")))
    parser.add_argument("--data-dir", type=Path, default=Path(os.environ.get("SCHEDULER_DATA_DIR", "data")))
    parser.add_argument("--scripts-dir", type=Path, default=Path(os.environ.get("SCHEDULER_SCRIPTS_DIR", "scripts")))
    parser.add_argument("--script-timeout", type=int, default=3600)
    args = parser.parse_args()

    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if args.script_timeout <= 0:
        parser.error("--script-timeout must be positive")
    try:
        address = ipaddress.ip_address(args.host)
        if not address.is_loopback and not os.environ.get("SCHEDULER_TOKEN"):
            parser.error("Set SCHEDULER_TOKEN before binding beyond localhost")
    except ValueError:
        parser.error("--host must be an IP address")

    args.data_dir.mkdir(parents=True, exist_ok=True)
    args.scripts_dir.mkdir(parents=True, exist_ok=True)
    store = SchedulerStore(args.data_dir / "scheduler.sqlite3")
    scheduler = JobScheduler(store, args.scripts_dir, args.data_dir / "logs", args.script_timeout)
    worker = threading.Thread(target=scheduler.run_forever, name="scheduler-worker", daemon=True)
    worker.start()

    server = ThreadingHTTPServer(
        (args.host, args.port),
        make_handler(scheduler, os.environ.get("SCHEDULER_TOKEN")),
    )
    print(f"Scheduler listening on http://{args.host}:{args.port}", flush=True)
    print(f"Scripts directory: {args.scripts_dir.resolve()}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Stopping scheduler", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
