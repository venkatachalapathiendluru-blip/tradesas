#!/bin/bash
# Rebuild React frontend using Docker (works around system libstdc++ bug)
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

echo "Building React frontend via Docker..."
docker build -f frontend/Dockerfile.build -t tradeassist-build frontend/
docker run --rm -v "$DIR/frontend/dist:/output" tradeassist-build sh -c "cp -r /app/dist/. /output/"
echo "Done. Built files in frontend/dist/"
ls -la frontend/dist/assets/
