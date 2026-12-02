# Budget email pipeline

This worker reads every message carrying one configured Gmail label, parses transaction fields in memory, inserts only transaction values into SQLite, and emails the authenticated Gmail account a seven-day expense total. It uses Gmail OAuth 2.0 with `gmail.readonly` to read messages and `gmail.send` to send the report. Email bodies, subjects, senders, and message IDs are not stored in the database. Messages that do not match the required patterns are skipped and counted in the run summary.

The Gmail API returns messages filtered by label ID, and the worker resolves the configured label name before listing messages. See Google's [Python Gmail API quickstart](https://developers.google.com/workspace/gmail/api/quickstart/python) and [`users.messages.list`](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/list) reference.

## Setup

1. In Google Cloud, enable the Gmail API and create an OAuth client for a **Desktop app**. Download its client JSON as `credentials.json` in this folder. [credentials.example.json](credentials.example.json) shows the file shape; use Google's downloaded file instead of the placeholders. Google documents these steps in the [Gmail API quickstart](https://developers.google.com/workspace/gmail/api/quickstart/python).
2. Install Python 3.10 or later, create a virtual environment, and install the dependencies:

   ```sh
   cd Budget-pipeline
   python3 -m venv .venv
   . .venv/bin/activate
   python -m pip install -r requirements.txt
   ```

3. Copy `config.example.json` to `config.json`. Set `gmail.label_name` to the exact Gmail label and configure the amount and name patterns to match the transaction email body. The included patterns match a charge-alert sentence like `... was charged $12.34 at Example Store.` The transaction date comes from when Gmail received the message.
4. Add `gmail.readonly` and `gmail.send` to the OAuth consent screen's Data Access scopes. Authorize once and run an import:

   ```sh
   python job.py authorize
   python job.py run
   ```

The first command opens Google's OAuth consent flow and saves a refresh token as `token.json`. Since the worker now needs `gmail.send`, run `python job.py authorize` again to replace an older read-only token. The report is sent from and to the Gmail account authorized by OAuth. On a headless Pi, complete authorization on a trusted machine and securely copy both OAuth files to the Pi, or use SSH port forwarding for the local OAuth callback. Keep `credentials.json`, `token.json`, and `config.json` private; the repository ignores them. On Linux, set their permissions to `600`.

Treat both OAuth files as sensitive: `credentials.json` identifies the OAuth client, while `token.json` contains user authorization tokens and can be used to obtain Gmail access. Keep them out of Git, restrict access to your account, and do not send them in chat or email. If either file is exposed, revoke the app's Google Account access; if the client file was exposed, also rotate or replace that OAuth client in Google Cloud. See Google's [OAuth security best practices](https://developers.google.com/identity/protocols/oauth2/resources/best-practices).

## Weekly run

The importer sends the report each time it runs. Schedule it weekly with cron on the Pi. With the Pi timezone set to `America/Denver`, this runs every Saturday at 5:00 PM Mountain Time:

```cron
0 17 * * 6 cd /home/pi/Budget-App/Budget-pipeline && /home/pi/Budget-App/Budget-pipeline/.venv/bin/python job.py run >> /home/pi/Budget-App/Budget-pipeline/import.log 2>&1
```

Replace `/home/pi/Budget-App` with the checkout path on your Pi. Set its timezone with `sudo timedatectl set-timezone America/Denver`. The report covers the last seven calendar dates in that timezone, including today. The importer scans the full label each time and does not mark messages read or change their labels. Since email IDs are not saved, it skips a row when the same transaction date, normalized name, amount, type, and category already exist. Two genuinely separate purchases with identical values on the same day may therefore be treated as one.

## Parsing and storage

`patterns.amount_pattern` and `patterns.name_pattern` are required and must capture the amount and transaction name from the email body. They can use named `amount` and `name` groups (or a `value` group / first capture group). Amounts are parsed as decimal currency and stored as integer cents. The transaction date comes from Gmail's received timestamp, converted to the configured top-level `timezone` (default `America/Denver`). The report sums only `expense` rows in `amount_cents`. The transaction type defaults to `expense`; the optional type pattern may capture only `expense`, `income`, or `transfer`. A category is assigned only when the optional category pattern matches an existing row in `categories`; otherwise `category_id` remains null.

`budget_tables.sql` creates only the budget tables:

- `transactions`, which stores the email's received date and the transaction name, amount, and other transaction fields parsed in memory.
- `categories`, which supplies optional category IDs.

The database defaults to `../Scheduler/data/scheduler.sqlite3`, so the worker and scheduler use the same SQLite file. Change `database` in `config.json` if needed. On initialization, legacy transaction tables gain any missing date, name, amount-cents, transaction-type, and category columns. Existing `date`, `transaction_name`, `amount`, or `trans_amount` values are copied into the corresponding current columns where possible.

The console prints counts for messages scanned, transactions inserted, matching transaction rows skipped, and unparsed messages. Since unmatched emails are not stored, update the parsing patterns and rerun the importer to try them again. OAuth credentials and the SQLite database contain private account and transaction data; keep them on a trusted device and out of source control.
