"""Priority queue and script execution worker."""

from __future__ import annotations

import heapq
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from job import Job
from script_safety import inspect_python_script
from storage import SchedulerStore


class JobScheduler:
    def __init__(self, store: SchedulerStore, scripts_dir: Path, logs_dir: Path, script_timeout: int):
        self.store = store
        self.scripts_dir = scripts_dir.resolve()
        self.logs_dir = logs_dir
        self.script_timeout = script_timeout
        self.condition = threading.Condition()
        self.queue: list[tuple[float, int, Job]] = []
        self.sequence = 0
        for job in self.store.get_pending_jobs():
            self._push(job)

    def enqueue(self, job: Job) -> None:
        self.store.enqueue_job(job)
        self._push(job)

    def list_jobs(self) -> list[dict]:
        return self.store.list_jobs()

    def add_sqlite_records(self, payload: object) -> dict:
        return self.store.add_sqlite_records(payload)

    def _push(self, job: Job) -> None:
        with self.condition:
            self.sequence += 1
            heapq.heappush(self.queue, (job.run_at, self.sequence, job))
            self.condition.notify()

    def run_forever(self) -> None:
        while True:
            with self.condition:
                while not self.queue:
                    self.condition.wait()
                run_at, _, job = self.queue[0]
                delay = run_at - time.time()
                if delay > 0:
                    self.condition.wait(timeout=delay)
                    continue
                heapq.heappop(self.queue)
            self._execute(job)

    def _execute(self, job: Job) -> None:
        self.store.mark_running(job.job_id)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        log_path = self.logs_dir / f"{job.job_id}.log"
        failure = None
        try:
            approved_scripts = []
            for name in job.files:
                script_path = (self.scripts_dir / name).resolve()
                script_path.relative_to(self.scripts_dir)
                if script_path.suffix.lower() != ".py" or not script_path.is_file():
                    raise RuntimeError(f"Scheduled Python script is missing: {name}")
                violations = inspect_python_script(script_path)
                if violations:
                    raise RuntimeError(f"Scheduled script rejected: {name}: " + "; ".join(violations))
                approved_scripts.append((name, script_path))

            with log_path.open("ab") as log_file:
                for name, script_path in approved_scripts:
                    log_file.write(f"\n--- {name} started {datetime.now(timezone.utc).isoformat()} ---\n".encode())
                    log_file.flush()
                    subprocess.run(
                        [sys.executable, str(script_path)],
                        cwd=str(self.scripts_dir),
                        stdout=log_file,
                        stderr=subprocess.STDOUT,
                        timeout=self.script_timeout,
                        check=True,
                    )
        except Exception as exc:
            failure = str(exc)[:1000]
            print(f"Job {job.job_id} failed: {failure}", file=sys.stderr, flush=True)
        self.store.finish_job(job.job_id, failure)
