# its-banking

Simulated Django retail banking project. The current slice implements Django session authentication, customer account/profile pages, staff administration, simulated bank cards and PINs, and an audited ATM cash-withdrawal use case.

## Project documentation

- [Project decisions](PROJECT_DECISIONS.md) records the agreed scope and security choices.
- [Proposed model changes](PROPOSED_MODEL_CHANGES.md) tracks schema changes and their implementation status.
- [AGENTS.md](AGENTS.md) contains the project design guide, component ownership, and domain rules.

## Local setup

Install Python dependencies and create a local secret file at `banking/banking/secret.json`:

```json
{"SECRET_KEY": "replace-with-a-private-random-key"}
```

From the repository root in PowerShell:

```powershell
python -m pip install -r requirements.txt
Copy-Item .env.example .env
# Set a private POSTGRES_PASSWORD in .env before starting Compose.
docker compose up -d db
Set-Location banking
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

The root `.env` configures both Compose and Django. The `.env.example` values are for local development only. PostgreSQL is the default configured database when `DB_ENGINE=postgresql`; remove/change that variable to use SQLite for a quick local check. SQLite does not provide the row-level locking required to validate financial concurrency behavior.

Customer login uses the customer number as the username. Staff create a customer and its first checking account together in Django Admin; the linked user starts with an unusable password and staff can set it through the Users administration. Add an active statement covering the current time to each account before attempting an ATM withdrawal. Staff can create cards in Admin. Customers set their four-digit card PIN after signing in.

Run the focused checks from `banking/`:

```powershell
python manage.py check
python manage.py test
```

The included tests run on SQLite. PostgreSQL-specific row locking and concurrent request behavior still need verification against a running PostgreSQL service.
