.PHONY: check quality lint format-check format mypy basedpyright test example build

check: quality test example build

quality: lint format-check mypy basedpyright

lint:
	uv run --locked ruff check .

format-check:
	uv run --locked ruff format --check .

format:
	uv run --locked ruff check --fix-only .
	uv run --locked ruff format .

mypy:
	uv run --locked mypy

basedpyright:
	uv run --locked basedpyright

test:
	uv run --locked python -m unittest discover -s tests

example:
	uv run --locked python examples/mission_history.py

build:
	uv build
