# Project overview

**Status:** Working snapshot, 15 December 2026. The repository contains a Django retail-banking application plus the original design artifacts. Implemented financial use cases include simulated ATM and office cash withdrawals, same-bank account transfers, and stock BUY/SELL operations. Standing-order creation is implemented; execution, interbank transfers, deposits and a full custody statement/report are not implemented.

This overview summarizes the code and the agreed decisions. It does not replace the assignment, the team report, [PROJECT_DECISIONS.md](PROJECT_DECISIONS.md) or [AGENTS.md](AGENTS.md). Evidence labels follow the project guide: **assignment requirement**, **team report**, **user-reported instructor clarification**, **diagram/design proposal**, and **recommendation/assumption**.

## What the application does

The system simulates a private-customer bank. Customers sign in with their customer number, view their own accounts, manage a simulated card PIN, make cash withdrawals, transfer money within the same bank, buy and sell whole shares, view holdings, and create standing-order instructions. Staff use Django Admin to maintain customers, accounts, cards, statements and stock inventory.

| Area | Current state |
|---|---|
| Customer session login, profile, account overview | Implemented |
| Staff customer/account/card/statement administration | Implemented via Django Admin |
| Simulated bank card and four-digit PIN with lockout | Implemented |
| Simulated ATM cash withdrawal | Implemented end-to-end |
| Same-bank transfer from customer's checking/savings to eligible checking/savings (including another customer) | Implemented end-to-end |
| Stock master data and market-data adapter | Implemented (DB-backed temporary adapter) |
| Stock purchase (BUY) with custody lot and settlement | Implemented end-to-end |
| Stock sale (SELL) | Implemented end-to-end |
| Holdings confirmation / holdings page (read-only) | Implemented |
| Standing-order creation (instruction only) | Implemented; does not execute or reserve funds |
| Interbank transfers, deposits, standing-order execution, custody statements/reports | Not implemented |
| Real market-data provider / real ATM hardware | Not implemented; both are replaceable boundaries |

## Architecture

The accepted architecture is **Transactionmanagement-centred**. Customer-facing views stay thin and delegate financial work to services.

| Component | Service | App | Responsibility |
|---|---|---|---|
| Customers | `CustomerService` (partial) | `businessPartner` | Bank, branch, person, employee, customer, cards and identity records. |
| Account | `AccountService` (partial) | `account` | Checking, savings and custody accounts; purchased-stock lots; balances and account invariants. |
| Transactionmanagement | `TransactionManagementService` | `transactionmanagement` | Orchestrates same-bank transfers, cash operations and stock trades atomically; owns payment operations, stock trades and audit events. |
| Statements & Transaction History | `StatementService` (partial) | `statementsTransactionHistory` | Per-account postings and statements. |
| Stock Market | `StockMarketService` | `stockMarket` | Stock master data, quotes through `MarketDataGateway`, and the daily-purchase calendar rule. |
| Standing Orders / Scheduler | `StandingOrderService` (creation only) | `standingOrder` | Persists validated instructions; no due-order scheduler/execution exists. |

`AuditEvent` is shared support grouped under Transactionmanagement. The Django ORM/database are persistence infrastructure, not business owners. There is no Repository layer.

### Stock-market port and adapter

`stockMarket/market_data.py` defines the `MarketDataGateway` port, a `MarketQuote` value object and a `MarketDataError`. The default `DatabaseMarketDataAdapter` reads the `Stock` rows that staff maintain in Django Admin. `MARKET_DATA_ADAPTER` (environment variable or Django setting) selects another adapter by dotted path, so a real provider adapter can be added later without changing the purchase service:

```text
settings.MARKET_DATA_ADAPTER = "stockMarket.market_data.DatabaseMarketDataAdapter"
```

This is the adapter pattern: the domain depends on the abstract gateway, and provider-specific payload parsing belongs inside a future adapter.

## Domain model in use

- `Customer` is linked one-to-one to Django's user; the customer number is the username. Customers are soft-deleted.
- `CheckingAccount` holds cash with an overdraft limit. `SavingsAccount` references a checking account. `CustodyAccount` has no cash balance; it references a checking account for settlement and owns `PurchasedStock` lots.
- `PaymentOperation` is the immutable record of a completed financial operation. `Transaction` is a positive-amount posting on exactly one local account statement.
- `Stock` stores the tradable name, ISIN, price, inventory quantity and quote timestamp.
- `PurchasedStock` records a purchase lot (`purchase_quantity`) and the still-held amount (`remaining_quantity`).
- `StockTrade` is immutable completed trade history. For BUY trades it also stores `customerNumber`, `isin` and `tradeDate` snapshots so the daily rule can be enforced by a database constraint.
- `Statement` covers a date period. Its opening/closing balances, debit/credit counts and totals are updated with each posting.

