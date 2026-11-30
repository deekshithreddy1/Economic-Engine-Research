# Launch acceptance record

Status: **not approved for paid launch**. Code and fixture tests cannot prove source accuracy, commercial value, deliverability, or payment settlement. No merchant account was connected and no charge was made.

## Implemented

- Owner (one saved business) and Operator (ten saved businesses); server-side ownership and quotas, no claimed team features.
- Email/password accounts, hashed session tokens, secure HttpOnly SameSite cookies, same-origin mutation checks, host checks, bounded bodies, rate limits and security headers.
- Email verification before checkout, expiring one-use recovery links and session revocation after password reset. SMTP uses STARTTLS. Email delivery is mocked in tests.
- Stripe-hosted checkout and billing portal. Prices are server-selected and checked for active, licensed recurring USD configuration. The merchant chooses amounts and cadence in Stripe; no invented public prices.
- Signed, age-checked, deduplicated snapshot webhooks. Entitlements come from retrieved current subscriptions, not the browser success redirect. Pending checkout reuse prevents repeated or competing tier purchases. Current subscription state is reconciled periodically; unrefreshed status expires after 24 hours.
- Canceled/expired subscribers retain read/export/delete access. Editing and monitoring require active entitlement; excess saved plans after a downgrade must be reduced before editing/monitoring.
- Private plans, draft staffing, monthly actual results with the original budget snapshot, variance explanations, exports, deletion and scheduled evidence checks.
- Data audit and SQLite backup/restore verification commands.

## Required before launch

1. Supply the merchant business identity, support contact, production domain, intended pricing and actual customer terms/privacy/refund policies. Confirm the product's narrow promise: business operating plans and monthly reviews, not automated profit predictions or nationwide compliance.
2. Choose a persistent Python host with HTTPS termination, protected disk, process supervision, monitoring and outbound provider/email access. This FastAPI application cannot be deployed as a static website. Start with one application worker and a persistent SQLite volume; do not use ephemeral disk or share the SQLite file between hosts. Review capacity under intended load before adding subscribers.
3. Set `EIE_MODE=production`, HTTPS `EIE_PUBLIC_URL`, an absolute `EIE_DB_PATH`, Stripe test credentials and distinct recurring Owner/Operator price IDs, plus SMTP host/user/password/from. Optional SMTP port defaults to 587 with STARTTLS. `.env.example` is reference only; use environment configuration, not committed credentials. Production refuses to start with missing required settings. Local mode does not enforce accounts and must remain loopback-only.
4. Configure Stripe's portal for cancellation, invoices, payment-method changes and only the supported price transitions. Configure public business/support details, policies and applicable subscription taxes in the merchant account. Complete any merchant verification. Set the webhook URL to `/api/billing/webhook`, snapshot payload format, API version `2026-11-18.endive`, and events: `checkout.session.completed`, `customer.subscription.created`, `customer.subscription.updated`, `customer.subscription.deleted`, `invoice.paid`, `invoice.payment_failed`.
5. Test actual Stripe sandbox checkout, renewal, failure, cancellation, downgrade, portal return, duplicate submission and delayed/replayed webhooks through the deployed HTTPS URL. Confirm exactly one subscription/invoice and correct tenant access. No live charging until these pass. `EIE_ALLOW_LIVE_BILLING=yes` is additionally required with a live secret key; it does not itself prove readiness.
6. Test verification/reset email delivery, expiry, replay rejection and support recovery on real inboxes. Exercise account access, billing and business workflows in desktop/mobile browsers. Browser automation was unavailable in this development session; DOM-stub tests are not visual sign-off.
7. Run the data audit with live access. Reconcile representative NYC/NJ records against the source pages and ground truth, including closed/missing businesses and geographic boundaries. Review redistribution/attribution/provider usage terms and operational limits. The current free-data coverage is not sufficient to claim nationwide rent, spending or demand intelligence. Do not sell missing datasets as connected features.
8. Schedule encrypted off-host backups, enforce retention/access policy and perform a real recovery drill. The bundled backup is unencrypted and only verifies SQLite integrity and restored table counts. Set up alerts for availability, failed provider jobs, email delivery and webhook failures. Document support and account-deletion handling.
9. Obtain an independent final security/product review. Final independent sign-off is still outstanding. Automated checks are not a penetration test. Validate dependencies and hosted configuration before public access.

## Commands

```powershell
.\.venv\Scripts\python -m unittest discover -s tests -v
node tests/planner.test.cjs
node tests/workspace.test.cjs
.\.venv\Scripts\python scripts/audit_data.py --live
.\.venv\Scripts\python scripts/backup_db.py --output data/backups/prelaunch.sqlite3
```

Back up before migration. Existing plans retain owner `local`; production users cannot access them. No automatic ownership transfer is performed. Keep the original backup for rollback; do not drop new tables to roll back a populated customer database.

## Source references used for billing implementation

- [Stripe API versioning](https://docs.stripe.com/api/versioning)
- [Stripe hosted subscriptions](https://docs.stripe.com/payments/checkout/build-subscriptions)
- [Stripe webhook signature and delivery guidance](https://docs.stripe.com/webhooks)

The application does not collect card numbers. Payment configuration, consumer terms, tax treatment and real settlement remain merchant responsibilities and have not been verified here.
