# Project decisions

**Status:** Agreed decisions recorded on 1 December 2026. Implementation progress is summarized in the README and tracked in the commits on `atmWithdrawalUC`.

## Scope and user interface

- Implement simulated ATM and Office cash withdrawals as financial use cases.
- Use server-rendered Django templates for customer login, profile, withdrawal choice, ATM and Office screens. Use Django Admin for staff customer and account management.
- Do not model real ATM hardware or physical cash handling. Office withdrawals use a staff-facing page and confirm simulated cash handover; other financial use cases remain outside this implementation slice.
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

## Office withdrawal behavior

- Require a signed-in Django staff user with a linked `Employee` profile. The employee's bank is the office context; no additional Django permission is required.
- Staff look up an active customer at that bank and attest to checking the customer's ID in person. Record only the attestation, never document details.
- Limit account selection to that customer's active checking accounts. Require confirmation that the simulated cash handover succeeded before booking; cancellation or failed handover leaves financial records unchanged and creates an audit outcome.
- ATM PIN validation and Office ID attestation are entry-path checks. Both paths use the shared withdrawal booking service. Store `ATM` or `OFFICE` on the `PaymentOperation`, and leave `terminalId` empty for Office postings.

## Statements

- Create statements automatically on a calendar-month basis in Django's configured timezone (currently UTC). Create the current month's statement when a cash account opens; create it lazily on the first cash transaction for older accounts. At the first transaction in a new month, close the previous statement and link the new statement to it. Do not require staff to create statements manually.

## Data integrity and audit

- Use PostgreSQL through Docker Compose for the financial workflow because it needs row-level locking. Keep Django running in the local Python environment.
- Soft-delete customers and accounts. Customer deletion disables the customer's web login and cards. Account deletion flags remain independent; do not physically remove accounts or financial history.
- Persist audit events. A rejected or failed financial operation must leave no financial changes, while its audit event must survive the financial rollback. Never log passwords, PINs, tokens, or other credentials.
- Use a simulated cash dispenser boundary. A payout failure must roll back the debit, posting, payment operation, and statement update.

## Evidence and limits

- User-confirmed decisions are recorded above. The ATM channel, checking-account restriction, simulated hardware boundary, atomic rollback, and audit requirements are also consistent with the project guide and activity diagrams.
- The BIC lookup through `Customer.bank` is an implementation inference from the current models: accounts have `customerNumber`, and customers have a bank relation. Revisit it if the account-to-bank design changes.
- The v2.0 assignment PDF is present in `Project_Documents`, but its text could not be extracted in this environment. No claim here labels an unverified PDF statement as an assignment requirement.
- Field names, database constraints, Axes package version, and detailed service signatures are implementation choices to be checked against the current code when those features are built.
