# its-banking

A simulated Django retail banking project. The current implementation includes customer session authentication, customer account/profile pages, staff administration, simulated bank cards and PINs, audited ATM and Office cash withdrawals, same-bank account transfers, stock purchases and sales (BUY/SELL), read-only holdings, and standing-order creation. Django runs in the local Python environment; PostgreSQL runs in Docker Compose.

## Project documentation

- [Project overview](PROJECT_OVERVIEW.md) summarizes the architecture, implemented flows and current limitations.
- [Project decisions](PROJECT_DECISIONS.md) records the agreed scope and security choices.
- [Proposed model changes](PROPOSED_MODEL_CHANGES.md) explains the model changes implemented so far.
- [AGENTS.md](AGENTS.md) contains the project design guide, component ownership, and domain rules.

## How the implemented slice works

### Authentication and customer access

- Django's built-in `User` model is linked one-to-one to `Customer` or `Employee`. A customer signs in with their customer number as their username; staff use their provisioned Django username.
- Staff create customers in Django Admin. Creating a customer also creates its first checking account and a linked Django user with an unusable password. Staff set the customer's password through the linked user in Admin; there is no public signup.
- Customer pages resolve the `Customer` from the signed-in user. They show that customer's accounts, allow edits to the permitted address/name fields, and provide card PIN setup. A soft-deleted customer is denied access and their linked user and cards are disabled.
- Django Axes applies the configured five-failure username/IP limit with a rolling 15-minute window. Staff access is controlled by Django's staff status and admin permissions.

### ATM and Office withdrawal

1. Staff issue a simulated `BankCard` in Admin. The signed-in customer chooses that card and sets a four-digit PIN. Only a Django password hash is stored.
2. The ATM screen accepts the card PIN, checking account, and amount. It offers only the customer's non-deleted checking accounts. The selected institution BIC is resolved from the customer's bank.
3. Three incorrect card PIN attempts lock the card. Only staff can unlock it with the Admin reset action; changing a PIN does not unlock a locked card.
4. `StatementService` creates monthly statements as needed. Cash account opening creates the current month's statement automatically; if an older account has no statement for the current month, its first withdrawal creates one using the account's current balance as its opening balance. When a later month's first transaction arrives, the prior statement is closed and the new one links to it as predecessor. Statement period boundaries use Django's configured timezone (currently UTC); the BUY daily limit separately uses Europe/Vienna calendar dates.
5. After sign-in, the **Withdrawals** screen offers ATM and, to eligible employees, Office withdrawal. Office access requires Django staff status and a linked `Employee` profile. The employee's bank scopes customer lookup and checking accounts. The employee attests that they checked the customer's ID in person; the application records only that attestation, not document details. Staff select an account and amount, then confirm that the simulated cash handover succeeded before financial booking. The application does not represent physical cash.
6. ATM PIN validation and Office identity attestation happen in their respective entry paths. Both call `TransactionManagementService` for the shared atomic debit, posting, statement update, idempotency, and audit workflow. `PaymentOperation.channel` records `ATM` or `OFFICE`; only ATM postings store a terminal ID. A cancelled or unsuccessful handover creates no financial records and is audited.

Staff manage customers and accounts in Django Admin and issue/reset cards there. Customer and account deletion are soft deletes; card lock reset is audited. Account balances are read-only in Admin, and statements, transactions, payment operations and audit history cannot be changed there. Staff do not need to create statements manually.

### Standing-order creation

The customer-facing **Standing orders** page is available at `/standing-orders/`. A signed-in customer chooses one of their active checking accounts as the source and an eligible active checking or savings account at the same bank as the target. A savings target is eligible only when its `refCheckAcc` points to the selected source checking account. The customer enters a positive amount, a frequency in whole months, a first execution date and an optional end date, reviews the summary, and confirms creation.

Creation stores a `StandingOrder` instruction and an audit event. It does **not** debit or credit either account, reserve funds, create a `PaymentOperation`, or create a `Transaction`. No scheduler or standing-order execution is included in this use case.

### Stock purchases and sales

1. Staff create `Stock` rows in Admin with a name, ISIN, positive price and inventory quantity. Prices can be edited there while the temporary database-backed adapter is in use. `MARKET_DATA_ADAPTER` selects the adapter; the default is `stockMarket.market_data.DatabaseMarketDataAdapter`.
2. A custody account belongs to a customer and references that customer's checking account. Custody accounts hold no cash; the linked checking account settles purchases.
3. The customer opens **Buy stocks**, chooses a custody account, an ISIN and a whole-share quantity, then reviews the quote and total. No money moves during review.
4. On confirmation, `TransactionManagementService.purchase_stock` rechecks ownership, account state, the price shown, available funds, stock inventory and the per-customer daily rule under row locks. It then atomically debits the checking account, decreases stock inventory, records the `StockTrade` (BUY), creates a `PurchasedStock` lot, writes one debit `Transaction` posting and updates the statement via `StatementService`.
5. A customer may complete at most one successful BUY of a given ISIN per Europe/Vienna calendar day. This is enforced in the service and by the database constraint `unique_daily_stock_buy_per_customer_isin`.
6. If the checking account has no open statement covering the purchase, one is created from the purchase time to one calendar month later, starting from the current balance. A failed purchase rolls back all financial changes and writes a failure audit event through `AuditService`; a repeated submission with the same request ID is idempotent.
7. After a successful purchase the customer sees a confirmation page with the executed trade and updated holdings. **Holdings** shows the customer's custody accounts and remaining purchased lots.
8. Fees, taxes and fractional shares are outside this slice. Stock inventory is not replenished automatically.

