#!/usr/bin/env bash
# Generate cartograph/scip_pb2.py from the vendored scip.proto so load_scip_index
# can decode a real index.scip. Uses grpcio-tools (pip) if present, else protoc.
set -euo pipefail
cd "$(dirname "$0")/.."

OUT="cartograph"
PROTO="cartograph/scip.proto"

if python3 -c "import grpc_tools.protoc" 2>/dev/null; then
  echo "generating with grpcio-tools..."
  python3 -m grpc_tools.protoc -I cartograph --python_out="$OUT" "$PROTO"
elif command -v protoc >/dev/null 2>&1; then
  echo "generating with protoc $(protoc --version)..."
  protoc -I cartograph --python_out="$OUT" "$PROTO"
else
  echo "need grpcio-tools (pip install grpcio-tools) or protoc on PATH" >&2
  exit 1
fi

echo "wrote $OUT/scip_pb2.py"
echo "now: cartograph index --scip index.scip --repo grill --out graph.json"
