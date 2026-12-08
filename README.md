# ron-zilka

Python project for identifying real estate investment opportunities by comparing **Approved Building Rights** against **Utilized Building Rights**.

> **Status:** Initial project scaffolding only. No domain logic has been implemented yet.

## Requirements

- Python 3.12+

## Setup

Create a virtual environment and install the package in editable mode with development tools:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

## Development

```bash
ruff check .          # Lint
ruff format --check . # Check formatting (use `ruff format .` to auto-format)
mypy                  # Static type checking
pytest                # Run tests
```

## Project Layout

```text
.
├── .github/workflows/ci.yml  # CI checks (lint, format, type check, tests)
├── src/ron_zilka/            # Application package (src layout)
├── tests/                    # Test suite
└── pyproject.toml            # Packaging and tooling configuration
```
