PORT ?= 8000

DEV_IMAGE := psyb0t/talkies-dev:latest
PYPROJECT := pyproject.toml
VERSION ?= $(shell awk -F'"' '/^version *= *"/ {print $$2; exit}' $(PYPROJECT))
CPU_IMAGE := psyb0t/talkies:local
CPU_VERSIONED_IMAGE := psyb0t/talkies:v$(VERSION)
CPU_LATEST_IMAGE := psyb0t/talkies:latest
CUDA_IMAGE := psyb0t/talkies:local-cuda
CUDA_VERSIONED_IMAGE := psyb0t/talkies:v$(VERSION)-cuda
CUDA_LATEST_IMAGE := psyb0t/talkies:latest-cuda
BUMP_HOST := bash scripts/bump_exclude_newer.sh $(PYPROJECT)

UID := $(shell id -u)
GID := $(shell id -g)

# Sandboxed dev container — all dev-side commands run inside this so the host
# stays clean. The dev image is light: python + uv + lint/format/test tools.
# Heavy ML deps (torch + nemo_toolkit) live ONLY in the prod images — they're
# multi-GB and CPU/CUDA-variant-specific, so there's no single dev install
# that makes sense. Unit tests stub the ML backends.
DEV_RUN := docker run --rm \
	-u $(UID):$(GID) \
	-e HOME=/tmp \
	-v $(PWD):/work \
	-w /work \
	$(DEV_IMAGE)

DEV_RUN_TTY := docker run --rm -it \
	-u $(UID):$(GID) \
	-e HOME=/tmp \
	-v $(PWD):/work \
	-w /work \
	$(DEV_IMAGE)

.PHONY: help dev-image shell \
        version \
        build build-cuda build-all \
        run run-cuda \
        test test-unit test-integration test-streaming test-streaming-custom test-streaming-tinyasr \
        test-streaming-custom-cuda \
        lint format check clean docs audit-compose \
        pkg-lock pkg-upgrade pkg-add pkg-remove pkg-update \
        compile-heavy

help: ## Show this help
	@awk 'BEGIN {FS = ":.*?## "} /^[a-zA-Z_-]+:.*?## / {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

# -----------------------------------------------------------------------------
# Dev container — every other target depends on this.
# -----------------------------------------------------------------------------

dev-image: ## Build/refresh the sandboxed dev image
	docker build -f Dockerfile.dev -t $(DEV_IMAGE) .

shell: dev-image ## Drop into a shell inside the dev container
	$(DEV_RUN_TTY) bash

# -----------------------------------------------------------------------------
# Package management — uv inside the dev container.
# Every mutation moves [tool.uv] exclude-newer to UTC midnight seven days ago,
# preserving the supply-chain age gate while keeping its cutoff current.
# -----------------------------------------------------------------------------

pkg-lock: dev-image ## Refresh uv.lock (honors current exclude-newer)
	$(DEV_RUN) uv lock

pkg-upgrade: dev-image ## Bump exclude-newer + refresh lock with newest pins
	$(BUMP_HOST)
	$(DEV_RUN) uv lock --upgrade

pkg-add: dev-image ## Add a package (usage: make pkg-add PKG=name[==ver])
	@test -n "$(PKG)" || (echo "usage: make pkg-add PKG=name[==ver]" >&2; exit 1)
	$(BUMP_HOST)
	$(DEV_RUN) uv add --no-sync $(PKG)

pkg-remove: dev-image ## Remove a package (usage: make pkg-remove PKG=name)
	@test -n "$(PKG)" || (echo "usage: make pkg-remove PKG=name" >&2; exit 1)
	$(BUMP_HOST)
	$(DEV_RUN) uv remove --no-sync $(PKG)

pkg-update: dev-image ## Upgrade ONE package (usage: make pkg-update PKG=name)
	@test -n "$(PKG)" || (echo "usage: make pkg-update PKG=name" >&2; exit 1)
	$(BUMP_HOST)
	$(DEV_RUN) uv lock --upgrade-package $(PKG)

compile-heavy: dev-image ## Recompile hash-locked requirements-heavy-{cpu,cuda}.txt from scripts/heavy-deps-*.in
	$(DEV_RUN) bash scripts/compile-heavy-deps.sh

version: ## Print the release tag derived from pyproject.toml
	@echo v$(VERSION)

# -----------------------------------------------------------------------------
# Production image builds.
# -----------------------------------------------------------------------------

build: ## Build the CPU image and tag local, versioned, and latest forms
	docker build -f Dockerfile \
		-t $(CPU_IMAGE) \
		-t $(CPU_VERSIONED_IMAGE) \
		-t $(CPU_LATEST_IMAGE) .

build-cuda: ## Build the CUDA image and tag local, versioned, and latest forms
	docker build -f Dockerfile.cuda \
		-t $(CUDA_IMAGE) \
		-t $(CUDA_VERSIONED_IMAGE) \
		-t $(CUDA_LATEST_IMAGE) .

build-all: build build-cuda ## Build both production images

# -----------------------------------------------------------------------------
# Local run targets.
# -----------------------------------------------------------------------------

run: build ## Run CPU image locally (uses ~/.talkies-data for models + voices + files)
	mkdir -p $$HOME/.talkies-data
	docker run --rm -it \
		-v $$HOME/.talkies-data:/data \
		-e TALKIES_DEVICE=cpu \
		-e HF_HUB_OFFLINE=0 \
		-p $(PORT):8000 \
		$(CPU_IMAGE)