Customers can also use **Sell stocks** to review a quote and sell whole shares from their own custody account. The sale credits the custody account's linked checking account, increases bank inventory, and reduces held lots in FIFO order. Each sale records one SELL trade and one local credit posting atomically. Sale requests are idempotent and a changed quote requires a new review. The daily BUY limit applies to BUY only.

## Regular account transfers

Customers can open **Transfer** from the navigation, choose a source checking or savings account and an eligible destination checking or savings account at the same bank, enter an amount and optional payment reference, review the details, then confirm. The source must belong to the signed-in customer; the destination may belong to another active customer at that bank. The transfer service rechecks ownership, account eligibility and funds under account locks. It writes one debit and one credit posting to the two accounts' statements and records a single payment operation atomically. Savings accounts can transfer only to or from their linked checking account; custody accounts and interbank transfers are not supported. Repeated confirmation requests with the same request ID are idempotent.

Deposits and standing-order execution are not implemented. Standing orders currently save and audit the recurring instruction only; no scheduler executes them.

## Run the application with PostgreSQL in Docker

### Prerequisites

- Python 3.11 or newer (the committed dependencies include Django 5.2.8).
- Docker Desktop or Docker Engine with the Docker Compose plugin, running locally.

### First-time setup (PowerShell, from the repository root)

Install the Python dependencies, create local configuration files, and start PostgreSQL:

```powershell
python -m pip install -r requirements.txt
Copy-Item .env.example .env
notepad .env
```

In `.env`, replace `POSTGRES_PASSWORD` with a private local development password. Then create Django's ignored local secret file:

```powershell
New-Item -ItemType Directory -Force banking/banking | Out-Null
python -c "import json; from django.core.management.utils import get_random_secret_key; open('banking/banking/secret.json','w',encoding='utf-8').write(json.dumps({'SECRET_KEY':get_random_secret_key()}))"
```

Start the database container and check that it becomes healthy:

```powershell
docker compose up -d db
docker compose ps
docker compose logs db
```

The Compose file starts only PostgreSQL. Django runs locally and reads the root `.env`; its `DB_ENGINE=postgresql` setting connects to `127.0.0.1:5432` by default. The database is stored in the named `banking_postgres_data` volume, so stopping/removing the container does not remove its data.

Run migrations, create the initial staff login, and start Django:

```powershell
Set-Location banking
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

Open `http://127.0.0.1:8000/` for the sign-in page or `http://127.0.0.1:8000/admin/` for staff administration. To stop PostgreSQL while keeping its data, run `docker compose stop db` from the repository root. Start it again with `docker compose start db`.

### Staff setup for cash withdrawal demonstrations

1. Sign in to `/admin/` as the superuser and create a customer. Customer creation also creates the first checking account and the linked Django user.
2. In Admin's Users section, open that linked user and set its password. The customer uses their customer number as username at `/`.
3. Create a bank card for the customer. The account's current-month statement is created automatically. Sign in as the customer, visit **Card PIN**, and set the four-digit PIN.
4. Visit **Withdrawals** and choose **ATM withdrawal**, then choose the card/account, enter the PIN and a positive amount up to cents, and confirm.
5. To enable Office withdrawal, ensure the staff login has Django's `is_staff` status. In Admin, add an `Employee` record, select that staff user in its **User** field, and set its **Bank**. Sign in with that staff user, choose **Office withdrawal**, look up a customer at the employee's bank, attest the in-person ID check, select a checking account and amount, then confirm the simulated handover. No separate Django permission is needed.

### Staff setup for a stock-purchase demonstration

1. In Admin, create a `Stock` with a name, ISIN, positive price and inventory quantity. Optionally set the quote timestamp.
2. Open a custody account for the customer that references one of that customer's checking accounts.
3. Sign in as the customer and visit **Buy stocks**. Choose the custody account and stock, enter a whole-share quantity, review the quote, then confirm. The checking balance, stock inventory, custody lot, trade, posting, statement and audit event update together.

### Database and development commands

For a database client such as DBeaver, connect to PostgreSQL using host `127.0.0.1`, port `5432`, and the database name, user and password from `.env`.

Run these commands from `banking/`:

```powershell
python manage.py check
python manage.py test
python manage.py makemigrations --check
```

The tests include model/service checks for PIN hashing, PIN lockout, calendar-month statement creation and rollover, funds, idempotency, atomic withdrawal behavior, stock inventory rules, market-data adaptation, price-change confirmation, the per-customer daily BUY limit and atomic stock settlement, plus HTTP integration checks for customer/staff login, customer isolation, profile updates, ATM/Office withdrawal flows and the stock purchase preview/confirm flow.

SQLite remains available for a quick local check by changing `DB_ENGINE=postgresql` to `DB_ENGINE=sqlite` in `.env`. SQLite does not provide the row-level locking needed to verify concurrent financial operations; use the Docker PostgreSQL database for that verification.
