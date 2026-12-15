# Project decisions

**Status:** Agreed decisions recorded from 1–8 December 2026. This file records scope and policy; current implementation status is summarized in [README.md](README.md) and [PROJECT_OVERVIEW.md](PROJECT_OVERVIEW.md).

## Scope and user interface

- The initial implementation sequence was simulated ATM cash withdrawal followed by stock purchase (BUY); same-bank transfers, SELL and standing-order instruction creation were added later.
- Use server-rendered Django templates for customer-facing workflows. Use Django Admin for staff customer and account management.
- Do not model real ATM hardware. Same-bank transfers between eligible checking and savings accounts and stock BUY/SELL are implemented. Standing-order creation stores an instruction only. Interbank transfers, deposits and standing-order execution are not implemented.
- Customers may view their own accounts and update their own permitted profile fields. Staff manage customer and account records. Balances change only through financial services; transaction, payment-operation and statement history is immutable.

## Authentication and access

- Use Django's existing authentication system and session login. Do not replace the already-migrated default user model.
- Use the customer's customer number, represented as a string, as the customer's Django username. Staff provision customer and employee users; there is no public signup flow in this scope.
- Link Django users one-to-one with `Customer` and `Employee` records. Staff management requires Django staff/group permissions.
- Add a separate simulated bank card and ATM PIN step. The customer sets or changes a four-digit numeric PIN after web login. Store only a password hash, never the PIN itself.
- Lock a card after three incorrect PIN attempts. A staff member must reset the lock. Separately, throttle website password login to five failures per username/IP pair in a rolling 15-minute window, followed by a 15-minute lockout using Django Axes.

## ATM withdrawal behavior

- The authenticated customer selects an active card, enters its PIN, selects an institution by BIC, chooses an eligible checking account, enters an amount, and confirms or cancels.
- Accept any positive amount to two decimal places. Do not add cash-note denomination rules.
- List only the customer's non-deleted checking accounts for the selected institution. The current account model stores `customerNumber`, while `Customer` stores the bank relationship; use those existing relationships for ownership and BIC checks in this slice.
- Record the simulated dispenser's own terminal identifier separately on the transaction. Do not fabricate an ATM IBAN or BIC.
- Keep transaction amounts positive. Determine debit/credit direction by matching the statement's account with the transaction's `sourceAcc` or `targetAcc`; reject a posting if the relationship is missing or ambiguous.
- Use a server-generated idempotency key so repeated withdrawal submissions cannot debit the account twice.

## Stock purchase behavior

- The original stock-purchase slice implemented **BUY** only. The later SELL and holdings behavior is recorded in the Stock sale behavior section below.
- Use the same server-rendered customer UI pattern as the ATM flow: choose a custody account, stock and whole-share quantity, review the current quote and total, then confirm or cancel.
- A purchase settles from the custody account's linked checking account. Custody accounts never hold cash. The customer must own both the custody account and the linked checking account.
- Use the adapter pattern for market data: a `MarketDataGateway` port with a default `DatabaseMarketDataAdapter` reading `Stock` rows maintained in Django Admin. A real provider adapter will replace it later by changing `MARKET_DATA_ADAPTER`; provider-specific parsing stays inside the adapter.
- Accept whole shares only. Do not add fees, taxes or fractional shares in this slice.
- Enforce at most one successful BUY per customer per ISIN per Europe/Vienna calendar day. The service checks the rule under locks and the database enforces it with a partial unique constraint on the BUY trade snapshots.
- Treat `Stock.quantity` as bank inventory. Reject a purchase when inventory is insufficient. Do not replenish inventory automatically; staff maintain it.
- Require a positive, finite execution price from the gateway and confirm that it still matches the price shown to the customer. Record the execution price on the immutable `StockTrade` and the purchase lot.
- If the linked checking account has no open statement covering the purchase time, create one starting at the purchase time and ending one calendar month later, with opening and closing balances equal to the current balance before the debit. Do not create an overlapping statement when an open statement exists but its period does not cover the purchase time.
- Perform the checking debit, inventory decrease, payment operation, BUY trade, purchased-stock lot, local posting, statement update and success audit inside one database transaction with row locks. A failure must roll back all financial changes and write a failure audit event outside that transaction.
- Keep purchase retries idempotent through a server-generated request ID stored on `PaymentOperation`.

