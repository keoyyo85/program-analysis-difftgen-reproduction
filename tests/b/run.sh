#!/usr/bin/env bash
# B correctness tests. Run from anywhere; JDK needed for integration cases.
set -euo pipefail
cd "$(dirname "$0")/../.."
PY="${PY:-python}"
"$PY" -m unittest discover -s tests/b -v
