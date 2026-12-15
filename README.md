# bookorbit-hardcover-list-sync

This service copies your Hardcover lists and Want to Read shelf into BookOrbit. Hardcover stays the source of truth. BookOrbit gets the copy.

The sync runs one way. It reads from Hardcover. It writes to BookOrbit. It never touches your Hardcover data.

## What it does

The service reads each Hardcover list you configure. It finds the matching BookOrbit collection. Then it mirrors the membership. It adds books that are on the Hardcover list. It removes books that are not. It keeps the Hardcover order.

It also syncs your Want to Read shelf. When a book is on your Hardcover Want to Read shelf, the service marks it `want_to_read` in BookOrbit. When a book leaves that shelf, the service clears the status it applied. It never demotes a book you are actively reading or have finished.

## How matching works

The service matches each Hardcover book to one BookOrbit book. It uses the most reliable identifier first.

1. An explicit override you provide.
2. The Hardcover book slug or id, when BookOrbit has it.
3. The ISBN or ASIN of the edition.
4. The normalized title and author.

When a match is ambiguous, the service skips the book and reports it. It never guesses. A missed match is better than a wrong match.

## Setup

1. Create a BookOrbit API key. In BookOrbit, open Settings, then API Keys, and create a new key. Copy it.

2. Get a Hardcover API token from your Hardcover account settings.

3. Copy `.env.example` to `.env` and fill in your values.

4. Start the service with Docker Compose:

```bash
docker compose up -d --build
```

The service reads `.env` automatically. It writes its state to a Docker volume named `sync-state`. To use a prebuilt image instead, set `IMAGE` in `.env` and run `docker compose up -d`.

## Configuration

All settings live in environment variables. The `.env` file is the easiest way to set them.

Required:

- `HARDCOVER_TOKEN`: your Hardcover API token.
- `BOOKORBIT_BASE_URL`: the URL of your BookOrbit instance, for example `http://bookorbit-app:3000`.
- `BOOKORBIT_API_KEY`: your BookOrbit API key.
- `HARDCOVER_LISTS`: a comma-separated list of Hardcover list names to sync.
- `STATE_DB`: the path to the SQLite state file. Default `/data/state.sqlite3`.

Optional:

- `BOOKORBIT_COLLECTIONS`: the BookOrbit collection names to match, in the same order as `HARDCOVER_LISTS`. Default: same as `HARDCOVER_LISTS`.
- `SYNC_WANT_TO_READ`: set to `true` to sync Want to Read. Default `true`.
- `DRY_RUN`: set to `true` to plan changes without writing. Default `false`.
- `INTERVAL_MINUTES`: how often the loop runs. Default `30`.
- `REQUEST_DELAY_MS`: delay between requests. Default `150`.
- `HTTP_TIMEOUT_SECONDS`: request timeout. Default `30`.
- `CREATE_MISSING_COLLECTIONS`: set to `true` to create missing BookOrbit collections. Default `false`.
- `LOG_LEVEL`: `DEBUG`, `INFO`, `WARNING`, `ERROR`. Default `INFO`.
- `OVERRIDES_FILE`: a JSON file mapping Hardcover book ids to BookOrbit book ids.
- `MAX_RETRIES`: retry limit for transient failures. Default `4`.

## Running once

To run a single reconciliation:

```bash
docker compose run --rm bookorbit-hardcover-list-sync python -m app --once
```

To see what it would change without writing anything:

```bash
docker compose run --rm bookorbit-hardcover-list-sync python -m app --once --dry-run
```

The dry run prints the plan: additions, removals, order rebuilds, and unmatched items. It makes no mutation requests.

## Collection ordering

BookOrbit has no endpoint to reorder books inside a collection. The service works around this.

When the membership or order differs, the service removes all current members. Then it adds the desired books in Hardcover order. It only does this when a diff exists. This is a rebuild. It is the only way to fix the order.

After writing, the service re-reads the collection and verifies the order. If verification fails, it reports the failure instead of claiming success.

## Want to Read safety

The service only adds `want_to_read` when the local status is `unread` or already `want_to_read`.

It never demotes these statuses: `reading`, `rereading`, `read`, `skimmed`, `on_hold`, and `abandoned`. When a book has one of these, the service reports a conflict and leaves the status alone.

When a book leaves Hardcover Want to Read, the service clears only the status it applied. If you changed the status manually, the service removes its stale record. It does not overwrite your change.

The service tracks every status change it makes in SQLite. It never touches reading progress, sessions, ratings, notes, or dates.

## Unmatched reports

When a Hardcover book has no match in BookOrbit, the service reports it. It does not create a placeholder book.

The report lists the Hardcover book id, the title, and the reason the match failed. You can fix the match by adding the book to BookOrbit. Or you can provide an override.

## Overrides

For books that do not match automatically, provide a JSON file:

```json
{
  "12345": 678,
  "23456": 679
}
```

The keys are Hardcover book ids. The values are BookOrbit book ids. Set `OVERRIDES_FILE` to the path of this file.

Overrides take precedence over every other match rule.

## Troubleshooting

**The service cannot connect to BookOrbit.**
Check `BOOKORBIT_BASE_URL`. It must be reachable from the container. If BookOrbit runs in Docker, use the service name, for example `http://bookorbit-app:3000`.

**Authentication failed.**
Check `HARDCOVER_TOKEN` and `BOOKORBIT_API_KEY`. A revoked or wrong key causes a 401 or 403.

**A collection is missing.**
The service fails clearly before writing anything. Set `CREATE_MISSING_COLLECTIONS=true` to create it. Or create it manually in BookOrbit first.

**Books are unmatched.**
Check the report. The reason tells you why. Add the book to BookOrbit or provide an override.

**The lock file error appears.**
Another run is in progress. Wait for it to finish. Or check for a stale lock file.

## Security

The service keeps your tokens out of logs. It redacts `Authorization` headers, tokens, and API keys from every message.

It never writes to your source media or to BookOrbit's database. It only uses the BookOrbit API.

The Docker image runs as a non-root user. The root filesystem is read-only. The state volume is the only writable path.

## License

MIT
