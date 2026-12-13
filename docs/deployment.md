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

- `/opt/gateway/zankode.env` — `BOT_TOKEN`, `ADMIN_USER_ID`, `DATABASE_URL`,
  `XUI_*`. Bind-mounted read-only; never committed.
- The image is public on GHCR, so the node pulls it without registry auth.

## Verifying a release

```bash
docker service inspect zankode-9wtaeg_bot --format '{{.Spec.TaskTemplate.ContainerSpec.Image}}'
docker pull -q ghcr.io/hesamimany/zankode-telegram-vpn-bot:latest
docker image inspect --format '{{index .RepoDigests 0}}' ghcr.io/hesamimany/zankode-telegram-vpn-bot:latest
```

The two digests must match, exactly one `bot` container must be running (two
pollers on one bot token conflict), and the logs must show
`Bot started @<username>` with no tracebacks.
