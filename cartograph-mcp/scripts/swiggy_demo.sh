#!/usr/bin/env bash
# End-to-end "Swiggy scenario": build a Cartograph graph for Swiggy/grill and wire
# it into Claude Code as an MCP server, then point you at the ablation.
#
#   scripts/swiggy_demo.sh [TARGET_DIR]
#
# Real path (Go + scip-go present): clone grill, emit a precise SCIP index, and
# index it -> graph.json. Offline fallback (no Go): build from the pre-baked grill
# + mesh fixtures so the demo still runs. Either way you end with a graph.json the
# MCP server serves and an .mcp.json the agent reads.
set -euo pipefail

CARTO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
TARGET="${1:-$CARTO_DIR/grill-demo}"
GRILL_REPO="https://github.com/Swiggy/grill"
PY="${PYTHON:-python3}"
export PYTHONPATH="$CARTO_DIR:${PYTHONPATH:-}"
CARTO="$PY -m cartograph.cli"

mkdir -p "$TARGET"
echo "==> target: $TARGET"

have() { command -v "$1" >/dev/null 2>&1; }

if have go && have scip-go && have git; then
  echo "==> real SCIP path (go + scip-go detected)"
  if [ ! -d "$TARGET/grill/.git" ]; then
    git clone --depth 1 "$GRILL_REPO" "$TARGET/grill"
  fi
  ( cd "$TARGET/grill" && scip-go --output index.scip )
  bash "$CARTO_DIR/scripts/gen_scip_pb2.sh"   # ensure scip_pb2 exists for decoding
  $CARTO index --scip "$TARGET/grill/index.scip" --repo grill --out "$TARGET/graph.json"
  AGENT_REPO="$TARGET/grill"
else
  echo "==> offline fallback (no go/scip-go): building from fixtures"
  $CARTO build \
    --facts "$CARTO_DIR/fixtures/grill.facts.json" "$CARTO_DIR/fixtures/boutique.facts.json" \
    --out "$TARGET/graph.json"
  AGENT_REPO="$TARGET"
fi

# Wire the agent: .mcp.json next to the repo the agent will edit.
cat > "$AGENT_REPO/.mcp.json" <<JSON
{
  "mcpServers": {
    "cartograph": {
      "type": "stdio",
      "command": "$PY",
      "args": ["-m", "cartograph.server"],
      "env": {
        "PYTHONPATH": "$CARTO_DIR",
        "CARTOGRAPH_GRAPH": "$TARGET/graph.json"
      }
    }
  }
}
JSON

echo
echo "==> graph built:   $TARGET/graph.json"
echo "==> agent config:  $AGENT_REPO/.mcp.json"
echo
echo "Sanity-check the graph the agent will see:"
echo "    CARTOGRAPH_GRAPH=$TARGET/graph.json $CARTO qa --graph $TARGET/graph.json --limit 5"
echo
echo "Run the MCP server by hand (stdio):"
echo "    CARTOGRAPH_GRAPH=$TARGET/graph.json $PY -m cartograph.server"
echo
echo "Use it in Claude Code (from $AGENT_REPO):"
echo "    claude   # tools appear as mcp__cartograph__{who_calls,blast_radius,context_pack,...}"
echo
echo "Run the ablation (graph MCP on vs off, same agent, grill SLT as verifier):"
echo "    $CARTO ablate --repo $AGENT_REPO --mcp-config $AGENT_REPO/.mcp.json --verify grill_slt"
