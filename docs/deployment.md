# Deployment topology

Two independent Dokploy stacks run on the same Swarm node and share the
`dokploy-network` overlay. They release on their own schedules.

| Dokploy service | Repo | Stack (`appName`) | What it runs |
|---|---|---|---|
| `gateway-edge` | `hesamimany/happypaste-gateway` (private) | `compose-index-redundant-hard-drive-adxkg1` | `xui`, `edge`, `decoy` |
| `zankode` | `hesamimany/zankode-telegram-vpn-bot` (this repo) | `zankode-9wtaeg` | `bot` |

Dokploy appends a random suffix to every `appName` and it cannot be changed
after creation, so the stack names carry one. Service names inside a stack stay
short and readable (`zankode-9wtaeg_bot`).

## What a push does

`main` → `publish-image.yml` builds and pushes
`ghcr.io/hesamimany/zankode-telegram-vpn-bot:latest` → `deploy.yml` waits for
that build to finish for the same commit → `deploy.yml` POSTs the stack's
Dokploy webhook → Dokploy runs `docker stack deploy --prune
--with-registry-auth`, which resolves `:latest` to the freshly published digest
and restarts only the `bot` service.

The ordering step is required: the webhook resolves `:latest` when it fires, so
firing it before the image exists would redeploy the previous build.

The panel is at `https://platform.up3.ir`; the compose webhook token lives in the
Dokploy panel and in this repo's `DOKPLOY_COMPOSE_WEBHOOK_URL` secret.

## Host requirements

- `/opt/gateway/zankode.env` — the **only** env source for this stack.
  Bind-mounted read-only at `/run/secrets/zankode.env`; never committed.
  The container command sources it (`set -a; . /run/secrets/zankode.env; set +a`).

  Required: `BOT_TOKEN`, `ADMIN_USER_ID`, `DB_FILE` (or `DB_BACKEND=postgres`
  plus `DB_DSN`), `XUI_*`.

  **Dokploy's panel environment variables do not reach this container.** The
  compose file has no `environment:` or `env_file:` block — adding a variable in
  the panel is silently ignored. Edit the host file and restart the service.

  > The code reads `DB_FILE` / `DB_BACKEND` / `DB_DSN`. It does **not** read
  > `DATABASE_URL`; an entry by that name in the host file does nothing.

- The image is public on GHCR, so the node pulls it without registry auth.

## Crypto payments in production

Append these to `/opt/gateway/zankode.env`, then restart the service:

```
PAYMENTS_NETWORK=mainnet
PAYMENTS_TRON_XPUB=xpub6...
PAYMENTS_EVM_XPUB_BSC=xpub6...
PAYMENTS_TRONGRID_API_KEY=...
PAYMENTS_TRONSCAN_API_KEY=...
PAYMENTS_DB_URL=sqlite:////data/payments.db
```

`PAYMENTS_DB_URL` is not optional in the container. Left to its default it is
derived from `DB_FILE`; if that is unset the invoice database lands in `/app`,
outside the `zankode-data:/data` volume, and every redeploy deletes the invoices
while orders still point at them — settlement stops silently and a new invoice
can re-lease an address that already holds money. The bot logs an error at
startup if it detects this.

```bash
# append, keeping a backup and staying idempotent
sudo cp /opt/gateway/zankode.env /opt/gateway/zankode.env.bak
sudo sed -i '/^PAYMENTS_/d' /opt/gateway/zankode.env
sudo sh -c 'cat >> /opt/gateway/zankode.env' <<'EOF'
PAYMENTS_NETWORK=mainnet
...
EOF

docker stack services zankode-9wtaeg          # confirm the service name
docker service update --force zankode-9wtaeg_bot   # re-reads the file
```

Verify: `docker service logs --tail 50 zankode-9wtaeg_bot` should show no
`crypto payments:` error line, and the panel's **💠 پرداخت با ارز دیجیتال**
screen should list each chain as `فعال ✅` once it is toggled on.

## Verifying a release

```bash
docker service inspect zankode-9wtaeg_bot --format '{{.Spec.TaskTemplate.ContainerSpec.Image}}'
docker pull -q ghcr.io/hesamimany/zankode-telegram-vpn-bot:latest
docker image inspect --format '{{index .RepoDigests 0}}' ghcr.io/hesamimany/zankode-telegram-vpn-bot:latest
```

The two digests must match, exactly one `bot` container must be running (two
pollers on one bot token conflict), and the logs must show
`Bot started @<username>` with no tracebacks.