## Stock sale behavior

The following implementation choices were confirmed for the SELL use case on 8 December 2026 and implemented in the application:

- Sell whole shares only, using the same quote review and price confirmation pattern as BUY. A changed quote requires a new review.
- Allocate sold shares FIFO by purchase date, with lot ID as the stable tie-breaker. One sale spanning multiple lots creates one SELL `StockTrade`, one `PaymentOperation`, and one credit posting; it reduces each affected lot's remaining quantity without changing its original purchase quantity.
- Credit the custody account's linked checking account and increase the bank-held `Stock.quantity` by the amount sold. Custody accounts do not hold cash.
- The per-customer, per-ISIN, Europe/Vienna daily restriction applies to successful BUYs only; SELLs do not count against it.
- As with BUY, a missing open statement is created for the checking-account settlement. Fees, taxes and fractional shares are excluded.

## Data integrity and audit

- Use PostgreSQL through Docker Compose for the financial workflow because it needs row-level locking. Keep Django running in the local Python environment.
- Soft-delete customers and accounts. Customer deletion disables the customer's web login and cards. Account deletion flags remain independent; do not physically remove accounts or financial history.
- Persist audit events. A rejected or failed financial operation must leave no financial changes, while its audit event must survive the financial rollback. Never log passwords, PINs, tokens, or other credentials.
- Use a simulated cash dispenser boundary. A payout failure must roll back the debit, posting, payment operation, and statement update.

## Evidence and limits

- User-confirmed decisions are recorded above. The ATM channel, checking-account restriction, simulated hardware boundary, atomic rollback, and audit requirements are also consistent with the project guide and activity diagrams.
- The stock-purchase scope, DB-backed temporary market-data adapter, per-customer per-ISIN Europe/Vienna daily limit, inventory behaviour and automatic statement creation were confirmed by the user on 3 December 2026. A real market-data provider has not been selected.
- On 8 December 2026 the implementation plan in `STOCK_PURCHASE_IMPLEMENTATION_PLAN.md` was applied in this repo: after a successful BUY the customer sees a confirmation page and a read-only holdings page; `StatementService` and `AuditService` were extracted without changing the existing ATM/BUY statement behavior (ATM still requires an existing open statement; BUY auto-creates one when missing); additive diagram-name wrappers were added (`buyStock`, `getQuote`, `findStock`, `refreshPrice`, `calculatePurchaseValue`, `CustodyAccount.addPurchase`, statement domain methods). External draw.io diagrams in `its-banking-doku` were not edited from this repository.
- Standing-order creation was subsequently implemented. It validates same-bank eligible accounts and month-interval data, then persists and audits the instruction without moving or reserving funds. No scheduler or execution policy is implemented.
- Same-bank transfers support a customer's checking/savings source and eligible same-bank checking/savings destination, including another customer. Savings accounts can transact only with their linked checking account. Custody and interbank transfers remain excluded.
- The SELL decisions above are recorded from the user-confirmed implementation plan dated 8 December 2026; see `STOCK_SALE_IMPLEMENTATION_PLAN.md` for the detailed implementation record. The plan's external diagram paths are historical references and may not exist on other machines.
- The BIC lookup through `Customer.bank` is an implementation inference from the current models: accounts have `customerNumber`, and customers have a bank relation. Revisit it if the account-to-bank design changes.
- The v2.0 assignment PDF is present in `Project_Documents`, but its text could not be extracted in this environment. No claim here labels an unverified PDF statement as an assignment requirement.
- Field names, database constraints, Axes package version, and detailed service signatures are implementation choices to be checked against the current code when those features are built.