run-cuda: build-cuda ## Run CUDA image locally (requires --gpus all support)
	mkdir -p $$HOME/.talkies-data
	docker run --rm -it --gpus all \
		-v $$HOME/.talkies-data:/data \
		-e TALKIES_DEVICE=cuda \
		-e HF_HUB_OFFLINE=0 \
		-p $(PORT):8000 \
		$(CUDA_IMAGE)

# -----------------------------------------------------------------------------
# Test / lint / format — all inside the dev container.
# -----------------------------------------------------------------------------

test: test-unit ## Run unit tests (fast, offline, no GPU)

test-unit: dev-image ## Run unit tests in the dev container
	$(DEV_RUN) pytest tests -v --ignore=tests/integration

# Integration suite — needs a real CUDA host. Runs on the host (NOT inside
# the dev container) because it spawns sibling docker containers and pokes
# the talkies HTTP port directly. Builds the CUDA image first unless
# TALKIES_SKIP_BUILD=1.
test-integration: ## Run CUDA integration tests (host-side, needs --gpus all)
	@bash tests/integration/run.sh

test-streaming: build ## Run the CPU-native real WebSocket streaming ASR test
	TALKIES_SKIP_BUILD=1 bash tests/integration/e2e_streaming_asr.sh

test-streaming-custom: build ## Run real CPU Sherpa-ONNX/Vosk WebSocket and HTTP ASR tests
	TALKIES_SKIP_BUILD=1 bash tests/integration/e2e_streaming_custom_backends.sh

test-streaming-custom-cuda: build-cuda ## Run real CUDA Sherpa WebSocket and HTTP ASR tests
	HARNESS_IMAGE=$(CUDA_IMAGE) CUSTOM_HARNESS_DEVICE=cuda CUSTOM_HARNESS_USE_GPU=1 \
		TALKIES_SKIP_BUILD=1 bash tests/integration/e2e_streaming_custom_backends.sh sherpa-stream-test

test-streaming-tinyasr: build ## Run real CPU TinyASR WebSocket and HTTP ASR tests
	TALKIES_SKIP_BUILD=1 bash tests/integration/e2e_tinyasr.sh

lint: dev-image ## Lint python sources
	$(DEV_RUN) flake8 src
	$(DEV_RUN) mypy src

format: dev-image ## Format python sources
	$(DEV_RUN) isort src
	$(DEV_RUN) black src

check: lint test ## Lint + tests

audit-compose: ## Check the standalone and tailnet Compose configurations
	bash scripts/audit-compose.sh

# -----------------------------------------------------------------------------
# Documentation site: built host-side with the GitHub Pages Jekyll image.
# -----------------------------------------------------------------------------

docs: docs-build ## Build the GitHub Pages site into website/build



clean: ## Remove build / cache artifacts (host-side)
	docker rmi $(CPU_IMAGE) $(CUDA_IMAGE) 2>/dev/null || true
	rm -rf build dist *.egg-info .pytest_cache .mypy_cache .ruff_cache .venv
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true

OPENAPI_FILE ?= openapi.yaml
PYTHON_CLIENT_DIR := pkg/clients/python/talkies-client
PYTHON_CLIENT_TEMPLATES := pkg/clients/python/templates
PAGES_NODE_IMAGE := node:24.21.0-bookworm-slim@sha256:d6aa754f16b3197301076f047b5def2f02ea1dbbc2ca920407d46d7ec7f87b20
DOCS_RUN := docker run --rm --cap-drop ALL --security-opt no-new-privileges \
	--user "$$(id -u):$$(id -g)" -e HOME=/tmp -e COREPACK_HOME=/work/website/.corepack \
	-v "$(CURDIR):/work:ro" -v "$(CURDIR)/website:/work/website" -w /work/website

.PHONY: docs-openapi generate generate-check docs-build
docs-openapi: dev-image ## Export openapi.yaml from FastAPI
	docker run --rm --network none --user "$(UID):$(GID)" \
		-e TALKIES_MODELS_FILE=/work/models-cpu.json -e TALKIES_DEVICE=cpu \
		-v "$(CURDIR):/work:ro" -w /work $(DEV_IMAGE) \
		python scripts/export_openapi.py > "$(OPENAPI_FILE)"

generate: docs-openapi ## Regenerate the OpenAPI spec and typed Python client
	$(DEV_RUN) openapi-python-client generate --path "$(OPENAPI_FILE)" --meta uv --custom-template-path "$(PYTHON_CLIENT_TEMPLATES)" \
		--output-path "$(PYTHON_CLIENT_DIR)" --fail-on-warning --overwrite

generate-check: dev-image ## Verify the checked-in spec and generated client
	$(DEV_RUN) sh -ec 'tmp=$$(mktemp -d); \
		TALKIES_MODELS_FILE=/work/models-cpu.json TALKIES_DEVICE=cpu \
			python scripts/export_openapi.py > "$$tmp/openapi.yaml"; \
		diff -u "$(OPENAPI_FILE)" "$$tmp/openapi.yaml"; \
		openapi-python-client generate --path "$$tmp/openapi.yaml" --meta uv --custom-template-path "$(PYTHON_CLIENT_TEMPLATES)" \
			--output-path "$$tmp/client" --fail-on-warning; \
		diff -ru -x .ruff_cache -x __pycache__ "$(PYTHON_CLIENT_DIR)" "$$tmp/client"'

docs-build: ## Build and check the documentation site
	$(DOCS_RUN) $(PAGES_NODE_IMAGE) corepack pnpm install --frozen-lockfile --ignore-scripts --store-dir .pnpm-store
	$(DOCS_RUN) --network none -e OPENAPI_FILE="$(OPENAPI_FILE)" $(PAGES_NODE_IMAGE) corepack pnpm run build
