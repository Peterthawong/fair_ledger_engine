PACKAGES := ledger_core points_predict licensed_gaming

.PHONY: up down install test

up:            ## start PostgreSQL + Redis
	docker compose up -d

down:
	docker compose down

install:       ## editable installs, core first
	pip install -e "ledger_core[dev]" -e points_predict -e licensed_gaming

test:          ## run every package's suite (needs `make up`)
	@set -e; for p in $(PACKAGES); do echo "== $$p"; (cd $$p && python -m pytest -q); done