## Implemented flow: stock purchase (BUY)

1. The signed-in customer opens **Buy stocks**. The page lists the customer's non-deleted custody accounts, the tradable stocks with inventory, and any ISIN already bought today.
2. The customer chooses a custody account, stock and whole-share quantity, then selects **Review purchase**.
3. The view asks `StockMarketService` for the current quote and shows the execution price, total and the linked checking account. No money moves at this stage.
4. On **Confirm purchase**, `TransactionManagementService.purchase_stock` re-validates everything inside one database transaction with row locks:
   - the custody account belongs to the customer and is not deleted;
   - the linked checking account belongs to the customer and is not deleted;
   - the request ID has not already produced a completed purchase;
   - the customer has not already bought this ISIN today (Europe/Vienna calendar day);
   - the bank holds enough stock inventory;
   - the quote still matches the price shown to the customer;
   - the checking account can cover the settlement total, including its overdraft policy.
5. The service atomically debits the linked checking account, decreases stock inventory, creates the `PaymentOperation` (`TRADE_SETTLEMENT`), the immutable BUY `StockTrade`, the `PurchasedStock` lot, one debit `Transaction` posting and the statement totals through `StatementService`. It then writes a success audit event through `AuditService`.
6. After success the customer is redirected to a purchase-confirmation page showing the executed trade and the updated holdings for that custody account. The **Holdings** page shows all remaining purchased lots across the customer's custody accounts.
7. On any failure the financial changes roll back and a failure audit event is written outside the rolled-back transaction. A repeated confirmation with the same server-generated request ID is idempotent.

The checking account is the only settlement account. Custody accounts never hold cash. Fees, taxes and fractional shares are not part of this slice.

### Statement handling

If the linked checking account has no open statement covering the purchase time, the service creates one starting at the purchase time and ending one calendar month later. Its opening and closing balances start at the current checking balance and the debit is then applied. If an open statement exists but its period does not include the purchase time, the purchase is rejected and staff must correct the period rather than create overlapping statements.

### Daily BUY limit

A customer may complete at most one successful BUY per ISIN per Europe/Vienna calendar day. The service checks this while locks are held, and the database enforces it with the partial unique constraint `unique_daily_stock_buy_per_customer_isin` on `(customerNumber, isin, tradeDate)` for BUY trades. The rule is per customer, not per custody account or bank-wide.

## Data integrity and security

- Monetary values and prices use `Decimal`/`DecimalField`; floating point is never used for money.
- Financial operations run in `transaction.atomic()` with `select_for_update()` on the custody account, checking account, stock and statement.
- Retries are safe through the server-generated request ID stored on `PaymentOperation` (unique constraint).
- Audit events survive failed financial rollbacks. PINs, passwords and tokens are never logged.
- Customer access is resolved from the authenticated user; callers cannot choose another customer's identity. Staff actions remain behind Django Admin permissions.
- Customer and account deletion are soft deletes. Financial and audit history is immutable in Admin.

## Running and testing

Setup, Docker/PostgreSQL instructions and staff demonstration steps are in [README.md](README.md). In short:

```powershell
docker compose up -d db
Set-Location banking
python manage.py migrate
python manage.py runserver
```

For a stock demonstration, staff create a `Stock` row in Admin with an ISIN, positive price and inventory quantity, then open a custody account for the customer with a linked checking account. The customer signs in and uses **Buy stocks**.

The test suite covers the adapter, stock inventory rules, successful purchases, automatic statement creation, insufficient funds/inventory rollback, the per-customer daily limit, price-change confirmation, market-data failure, idempotency, customer isolation and the HTTP preview/confirm flow:

```powershell
cd banking
python manage.py test
python manage.py makemigrations --check
```

SQLite is convenient for quick checks. PostgreSQL is the intended database for the locking/concurrency behaviour.

## Decisions and open points

Agreed decisions are recorded in [PROJECT_DECISIONS.md](PROJECT_DECISIONS.md), and model changes are recorded in [PROPOSED_MODEL_CHANGES.md](PROPOSED_MODEL_CHANGES.md). Still open:

- the real market-data provider, credentials, quote freshness and failure policy;
- the exact interbank ledger/settlement boundary for transfers;
- stock inventory replenishment, fees/taxes and fractional shares;
- custody statement/report format;
- standing-order month-end, missed-run and retry rules;
- overdraft policy beyond the current per-account `overdraftLimit`.
