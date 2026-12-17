.PHONY: test test-docker

# Run the test suite with the local venv (any Python >= 3.9)
test:
	.venv/bin/python -m pytest -q

# Run the test suite with Python 3.13 in a throwaway container (no local install)
test-docker:
	docker run --rm -v $$(pwd):/app -w /app python:3.13-alpine3.25 \
		sh -c "pip install -q -r requirements.txt -r requirements-dev.txt && pytest -q"
