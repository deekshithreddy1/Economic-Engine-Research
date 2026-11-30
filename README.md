# Economic Intelligence Engine

Local business operating workspace for restaurants, retail and service businesses in the US. Python 3.12 and SQLite; no Docker required. Local evaluation is available now. Hosted subscription code is implemented but paid launch has not been approved; see [launch acceptance](docs/LAUNCH.md).

## Run

From PowerShell in this directory, run `./start.ps1`, then open http://localhost:8000. Use `-Port 8001` if occupied. The script installs missing dependencies; existing installations are checked locally. Startup does not depend on public data providers. `-RefreshData` optionally ingests the earlier NY/NJ macro datasets. `-Reload` is optional and can fail if Windows blocks multiprocessing pipes. Backend changes require a restart without reload; frontend files are read from disk.

## Operating workspace

The homepage now contains business profiles, dated evidence inputs, staffing by role, launch/operating tasks, saved plans, cash-flow scenarios and source monitoring. There are no fabricated financial defaults. Required missing inputs withhold a complete budget. Enter zero only when a cost does not apply. Evidence classified as an assumption, without a date/reference, or older than 90 days is flagged for review. User-supplied references are not independently verified.

Budget calculations separate sales tax from revenue, regular/overtime wages, employer burden, benefits, rent/lease extras, fixed overhead, startup spending, refundable deposits, debt service and capital reserve. Break-even transactions, demand sensitivity and twelve-month cash paths are deterministic scenarios, not forecasts. Income tax, depreciation, inventory timing and seasonal working capital are not modeled. The payroll and sales-tax rates are reviewed user inputs, not statutory tax calculations. Business type identifies the plan; this is not a complete industry-specific compliance engine.

Plans and task notes are saved in SQLite with revision conflicts detected. Export downloads the current inputs, evaluation and matching public snapshot. Production mode adds account ownership, secure sessions, verification/recovery email and subscription enforcement. Local mode remains unauthenticated and loopback-only. Do not store customer or employee personal records in plan notes.

Monthly actual-versus-budget reviews retain the budget version from the first entry for that month. Corrections update actuals without rewriting that baseline. Exports include monthly results; deleting a plan also deletes its monthly records.

## Sources and updating

- Census address geocoder resolves business addresses. ACS release discovery checks supported geography vintages and uses the latest accessible five-year release. The actual release period is shown. Tract population, household income and residential rent are not radius totals, current buying power or commercial rents. Suppressed estimates stay unavailable; margins of error are retained.
- OpenStreetMap/Overpass provides incomplete mapped businesses within a straight-line radius, not a verified operating-business census. Missing categories do not prove underserved demand.
- Watched saved locations are checked daily while the local server runs. Failed refreshes retry hourly. A previous successful snapshot is retained as explicitly stale. Refresh attempts and publication periods are separate. The open workspace checks saved results every 30 seconds without overwriting edits.
- Commercial rents, hiring wages, prices, payroll burden and tax rates require dated quotes/records or official research. No automated nationwide commercial-rent, payroll-tax, POS, transaction, foot-traffic or festival feed is connected.
- Provider requests can fail in restricted environments. This development session's proxy blocked public lookups; live source accuracy has not been verified here. Set `CENSUS_API_KEY` in the launching terminal if required. `.env` is not loaded automatically. Do not substitute fabricated data for a failed provider.

The previous radius explorer remains at `/area-explorer`, and earlier childcare research/macroeconomics at `/research`. Historical ingestion still uses fixed ACS 2024 NYC/NJ data and FRED NY/NJ employment series; this is separate from the new location release discovery. Explorer notes are browser-local; operating plans use SQLite.

## Subscription status

Owner supports one saved business; Operator supports ten. Account, hosted Stripe checkout/portal, signed webhook processing, email verification/recovery and server-side entitlements are implemented and fixture-tested. Billing is disabled locally. Configure a persistent HTTPS deployment, real test-mode merchant/email services and pass the checks in [docs/LAUNCH.md](docs/LAUNCH.md) before enabling live charges. No team/Advisor offering is implemented. Never treat the browser checkout return as proof of payment.

## Storage and checks

`data/eie.sqlite3` is created automatically. Main database limit: 3,000,000,000 bytes; this is a ceiling, not reserved space. Journals, logs and the environment use additional space, so no total 3?4 GB quota is enforced. Optional `EIE_DB_PATH` selects another file. Public downloads are bounded; area cache retention is limited to 100 areas/seven days. Maximum 100 saved local plans.

```powershell
.\.venv\Scripts\python -m unittest discover -s tests -v
node tests/planner.test.cjs
node tests/workspace.test.cjs
node --check app/assets/workspace.js
.\.venv\Scripts\python scripts/audit_data.py --live
.\.venv\Scripts\python scripts/backup_db.py --output data/backups/prelaunch.sqlite3
```

API documentation: http://localhost:8000/docs (disabled in production). Financial correctness and persistence tests use temporary data; frontend tests use a lightweight DOM stub, not visual browser verification.
