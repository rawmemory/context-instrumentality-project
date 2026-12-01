# Raw Memory — Unified Engineering & Release Makefile (inspired by yetone/magpie)
# Run from repo root: `make check-all`, `make test-ui`, `make app`, `make deploy-local`

.PHONY: lint test test-ui guard check-all wheel app app-install deploy-local ext-test clean-dist

WORKBENCH_JS := $(wildcard packages/eval/src/context_eval/workbench_assets/*.js)
SIGN_IDENTITY ?= -

lint:
	uv run ruff check .

test:
	uv run pytest -q

guard:
	uv run pytest tests/test_engineering_guards.py -q

test-ui:
	@for f in $(WORKBENCH_JS); do node --check "$$f" || exit 1; done
	uv run pytest tests/test_connector_plugins.py tests/test_engineering_guards.py -q

ext-test:
	cd extensions/browser && npm test && npm run build

check-all: lint test-ui test

wheel:
	uv build --wheel --out-dir dist/deliverables/python

app:
	SIGN_IDENTITY="$(SIGN_IDENTITY)" bash native/RawMemoryApp/scripts/build_app.sh

app-install: app
	osascript -e 'quit app "Raw Memory"' 2>/dev/null || true
	sleep 1.2
	killall RawMemoryApp 2>/dev/null || true
	sleep 0.4
	rm -rf "/Applications/Raw Memory.app"
	cp -R "dist/deliverables/macos-app/Raw Memory.app" "/Applications/Raw Memory.app"
	touch "/Applications/Raw Memory.app"
	open -a "/Applications/Raw Memory.app"

deploy-local: wheel
	uv run context-collectors service install --port 8765

clean-dist:
	rm -rf dist/deliverables/python dist/deliverables/macos-app
