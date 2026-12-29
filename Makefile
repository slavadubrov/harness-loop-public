.DEFAULT_GOAL := help
.PHONY: help setup format lint types scan test check reports simulate build

CAMPAIGNS := $(wildcard examples/sql_desk/campaigns/*)

help: ## List the targets
	@awk 'BEGIN {FS = ":.*## "} /^[a-z0-9_-]+:.*## / {printf "  %-9s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

setup: ## Install the locked dependencies
	uv sync --locked

# ---- Checks -------------------------------------------------------------------

format: ## Sort imports, apply safe fixes, format
	uv run --locked ruff check --fix .
	uv run --locked ruff format .

lint: ## Ruff
	uv run --locked ruff check .
	uv run --locked ruff format --check .

types: ## Pyrefly
	uv run --locked pyrefly check

scan: ## Skylos: secrets, security findings, vulnerable dependencies
	SKYLOS_NO_TELEMETRY=1 uv run --locked skylos . -a --gate --no-upload --no-clipboard --format concise

test: ## Unit tests; they also run the code of README.md and docs/guide.md
	uv run --locked pytest -n auto

check: lint types scan test ## Everything above; run it before a commit

# ---- Saved campaigns, documentation and release ---------------------------------

reports: $(CAMPAIGNS:%=%/REPORT.md) ## Rebuild the reports of the saved campaigns, no API key

examples/sql_desk/campaigns/%/REPORT.md: FORCE
	uv run --locked heldfixed-loop report examples.sql_desk.target:TARGET $(@D) > /dev/null

FORCE:

simulate: ## Print the simulation table of docs/guide.md, one minute
	uv run --locked python docs/simulate.py

build: ## Build the package into dist/
	rm -rf dist
	uv build
