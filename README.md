# its-banking

Simulated Django retail banking project. The current repository contains the domain models and migrations; customer authentication, staff CRUD screens, and the ATM withdrawal flow are planned but not implemented yet.

## Project documentation

- [Project decisions](PROJECT_DECISIONS.md) records the agreed scope and security choices for the next implementation phase.
- [Proposed model changes](PROPOSED_MODEL_CHANGES.md) lists schema changes that are planned but not yet applied.
- [AGENTS.md](AGENTS.md) contains the project design guide, component ownership, and domain rules.

## Current local setup

The current Django settings use SQLite. The database file is `banking/db.sqlite3`; it is ignored by Git because it can contain local application data. The committed migrations can create the schema for a fresh local database.

The Django secret key is read from `banking/banking/secret.json`, which is ignored by Git. Create that file with a `SECRET_KEY` JSON value and replace the placeholder below with a private, random key. Do not commit `secret.json`.

```json
{"SECRET_KEY": "replace-with-a-private-random-key"}
```

From the repository root, run Django from the `banking` project directory:

```powershell
Set-Location banking
python manage.py migrate
python manage.py runserver
```

Use a Python environment with the project's Django version installed. Run `makemigrations` after model changes and commit the generated migration files along with those model changes.

## Planned database direction

PostgreSQL through Docker Compose is the agreed target for the transactional ATM workflow, because that workflow needs row-level locking. Django will continue running in the local Python environment. PostgreSQL configuration, its Compose service, and the required driver are **not set up yet**; SQLite remains the active database until that work is implemented.
