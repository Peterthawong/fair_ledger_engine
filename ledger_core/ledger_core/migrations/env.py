from alembic import context

from ledger_core.migrate import run_env

run_env(context)
