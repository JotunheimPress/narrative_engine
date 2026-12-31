#!/usr/bin/env bash
# ============================================================
# Rhapsode — Podman run script (no compose required)
# ============================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Own image, container and port, so this fork runs next to ai-story-maker (its upstream)
# without replacing it. Keep in step with frontend.json.
IMAGE="localhost/narrative_engine:latest"
CONTAINER="narrative_engine"
NETWORK="ai-net"
PORT="7866"

# ---- Parse flags -------------------------------------------
REBUILD=0
BUILD_ONLY=0
IMPORT=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --rebuild|-r) REBUILD=1; shift ;;
    --build-only) BUILD_ONLY=1; REBUILD=1; shift ;;   # build the image, start nothing (stack frontend add|update)
    --import-campaigns) IMPORT=1; shift ;;
    --port|-p)    PORT="$2"; shift 2 ;;
    --help|-h)
      echo "Usage: $0 [--rebuild] [--build-only] [--port PORT] [--import-campaigns]"
      echo "  --rebuild   Force a fresh image build"
      echo "  --port PORT Host port to expose (default: 7866)"
      echo "  --import-campaigns  Copy campaigns from data/campaign into the database, once, then start"
      exit 0 ;;
    *) echo "Unknown flag: $1"; exit 1 ;;
  esac
done

# ---- The database (campaigns are in PostgreSQL) -------------
DB_ENV="${AI_ECOSYSTEM:-$SCRIPT_DIR/..}/postgres/clients/narrative_engine.env"
if [[ "$BUILD_ONLY" -eq 0 && ! -f "$DB_ENV" ]]; then
  echo "narrative_engine needs its database login ($DB_ENV). Run:"
  echo "    stack install postgres && stack db add narrative_engine --in jotunheim"
  exit 1
fi

# ---- Build image if missing or rebuild requested -----------
if [[ "$REBUILD" -eq 1 ]] || ! podman image exists "$IMAGE"; then
  echo "==> Building image $IMAGE …"
  # Muninn (the memory package shared with Pantheon) from the sibling checkout when there is
  # one, so a change there is in the next rebuild; otherwise the Containerfile's pinned commit.
  MUNINN_CTX=()
  if [[ -f "$SCRIPT_DIR/../muninn/pyproject.toml" ]]; then
    echo "==> Muninn from the local checkout $(cd "$SCRIPT_DIR/../muninn" && pwd)"
    MUNINN_CTX=(--build-context "muninn-src=$SCRIPT_DIR/../muninn")
  fi
  # bifrost (the auth package's token verifier, S-9) the same way.
  if [[ -f "$SCRIPT_DIR/../bifrost/pyproject.toml" ]]; then
    echo "==> bifrost from the local checkout $(cd "$SCRIPT_DIR/../bifrost" && pwd)"
    MUNINN_CTX+=(--build-context "bifrost-src=$SCRIPT_DIR/../bifrost")
  fi
  podman build --format docker "${MUNINN_CTX[@]}" -t "$IMAGE" -f "$SCRIPT_DIR/Containerfile" "$SCRIPT_DIR"
fi

[[ "$BUILD_ONLY" -eq 1 ]] && { echo "==> Built $IMAGE"; exit 0; }

# ---- Campaigns an older container kept inside itself --------
# data/campaign was not mounted before, so removing that container would delete them. Only
# podman saying the folder isn't there means "none"; any other failure stops here.
CAMPAIGN="$SCRIPT_DIR/data/campaign"
if podman container exists "$CONTAINER" &&
   ! podman inspect -f '{{range .Mounts}}{{println .Destination}}{{end}}' "$CONTAINER" | grep -x /app/data/campaign >/dev/null; then
  podman stop "$CONTAINER" >/dev/null             # nothing is written while they are copied
  mkdir -p "$SCRIPT_DIR/data"
  SAVED="$(mktemp -d "$SCRIPT_DIR/data/campaign-rescue-XXXXXX")"
  if ERR="$(podman cp "$CONTAINER:/app/data/campaign" "$SAVED/" 2>&1)"; then
    if [[ -e "$CAMPAIGN" ]]; then
      echo "The old container's campaigns are saved in $SAVED/campaign, but $CAMPAIGN exists too."
      echo "Merge them by hand, then:  podman rm $CONTAINER  and run this again. The container is stopped, not removed."
      exit 1
    fi
    mv "$SAVED/campaign" "$CAMPAIGN"
    echo "==> Saved the old container's campaigns to $CAMPAIGN"
  elif [[ "$ERR" != *"could not be found"* ]]; then
    echo "Could not copy campaigns out of $CONTAINER, so it is stopped but not removed: $ERR"
    exit 1
  fi
  rmdir "$SAVED"
fi

# ---- Ensure host data dirs exist ---------------------------
mkdir -p "$SCRIPT_DIR/data/sessions" "$SCRIPT_DIR/data/scenarios" "$SCRIPT_DIR/data/characters" \
         "$SCRIPT_DIR/data/rhapsode" "$CAMPAIGN"

# ---- Pantheon library (read-only, one user) ------------------
# Rhapsode can import Pantheon's companions, personas and presets (services/pantheon.py).
# Only one Pantheon user's characters/, personas/ and presets/ are mounted, read-only —
# never Pantheon's auth data or other users' libraries. Pick the user in pantheon.env
# (git-ignored): PANTHEON_USER=<username>, or PANTHEON_USER=none to turn the import off.
# Unset and Pantheon has exactly one user → that one.
[[ -f "$SCRIPT_DIR/pantheon.env" ]] && source "$SCRIPT_DIR/pantheon.env"
PANTHEON_DATA="${PANTHEON_DATA:-$SCRIPT_DIR/../npc_maker/data}"
PANTHEON_ARGS=()
if [[ "${PANTHEON_USER:-}" != "none" && -d "$PANTHEON_DATA/u" ]]; then
  PANTHEON_UID="$(python3 - "$PANTHEON_DATA" "${PANTHEON_USER:-}" <<'PY' || true
