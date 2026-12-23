PY := .venv/bin/python

.PHONY: setup tools test verify handoff

setup:
	python3 -m venv .venv
	$(PY) -m pip install --disable-pip-version-check -r requirements.lock
	$(PY) -m pip check
	$(MAKE) tools
	$(PY) -m foundry prepare

tools:
	$(PY) -m pip download --disable-pip-version-check --no-deps --only-binary=:all: --require-hashes -r config/tool-wheels.lock -d .runtime/wheels

test:
	$(PY) -m unittest discover -v

verify:
	$(PY) scripts/verify.py

handoff:
	$(PY) scripts/handoff.py
