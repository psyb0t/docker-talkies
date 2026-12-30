#!/bin/bash
# Real WebSocket and OpenAI-compatible HTTP tests for the TinyASR executor on
# the CPU image. The stream start message carries no language, so the run
# covers tinylid detection, the buffered replay, live partials and the
# full-context file pass on the committed English fixture.

set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
readonly SCRIPT_DIR="$script_dir"
readonly TINYASR_SLUG="${TINYASR_SLUG:-tinyasr-en-ru-uk}"

echo "[tinyasr] testing ${TINYASR_SLUG}"
env \
	"HARNESS_IMAGE=${HARNESS_IMAGE:-psyb0t/talkies:local}" \
	HARNESS_DEVICE=cpu \
	HARNESS_USE_GPU=0 \
	"STREAM_MODELS=$TINYASR_SLUG" \
	"ASR_SLUG=$TINYASR_SLUG" \
	bash "${SCRIPT_DIR}/e2e_streaming_asr.sh"
