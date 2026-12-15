#!/bin/bash

set -euo pipefail

test_directory="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=harness.sh
source "$test_directory/harness.sh"

readonly INDEX_MODEL=index-tts-2.5
readonly ZONOS_MODEL=zonos3-mini
readonly VOXCPM_MODEL=voxcpm2
readonly REFERENCE="$BASHPID-expressive-reference"
readonly EMOTION="$BASHPID-expressive-emotion"
readonly MAX_REQUEST_SECONDS=310

harness_start "$INDEX_MODEL,$ZONOS_MODEL,$VOXCPM_MODEL"
audio_directory="$(mktemp -d "$HARNESS_CACHE_DIR/expressive-audio.XXXXXXXX")"
cleanup() {
    local status=$?
    set +e
    rm -f -- "$audio_directory/speech.wav" \
        "$HARNESS_CACHE_DIR/custom-voices/$REFERENCE.wav" \
        "$HARNESS_CACHE_DIR/custom-voices/$EMOTION.wav"
    rmdir -- "$audio_directory"
    _harness_cleanup
    exit "$status"
}
trap cleanup EXIT
install -m 644 "$_HARNESS_REPO_ROOT/voices/qwen3/alloy.wav" "$HARNESS_CACHE_DIR/custom-voices/$REFERENCE.wav"
install -m 644 "$_HARNESS_REPO_ROOT/voices/qwen3/echo.wav" "$HARNESS_CACHE_DIR/custom-voices/$EMOTION.wav"

generate() {
    curl --fail-with-body --silent --show-error --max-time "$MAX_REQUEST_SECONDS" \
        --header 'Content-Type: application/json' --data "$1" \
        --output "$audio_directory/speech.wav" "$TALKIES_BASE_URL/v1/audio/speech" || return 1
    python3 - "$audio_directory/speech.wav" <<'PY'
import sys
import wave

with wave.open(sys.argv[1], "rb") as wav:
    assert wav.getnchannels() == 1
    assert wav.getsampwidth() == 2
    assert wav.getnframes() > wav.getframerate()
    assert any(wav.readframes(wav.getnframes()))
PY
}

test_index_uses_emotion_reference() {
    local payload
    payload="$(jq -n --arg model "$INDEX_MODEL" --arg voice "$REFERENCE" \
        --arg emotion "$EMOTION" \
        '{model:$model,voice:$voice,emotion_voice:$emotion,input:"The quiet library opens at nine.",response_format:"wav"}')"
    generate "$payload"
}

test_zonos_uses_steering() {
    local payload
    payload="$(jq -n --arg model "$ZONOS_MODEL" --arg voice "$REFERENCE" \
        '{model:$model,voice:$voice,voice_controls:{happy:2,pace:1},input:"Biblioteca se deschide la ora nouă.",response_format:"wav"}')"
    generate "$payload"
}

test_voxcpm_uses_instructions() {
    local payload
    payload="$(jq -n --arg model "$VOXCPM_MODEL" --arg voice "$REFERENCE" \
        '{model:$model,voice:$voice,instructions:"Quiet, tense whisper.",input:"The quiet library opens at nine.",response_format:"wav"}')"
    generate "$payload"
}

harness_run_tests test_index_uses_emotion_reference test_zonos_uses_steering test_voxcpm_uses_instructions
