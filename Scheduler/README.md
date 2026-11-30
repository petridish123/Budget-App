# Raspberry Pi Scheduler

A small Python 3.10+ scheduler that accepts timed jobs over HTTP, keeps them in a priority queue, and persists them in SQLite. It uses only the Python standard library, including `sqlite3`, so there are no packages to install.

The code is split by responsibility: `job.py` defines the job object and time parsing, `script_safety.py` screens Python files, `storage.py` handles SQLite, `job_scheduler.py` manages the priority queue and runs scripts, and `http_api.py` handles HTTP requests. Run `scheduler.py` as the application entry point.

## Run it

On the Pi, copy this folder to the device and make a scripts folder containing the Python files the scheduler is allowed to run:

```sh
cd Scheduler
mkdir -p scripts data
python3 scheduler.py
```

The service listens on `127.0.0.1:8080` by default. Jobs and status live in `data/scheduler.sqlite3`; output from each job is written to `data/logs/<job_id>.log`. Pending work survives a restart. A process interruption during a running job can cause that job to run again after restart, so scripts should be safe to repeat.

To accept jobs from another machine on your network, set a bearer token and bind to the Pi's LAN address:

```sh
export SCHEDULER_TOKEN='replace-with-a-long-random-token'
python3 scheduler.py --host 192.168.1.50 --port 8080
```

Binding to a non-loopback address requires `SCHEDULER_TOKEN`. Keep the token private and only expose the service on a trusted network. You can also set `SCHEDULER_DATA_DIR`, `SCHEDULER_SCRIPTS_DIR`, `SCHEDULER_HOST`, and `SCHEDULER_PORT` to choose paths and listener settings. The script execution timeout defaults to one hour and can be changed with `--script-timeout`.

## Submit a job

`POST /jobs` accepts an ISO 8601 `run_at` with a timezone and an ordered list of Python file names. Files must already exist directly inside the configured scripts directory. The scheduler runs each file in order using the same Python interpreter, without a shell.

```json
{
  "run_at": "2026-12-01T08:00:00-07:00",
  "files": ["weekly_summary.py", "email_report.py"]
}
```

Send it to a local scheduler:

```sh
curl -X POST http://127.0.0.1:8080/jobs \
  -H 'Content-Type: application/json' \
  --data-binary @job.json
```

For a remote scheduler, use the Pi's address and add `-H 'Authorization: Bearer <token>'`. A successful response includes the generated `job_id`. Use `GET /jobs` to view queued, completed, and failed jobs; it accepts the same authorization header. Failed script output and trace details are available in the job log and status response.

## Optional SQLite table and records

A job may include a `sqlite` object. Its `schema` describes a table and columns, while `rows` contains the values to insert. The service creates the table if needed and inserts rows when it receives the job. Table and column names must be simple identifiers; column types are limited to `INTEGER`, `REAL`, `TEXT`, `BLOB`, and `NUMERIC`. Optional column flags are `primary_key`, `not_null`, `unique`, and `autoincrement` (which requires an `INTEGER` primary key). Values are bound as SQL parameters. This is a small JSON ERD format, not raw SQL.

```json
{
  "run_at": "2026-12-01T08:00:00-07:00",
  "files": ["weekly_summary.py"],
  "sqlite": {
    "schema": {
      "table": "transactions",
      "columns": [
        {"name": "id", "type": "INTEGER", "primary_key": true, "autoincrement": true},
        {"name": "date", "type": "TEXT", "not_null": true},
        {"name": "transaction_name", "type": "TEXT", "not_null": true},
        {"name": "trans_amount", "type": "REAL", "not_null": true}
      ]
    },
    "rows": [
      {"date": "2026-11-30", "transaction_name": "Groceries", "trans_amount": 42.75}
    ]
  }
}
```

The table is stored in the same `scheduler.sqlite3` file as the queue. For a multi-table schema with relationships, send the SQL source as a string instead. The scheduler accepts it as `"sqlite": {"sql": "..."}` (or as a string value for `"sqlite"`). This mode supports `CREATE TABLE`, `CREATE INDEX`, and `PRAGMA foreign_keys = ON`; other statements, including `DROP`, data changes, triggers, views, and other PRAGMAs, are rejected. Foreign-key checking is enabled on every scheduler database connection.

For example, the contents of `budget_tables.sql` can be sent in a job like this (with the SQL string escaped as valid JSON):

```json
{
  "run_at": "2026-12-01T08:00:00-07:00",
  "files": ["weekly_summary.py"],
  "sqlite": {
    "sql": "PRAGMA foreign_keys = ON;\nCREATE TABLE categories (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);\nCREATE TABLE transactions (id INTEGER PRIMARY KEY, transaction_date TEXT NOT NULL, name TEXT NOT NULL, amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0), transaction_type TEXT NOT NULL CHECK (transaction_type IN ('expense', 'income', 'transfer')), category_id INTEGER, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, FOREIGN KEY (category_id) REFERENCES categories(id));\nCREATE INDEX idx_transactions_date ON transactions(transaction_date);"
  }
}
```

## Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/jobs` | Validate and queue a timed job; optionally create a table and insert rows |
| `GET` | `/jobs` | List job status and timing information |

The service accepts JSON bodies up to 1 MiB. It runs one job at a time, ordered by the requested run time. Each script's exit code determines whether its job completes or fails.

## Script safety screening

Before accepting a job, the scheduler parses every selected Python file and rejects syntax errors, files larger than 1 MiB, and detected uses of common high-risk operations. It screens again immediately before execution in case a queued file was changed. Rejected jobs receive an HTTP `400` response with the filename, line number, and matched reason; a script that changes after queuing is marked failed instead of being run.

The current policy blocks imports of `subprocess`, `ctypes`, `multiprocessing`, `pty`, `commands`, `pickle`, and `marshal`; dynamic execution and import helpers such as `eval`, `exec`, and `importlib.import_module`; common process launching and destructive `os`/`shutil` operations; writes through `open`; and common `pathlib` file deletion or write methods. It still permits normal `os.path`, SQLite, and network/email libraries.

This is a source-code screening rule set, not an operating-system sandbox. It catches the listed patterns and straightforward aliases, but cannot prove arbitrary Python code harmless or detect every indirect technique. Run the service under a dedicated, low-privilege account and keep its scripts directory limited to code you trust.
