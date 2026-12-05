# Private budget dashboard

This directory contains the browser dashboard and a small read-only API server for the existing SQLite budget database. It is designed to run on the Raspberry Pi and be reached through a Cloudflare Tunnel. The browser page lists all transactions for a selected month and shows the expense total; each row already displays its category or “Uncategorized” to leave room for classification later.

## Run locally on the Pi

The server uses Python's standard library. From the repository root:

```sh
BUDGET_DB="$(pwd)/Scheduler/data/scheduler.sqlite3" python3 Cloudflare-dashboard/server.py
```

It listens only on `127.0.0.1:8787`. Open `http://127.0.0.1:8787` on the Pi to check the page. Set `BUDGET_DB` to the exact SQLite file used by the importer if it is elsewhere. Do not bind this server to `0.0.0.0`; Cloudflare Tunnel should connect to the local listener.

## Cloudflare Tunnel

Create a Cloudflare Tunnel in Zero Trust and configure a published application hostname to forward to `http://localhost:8787`. Require Cloudflare Access login for that hostname. Do not create a public bypass policy. Keep the tunnel connector credential restricted to the Pi service account and do not commit it. The local dashboard server itself has no login; its protection depends on restricting it to loopback and enforcing Access at the tunnel edge.

## API shape

`GET /api/transactions?month=YYYY-MM` returns transactions for that month, including `transaction_date`, `name`, `amount_cents`, `transaction_type`, and nullable `category`. `monthly_total_cents` sums expenses only. The API is read-only; categorization and edits are not enabled yet. Values are inserted into the DOM as text, and the API does not return email bodies, senders, subjects, or message IDs.

The server reads the existing `transactions` and `categories` tables from `Budget-pipeline/budget_tables.sql`. It currently expects `transaction_date`, `name`, `amount_cents`, `transaction_type`, and `category_id` columns.