import json, pathlib, sys
data, want = pathlib.Path(sys.argv[1]), sys.argv[2].strip().lower()
if want:
    for f in (data / "auth" / "users").glob("*.json"):
        try:
            u = json.loads(f.read_text())
        except Exception:
            continue
        if str(u.get("username", "")).lower() == want:
            print(u["id"]); break
    else:
        print(f"Pantheon user '{sys.argv[2]}' not found", file=sys.stderr)
else:
    dirs = [d.name for d in (data / "u").iterdir() if d.is_dir()]
    if len(dirs) == 1:
        print(dirs[0])
    elif dirs:
        print("Several Pantheon users: set PANTHEON_USER in pantheon.env", file=sys.stderr)
PY
)"
  if [[ "$PANTHEON_UID" =~ ^[A-Za-z0-9-]+$ && -d "$PANTHEON_DATA/u/$PANTHEON_UID" ]]; then
    for sub in characters personas presets; do
      [[ -d "$PANTHEON_DATA/u/$PANTHEON_UID/$sub" ]] &&
        PANTHEON_ARGS+=(-v "$PANTHEON_DATA/u/$PANTHEON_UID/$sub:/app/data/pantheon/$sub:ro,z")
    done
    echo "==> Pantheon library: mounted read-only (${PANTHEON_USER:-the only user})"
  else
    echo "==> Pantheon library: not mounted"
  fi
fi

# ---- Determine network & text service (Oracle) URL ---------
if podman network exists "$NETWORK"; then
  NET_ARG="--network=$NETWORK"
  KOBOLD_URL="http://oracle:5001"
  echo "==> Joining network: $NETWORK (Oracle reachable by container name)"
else
  # Fallback: host networking — localhost:5001 works directly
  NET_ARG="--network=host"
  KOBOLD_URL="http://localhost:5001"
  echo "==> Network '$NETWORK' not found; falling back to host networking"
fi

# ---- Fortuna (chat emotion, intimacy and guard reads; WHIMSY_CHAT_PLAN.md D-7) ----
# ai-stack's fortuna-local, when it is on the same network; else off, and chats ask KoboldCPP.
FORTUNA_URL=""
if [[ "$NET_ARG" == "--network=$NETWORK" ]] && podman container exists fortuna-local &&
   podman inspect fortuna-local --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}' |
     grep -qw "$NETWORK"; then
  FORTUNA_URL="http://fortuna-local:8009"
  echo "==> Fortuna: $FORTUNA_URL (chats fall back to KoboldCPP when it can't answer)"
else
  echo "==> Fortuna: off (no fortuna-local on $NETWORK); chats ask KoboldCPP"
fi

# ---- Old campaign files ---------------------------------------
# Campaigns were files before. The server refuses to start until they are imported, so say it here, while
# the old container is still there. A database that can't be reached is not a reason to stop.
files_to_db() { podman run --rm $NET_ARG --env-file "$DB_ENV" -v "$CAMPAIGN:/app/data/campaign:ro,z" "$IMAGE" python3 -m campaign.importfiles "$@"; }
if [[ "$IMPORT" -eq 1 ]]; then
  podman container exists "$CONTAINER" && podman stop "$CONTAINER" >/dev/null     # nothing is written meanwhile
  files_to_db
elif [[ -d "$CAMPAIGN/projects" ]]; then
  RC=0; files_to_db --check || RC=$?
  if [[ "$RC" -eq 3 ]]; then
    echo "Copy them into the database first (the files are kept):  $0 --import-campaigns"
    exit 1
  fi
fi

# ---- Stop and remove any existing container ----------------
if podman container exists "$CONTAINER"; then
  echo "==> Removing existing container $CONTAINER …"
  podman rm -f "$CONTAINER"
fi

# ---- The Halo's content hub (npc_maker writes to it; read-only here) ----
# The hub anchors to the eco root — the checkout's parent — not to $HOME: the
# dashboard starts frontends from a context whose HOME is not the host user's.
ECO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
HUB_DIR="${HUB_DIR:-$ECO_DIR/hub}"
mkdir -p "$HUB_DIR"
[[ -n "${HUB_SOURCES:-}" ]] || HUB_SOURCES='[{"name": "Halo", "path": "/hub"}]'

# ---- Run ---------------------------------------------------
echo "==> Starting $CONTAINER on port $PORT …"
podman run -d \
  --name "$CONTAINER" \
  --restart unless-stopped \
  $NET_ARG \
  -p "${PORT}:7860" \
  -e "KOBOLD_URL=${KOBOLD_URL}" \
  -e "FORTUNA_URL=${FORTUNA_URL}" \
  --env-file "$DB_ENV" \
  -e "HUB_SOURCES=$HUB_SOURCES" \
  -v "$HUB_DIR:/hub:ro,z" \
  -v "$SCRIPT_DIR/data/sessions:/app/data/sessions:z" \
  -v "$SCRIPT_DIR/data/scenarios:/app/data/scenarios:z" \
  -v "$SCRIPT_DIR/data/characters:/app/data/characters:z" \
  -v "$SCRIPT_DIR/data/rhapsode:/app/data/rhapsode:z" \
  -v "$SCRIPT_DIR/data/campaign:/app/data/campaign:z" \
  "${PANTHEON_ARGS[@]}" \
  "$IMAGE"

echo ""
echo "✓  Rhapsode is running."
echo "   Open: http://localhost:${PORT}"
echo "   Logs: podman logs -f $CONTAINER"
echo "   Stop: podman stop $CONTAINER"
