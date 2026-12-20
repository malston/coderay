.PHONY: help install install-global uninstall pricing test verify spelling lint build clean
.DEFAULT_GOAL := help

help: ## Show this help
	@grep -E '^[a-zA-Z0-9_-]+:.*## .*$$' $(MAKEFILE_LIST) | sort | awk 'BEGIN {FS = ":.*## "}; {printf "%-10s %s\n", $$1, $$2}'

install: ## Sync dependencies from uv.lock
	uv sync --locked

install-global: ## Install the crawl CLI onto your PATH via uv tool
	uv tool install --editable .

uninstall: ## Uninstall the crawl CLI
	uv tool uninstall crawl

pricing: ## Seed ~/.config/crawl/pricing.json with current model prices
	uv run scripts/pricing_overrides.py init

test: ## Run the test suite
	uv run pytest tests/ -q

verify: ## Run the suite and print a verdict read from pytest's own results
	uv run python scripts/verify.py

spelling: ## Report British spellings in tracked text
	uv run python scripts/find_british_spellings.py

lint: ## Report pyflakes findings in src and tests
	uv run ruff check src tests

build: ## Build sdist and wheel
	uv build

clean: ## Remove build artifacts, caches, and the venv
	rm -rf output/ dist/ .pytest_cache .venv
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
