# Backend

The one backend for GDG Qassim's score system: the API behind the
[Admin](https://github.com/Google-Developer-Group-Qassim-Unversity/Admin) panel,
the public [Website](https://github.com/Google-Developer-Group-Qassim-Unversity/Website),
and the iOS App. FastAPI + SQLAlchemy + Alembic on MySQL. See [AGENTS.md](AGENTS.md)
for how the repos fit together, the branch flow and the conventions the tests enforce.

## Local Development

### Virtual Environment and Dependencies

This project uses [uv](https://docs.astral.sh/uv/) for package and project management
([install](https://docs.astral.sh/uv/#installation)).

Create a virtual environment and install all dependencies (including dev tools):

```bash
uv sync --dev
```

See all dependencies including transitive ones:

```bash
uv tree
```

### Environment Variables and Secret Management

This project uses [Infisical](https://infisical.com/) on a self-hosted instance at
[infisical.albrrak773.com](https://infisical.albrrak773.com/) to manage secrets.
**We do not commit `.env` files.**

Commands that run the FastAPI server, migrations, or scripts use `infisical run` to inject
the environment variables declared on [`Settings`](./app/config.py)
(documented in [docs/ENVIRONMENT_VARIABLES.md](docs/ENVIRONMENT_VARIABLES.md)).

### Running Commands

We use [poethepoet](https://poethepoet.natn.io/) (included in the `dev` dependency group)
for task shortcuts defined in [pyproject.toml](./pyproject.toml) under `[tool.poe.tasks]`.

List available tasks:

```bash
uv run poe
```

#### Run the FastAPI server

```bash
uv run poe dev
# runs 'fastapi dev --port 7001' with Infisical dev secrets
```

#### Run Type Check, Lint and Format

```bash
uv run poe typecheck
uv run poe lint
uv run poe format
```

#### Create and Run Migrations

```bash
# create an empty migration (write upgrade/downgrade by hand alongside app/DB/schema.py)
uv run alembic revision -m "describe change"

# run migrations against the local dev DB (Infisical dev env)
uv run poe migrate-dev

# or directly against DATABASE_URL
uv run poe migrate-local
```
