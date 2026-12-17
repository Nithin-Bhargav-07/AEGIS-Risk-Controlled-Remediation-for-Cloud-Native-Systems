.PHONY: help install dev-install lint test docker-up docker-down embed-runbooks seed-db run-api run-simulator run-evaluation evidence-baseline provider embeddings-migrate cluster cluster-down policy-test name-check clean

help:
	@echo ""
	@echo "AEGIS — Development Commands"
	@echo "====================================="
	@echo "install          Install production dependencies"
	@echo "dev-install      Install dev + test dependencies"
	@echo "lint             Run ruff + mypy"
	@echo "test             Run pytest suite with coverage"
	@echo "docker-up        Start all Docker services"
	@echo "docker-down      Stop and remove Docker services"
	@echo "embed-runbooks   Embed SME runbooks into pgvector"
	@echo "embeddings-migrate  Move an existing DB to 384-dim local embeddings"
	@echo "provider         Show the configured LLM + embedding providers"
	@echo "seed-db          Initialize schema + seed cluster registry"
	@echo "run-api          Start FastAPI server (hot reload)"
	@echo "run-simulator    Start log + incident simulator"
	@echo "run-evaluation   Run full AI-Judge evaluation suite"
	@echo "evidence-baseline  Run clean vs degraded observability evidence baseline"
	@echo "cluster          Create kind cluster + namespaces + OPA/Gatekeeper policy"
	@echo "cluster-down     Delete the kind cluster"
	@echo "policy-test      Run the Rego policy unit check (requires opa)"
	@echo "name-check       Verify no legacy project names remain in the repo"
	@echo "clean            Remove build artifacts"
	@echo ""

install:
	pip install -e .

dev-install:
	pip install -e ".[dev]"

lint:
	ruff check . --fix
	mypy . --ignore-missing-imports

test:
	pytest tests/ -v --cov=. --cov-report=html --cov-report=term-missing

docker-up:
	docker-compose up -d --build
	@echo "Waiting for PostgreSQL to be ready..."
	@sleep 5
	@echo "Services up. API: http://localhost:8000  Dashboard: http://localhost:8501"

docker-down:
	docker-compose down -v

embed-runbooks:
	python -m rag.pipeline

embeddings-migrate:
	psql "$$DATABASE_URL" -f docker/migrations/001_local_embeddings_384.sql
	@echo "Now re-index: make embed-runbooks"

provider:
	@python -c "from config.settings import settings; print(f'chat={settings.llm_provider}  embeddings={settings.embedding_provider}  dims={settings.embedding_dimensions}')"

seed-db:
	python -c "from docker.init_db import seed; seed()"

run-api:
	uvicorn api.main:app --host 0.0.0.0 --port 8000 --reload --log-level info

run-simulator:
	python -m log_simulator.simulator

run-evaluation:
	python -m evaluation.run_evaluation

evidence-baseline:
	python -m evaluation.run_evidence_baseline

cluster:
	./deploy/kind/setup.sh cluster
	./deploy/kind/setup.sh namespaces
	./deploy/kind/setup.sh gatekeeper

cluster-down:
	kind delete cluster --name aegis

policy-test:
	opa test aegis/policy/policies -v

name-check:
	@! grep -rniE "kube(mind|aiops)|EGDRC" . --exclude-dir=__pycache__ --exclude-dir=.pytest_cache --exclude=Makefile

clean:
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
	find . -name "*.pyc" -delete 2>/dev/null || true
	rm -rf dist/ build/ *.egg-info/ .pytest_cache/ htmlcov/ .coverage
