# its-banking

A simulated Django retail banking project. The current implementation includes customer session authentication, customer account/profile pages, staff administration, simulated bank cards and PINs, and audited ATM and Office cash-withdrawal paths. Django runs in the local Python environment; PostgreSQL runs in Docker Compose.

## Project documentation

- [Project decisions](PROJECT_DECISIONS.md) records the agreed scope and security choices.
- [Proposed model changes](PROPOSED_MODEL_CHANGES.md) explains the model changes implemented for this slice.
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
4. `StatementService` creates one statement for each calendar month as needed. Cash account opening creates the current month's statement automatically; if an older account has no statement for the current month, its first withdrawal creates one using the account's current balance as its opening balance. When a later month's first transaction arrives, the prior statement is closed and the new one links to it as predecessor. Period boundaries use Django's configured timezone (currently UTC).
5. After sign-in, the **Withdrawals** screen offers ATM and, to eligible employees, Office withdrawal. Office access requires Django staff status and a linked `Employee` profile. The employee's bank scopes customer lookup and checking accounts. The employee attests that they checked the customer's ID in person; the application records only that attestation, not document details. Staff select an account and amount, then confirm that the simulated cash handover succeeded before financial booking. The application does not represent physical cash.
6. ATM PIN validation and Office identity attestation happen in their respective entry paths. Both call `TransactionManagementService` for the shared atomic debit, posting, statement update, idempotency, and audit workflow. `PaymentOperation.channel` records `ATM` or `OFFICE`; only ATM postings store a terminal ID. A cancelled or unsuccessful handover creates no financial records and is audited.

Staff manage customers and accounts in Django Admin and issue/reset cards there. Customer and account deletion are soft deletes; card lock reset is audited. Account balances are read-only in Admin, and statements, transactions, payment operations and audit history cannot be changed there. Staff do not need to create statements manually.

### Standing-order creation

The customer-facing **Standing orders** page is available at `/standing-orders/`. A signed-in customer chooses one of their active checking accounts as the source and an eligible active checking or savings account at the same bank as the target. A savings target is eligible only when its `refCheckAcc` points to the selected source checking account. The customer enters a positive amount, a frequency in whole months, a first execution date and an optional end date, reviews the summary, and confirms creation.

Creation stores a `StandingOrder` instruction and an audit event. It does **not** debit or credit either account, reserve funds, create a `PaymentOperation`, or create a `Transaction`. No scheduler or standing-order execution is included in this use case.

Other financial use cases, such as transfers, deposits and trading, are not implemented in this slice.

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

### Database and development commands

For a database client such as DBeaver, connect to PostgreSQL using host `127.0.0.1`, port `5432`, and the database name, user and password from `.env`.

Run these commands from `banking/`:

```powershell
python manage.py check
python manage.py test
python manage.py makemigrations --check
```

The tests include model/service checks for PIN hashing, PIN lockout, calendar-month statement creation and rollover, funds, idempotency, and atomic withdrawal behavior, plus HTTP integration checks for customer/staff login, customer isolation, profile updates, and the ATM/Office withdrawal flows.

SQLite remains available for a quick local check by changing `DB_ENGINE=postgresql` to `DB_ENGINE=sqlite` in `.env`. SQLite does not provide the row-level locking needed to verify concurrent financial operations; use the Docker PostgreSQL database for that verification.
