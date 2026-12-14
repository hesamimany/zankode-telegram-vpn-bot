#!/bin/sh
# Append the crypto-payment variables to the production env file, idempotently.
#
# Run this ON THE SWARM NODE (where /opt/gateway/zankode.env lives), as root:
#     sudo sh install-payments-env.sh /tmp/zankode-payments.env
#
# Why a script instead of pasting: the file is the only env source for the
# container (it is bind-mounted at /run/secrets/zankode.env and sourced by the
# container command), so a typo here is a silent no-op at runtime.
set -eu

SRC="${1:-}"
ENV_FILE="${ENV_FILE:-/opt/gateway/zankode.env}"
SERVICE="${SERVICE:-zankode-9wtaeg_bot}"
SKIP_RESTART="${SKIP_RESTART:-0}"

if [ -z "$SRC" ] || [ ! -f "$SRC" ]; then
    echo "usage: sudo sh $0 /path/to/zankode-payments.env" >&2
    exit 2
fi
if [ ! -f "$ENV_FILE" ]; then
    echo "refusing: $ENV_FILE not found (wrong host?)" >&2
    exit 2
fi

# Refuse to install a block that is missing a required key: a half-applied set
# would leave crypto enabled in the panel but unable to derive addresses.
for key in PAYMENTS_NETWORK PAYMENTS_TRON_XPUB PAYMENTS_DB_URL; do
    grep -q "^$key=" "$SRC" || { echo "refusing: $SRC has no $key" >&2; exit 2; }
done

cp "$ENV_FILE" "$ENV_FILE.bak.$(date +%Y%m%d%H%M%S)"
echo "backup written"

# Idempotent: drop any previous PAYMENTS_* lines, then append the new block.
sed -i '/^PAYMENTS_/d' "$ENV_FILE"
grep -v '^#' "$SRC" | grep . >> "$ENV_FILE"
chmod 600 "$ENV_FILE"

echo "installed keys (values hidden):"
grep -o '^PAYMENTS_[A-Z_]*' "$ENV_FILE" | sed 's/^/  /'

echo
if [ "$SKIP_RESTART" = "1" ]; then
    echo "SKIP_RESTART=1: not restarting $SERVICE"
    exit 0
fi
echo "restarting $SERVICE so the container re-reads the file..."
docker service update --force "$SERVICE" >/dev/null
echo "done. verify with:"
echo "  docker service logs --tail 50 $SERVICE | grep -i 'crypto payments' || echo 'no persistence error'"
