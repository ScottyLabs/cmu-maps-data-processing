# Application import test

Loads `datasets/new` into a throwaway copy of the CMU Maps application and checks it.

1. Start PostgreSQL and create an empty database, then from the maps repository's
   `apps/server`: `bunx prisma migrate deploy` and `bun run tsoa`.
2. Start the server in no-login mode (`IGNORE_LOGIN=true`; the other auth variables
   can be placeholders).
3. From `apps/dataflow`, run the application's own importer against local files:
   `PYTHONPATH=src uv run python <this dir>/run_import.py <dataset dir>`. Only the S3
   download and the token fetch are replaced; it drops and refills every table.
4. Restart the server so it rebuilds its search index and route graph, then run
   `python3 api_check.py <dataset dir>` and, from `apps/server`, run `coordcheck.ts`.
   It imports the app's `@cmumaps/common`, which resolves only inside the app's
   workspace, so copy it there first, run it, and delete the copy:
   `cp <this dir>/coordcheck.ts ./coordcheck.tmp.ts && bun run ./coordcheck.tmp.ts <dataset dir>; rm ./coordcheck.tmp.ts`.

PostgreSQL's own user cannot reach a session scratch directory; put the throwaway
cluster under `/var/lib/postgresql/` (`initdb -A trust`, `pg_ctl ... start`).

Never point step 3 at a real database: the importer drops tables first.
