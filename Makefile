# uv creates and updates .venv; every target runs inside it.
PY := uv run python

.PHONY: venv install test test-e2e test-remote-dev test-remote-dev-e2e coverage run lint format clean

# Create .venv and install the locked dependencies, dev tools and this tree (editable)
install:
	uv sync --locked

venv: install

# Run the CLI
run:
	$(PY) -m cli.main

# Run tests
test:
	uv run pytest tests/

# Measure src coverage and refresh the README badge
coverage:
	uv run pytest tests/ --cov=src --cov-report=term-missing --cov-report=xml \
		--ignore=tests/test_real_e2e_integration.py \
		--ignore=tests/test_real_e2e_storage.py \
		--ignore=tests/test_hetzner_storage.py \
		--ignore=tests/test_workspace_git_clone.py \
		--ignore=tests/test_real_e2e_vpn.py \
		--ignore=tests/test_real_e2e_vpn_tunnel.py
	$(PY) scripts/coverage_badge.py --write

# Run E2E tests with Hetzner integration
test-e2e:
	$(PY) test_hetzner_integration.py

# Run remote dev unit tests
test-remote-dev:
	uv run pytest tests/test_remote_dev.py -v

# Run remote dev E2E tests
test-remote-dev-e2e:
	uv run pytest tests/test_workspace_git_clone.py -v -m e2e

# Run linting
# Same checks as CI (ruff is pinned in pyproject.toml)
lint:
	uv run ruff check .
	uv run ruff format --check .

# Apply ruff's formatting and safe lint fixes
format:
	uv run ruff check --fix .
	uv run ruff format .

# Clean build artifacts
clean:
	find . -type f -name "*.pyc" -delete
	find . -type d -name "__pycache__" -delete

# All-in-one development setup
setup: install clean

# Run all tests
test-all: test test-e2e test-remote-dev test-remote-dev-e2e

# Default target
all: install test lint
