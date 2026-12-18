# Deploying the Dynamis demo

The released API image packages the approved inference wheel and checkpoint. Deployment hosts need Docker
Engine, Docker Compose, and pull access to the approved GHCR images. The training data and
workflow are maintained in [Dynamis models](https://github.com/ZXBBT/dynamis-models).

- [Cloud server](#cloud-server): a new Linux machine with a public IP.
- [Home PC](#home-pc): behind a router, through a tunnel or port forwarding.

---

# Cloud server

The tested baseline is Ubuntu 24.04 LTS x86-64, 2 vCPUs, 4 GB RAM and 20 GB disk,
with outbound internet for image pulls. Smaller hosts and ARM64 need separate validation.
The first pull downloads the API and Web images. All application dependencies are in those images.
See the [clean Ubuntu VM verification](../README.md#clean-ubuntu-self-host-verification) for
the local staging-deployment and restart-recovery results.

## 1. Install Docker on a fresh Ubuntu host

Use Docker's official [Ubuntu apt repository](https://docs.docker.com/engine/install/ubuntu/).
If Docker Engine and Compose are already available, proceed to step 2.

```bash
sudo apt-get update
sudo apt-get install -y ca-certificates curl
sudo install -d -m 0755 /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
sudo tee /etc/apt/sources.list.d/docker.sources >/dev/null <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: $(. /etc/os-release; echo "$VERSION_CODENAME")
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
sudo systemctl enable --now docker
sudo docker version
sudo docker compose version
```

The commands below use `sudo` consistently. If you have deliberately granted your user
access to Docker, omit `sudo` throughout. Docker credentials are tied to the account running
the Docker CLI, so sign in using the same convention you use for Compose.

## 2. Download the deployment files and select the release

Open **Release Dynamis images** in the [private models repository](https://github.com/ZXBBT/dynamis-models/actions).
Choose a successful, approved release run. Its summary contains the full application commit,
the model version and both image references. Use the numeric run ID from its URL as the release
directory name. Keep the API and Web digests from the same run.
Initialize a release directory once. If retrying the deployment, keep its existing `.env`
so any ingress settings are preserved.

```bash
read -r -p "Release run ID: " release_id
read -r -p "Application commit SHA: " app_commit
read -r -p "Full DYNAMIS_API_IMAGE reference: " api_image
read -r -p "Full DYNAMIS_WEB_IMAGE reference: " web_image
mkdir -p "$HOME/dynamis/releases/$release_id"
cd "$HOME/dynamis/releases/$release_id"
base="https://raw.githubusercontent.com/ZXBBT/Auto-Tuning-Tool/$app_commit"
for file in compose.yaml compose.cloud.yaml .env.example; do
  curl -fsSL "$base/$file" -o "$file"
done
cp .env.example .env
sed -i "s|^DYNAMIS_API_IMAGE=.*|DYNAMIS_API_IMAGE=$api_image|; s|^DYNAMIS_WEB_IMAGE=.*|DYNAMIS_WEB_IMAGE=$web_image|" .env
chmod 600 .env
```

Both values use the full registry digest format, for example:

```dotenv
DYNAMIS_API_IMAGE=ghcr.io/<owner>/<api-package>@sha256:<api-digest>
DYNAMIS_WEB_IMAGE=ghcr.io/<owner>/<web-package>@sha256:<web-digest>
```

For private GHCR packages, use a GitHub account with package access and a
[personal access token (classic) with read:packages](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry).
Create the token under GitHub Settings → Developer settings → Personal access tokens → Tokens (classic).
Select only `read:packages` for deployment. Enter the token at the hidden prompt; the deployment
env file only needs image references. For public packages, proceed directly to Compose validation and pull.

```bash
read -r -p "GitHub username: " gh_user
read -r -s -p "GHCR read token: " gh_token; printf '\n'
printf '%s' "$gh_token" | sudo docker login ghcr.io -u "$gh_user" --password-stdin
unset gh_token
```

```bash
sudo docker compose -p dynamis config -q
sudo docker compose -p dynamis pull
```

## 3. Start it

From the same release directory, choose one mode. Use project name `dynamis` for each
update and rollback so the existing Caddy data volumes are reused.

**Private** (local access via loopback):

```bash
sudo docker compose -p dynamis up -d --wait
```

Use `ssh -L 8080:127.0.0.1:8080 user@server` from your PC, then visit http://localhost:8080.

**Public HTTP on the server IP.** Allow TCP 80 in the provider's firewall:

```bash
sudo docker compose -p dynamis -f compose.yaml -f compose.cloud.yaml up -d --wait
```

**Public HTTPS on a domain.** Create an A record pointing directly at the server IP and
allow TCP 80 and TCP 443 (UDP 443 is optional for HTTP/3). Set the existing domain key once:

```bash
read -r -p "DNS hostname: " domain
sed -i "s|^DOMAIN_DIRECT=.*|DOMAIN_DIRECT=$domain|" .env
sudo docker compose -p dynamis -f compose.yaml -f compose.cloud.yaml up -d --wait
```

Caddy obtains and renews the TLS certificate. The optional `ACME_EMAIL` key in `.env`
can be set to your contact address.

## 4. Verify and troubleshoot

```bash
sudo docker compose -p dynamis ps
curl -fsS http://127.0.0.1:8080/api/health
sudo docker compose -p dynamis logs --tail 100 api web
```

Expect an API status of `healthy`, a running Web service and a JSON response with
`"status":"ok"` and `"model_loaded":true`. For cloud HTTP also check the server IP, and
for HTTPS use `curl -fsS "https://$domain/api/health"`. For a custom loopback port use its
`DYNAMIS_HTTP_PORT` value.

If the API is unhealthy, `up --wait` reports failure; the frontend remains available. Review
the API and Web logs, confirm the digests are the approved pair, and check disk and memory with
`df -h` and `sudo docker stats --no-stream`. Roll back if health does not recover.
Docker is enabled at boot and services use `restart: unless-stopped`.

## 5. Update or roll back

For each new approved run, repeat step 2 in its new release directory and pull its image pair
before updating. Preserve the previous release directory and its `.env`, and choose the same
ingress mode and project name when starting the new release. Stop using the application before
updating because active jobs live in API process memory.

To roll back, enter the previous release directory, then run the same pull/start sequence as before:

```bash
read -r -p "Previous release run ID: " previous_id
cd "$HOME/dynamis/releases/$previous_id"
sudo docker compose -p dynamis pull
sudo docker compose -p dynamis up -d --wait
curl -fsS http://127.0.0.1:8080/api/health
```

If using public HTTP/HTTPS, include `-f compose.yaml -f compose.cloud.yaml` in both Compose
commands. Keep the previous published digests accessible and retain the named Caddy volumes.

## Moving the demo from the home PC

- **Don't copy the home `.env`.** Prepare the cloud release's image references as in step 2.
  Transfer only an ingress credential you have deliberately approved for that server.
- **Same direct domain:** stop the home DDNS updater *before* changing the A record, or it
  sets the record back to the home IP within 5 minutes. At home, remove the `COMPOSE_FILE`
  line from `.env` and run `docker compose up -d --remove-orphans`.
- **Same tunnel:** stop `cloudflared` at home *before* starting it on the server. With two
  connectors Cloudflare splits requests between the machines, and optimizer jobs live in one
  machine's memory. On the server, set `TUNNEL_TOKEN` and `COMPOSE_PROFILES=tunnel` in `.env`.
- **Firewall:** ports published by Docker bypass `ufw`, so filter in the provider's firewall.

---

# Home PC

The stack runs in Docker Desktop (WSL2 backend) on a Windows PC. There are two independent
ingress paths into the same containers:

```
                       ┌──────────── home PC · docker compose ─────────────┐
 A  browser ─HTTPS─▶ Cloudflare edge ◀─outbound tunnel─ cloudflared ─┐      │
                       │                                            ▼      │
 B  browser ─HTTPS─▶ router :443 ─NAT/port-forward──────────────▶ Caddy ─/api─▶ FastAPI
                       │                                            │      │
                       │                                   static React app │
                       └───────────────────────────────────────────────────┘
```

| | A: Cloudflare Tunnel | B: direct (port forward) |
|---|---|---|
| Who opens the connection | the PC, **outbound** to Cloudflare | the visitor, **inbound** through the router |
| Router changes | none | port forward 80/443 → PC |
| Works behind CGNAT | yes | no (needs a real public IPv4) |
| Home IP visible | no | yes (it's the A record) |
| TLS terminated at | Cloudflare edge | Caddy on the PC (Let's Encrypt) |
| DNS record | proxied CNAME → `<tunnel-id>.cfargotunnel.com` | grey-cloud A record → home IP, kept current by DDNS |
| Use it for | the live demo (most reliable) | showing the full networking path |

Below, replace `example.com` with your domain. The examples use `tuner.example.com` for
path A and `direct.example.com` for path B.
Run Compose commands from WSL, where the colon-separated `COMPOSE_FILE` examples apply.

---

## 0. Local stack (no domain needed)

Prepare `.env` with the approved API and Web digests and authenticate Docker to GHCR
as in the cloud release guide. Use your existing project and keep the Caddy volumes.
The home deployment also needs `compose.direct.yaml` from the matching application commit.

```bash
docker compose pull
docker compose up -d --wait    # use the approved images from .env
# -> http://localhost:8080   (API docs at http://localhost:8080/api/docs)
docker compose ps            # api should be "healthy"
docker compose logs -f api   # follow logs
```

## 1. Domain on Cloudflare

Buy the domain through **Cloudflare Registrar**. The zone then already lives on
Cloudflare's DNS. If you bought it elsewhere, add the site to Cloudflare and change the
registrar's nameservers to the two Cloudflare gives you, then wait for "Active".

## 2. Path A: Cloudflare Tunnel

1. Cloudflare dashboard → **Zero Trust** (first visit: pick a team name and the Free plan) →
   **Networks → Tunnels** → **Create a tunnel** → type **Cloudflared**, name `dynamis`.
2. On the "install connector" step, pick **Docker** and copy only the long token after
   `--token` (it starts with `eyJ`). Don't run the command they show: `compose.yaml` already
   has a pinned `cloudflared` service on the same network as Caddy. Put the token in `.env`,
   and enable the profile so plain `docker compose up -d` starts the connector:
   ```
   TUNNEL_TOKEN=eyJh...
   COMPOSE_PROFILES=tunnel
   ```
3. Start the connector **now**. The wizard won't let you continue until it sees the connector online:
   ```bash
   docker compose up -d
   docker compose logs cloudflared | grep "Registered tunnel connection"   # expect 4, across 2 data centers
   ```
4. **Add route → Published application** (older UI: "Public hostname"). Don't pick private
   network or private hostname. Use subdomain `tuner`, domain `example.com`, empty path,
   service URL **`http://web:8080`**. `web` is Caddy's name on the Compose network, and it's
   plain HTTP because TLS ends at Cloudflare's edge. `https://` here would cause a 502.
   Cloudflare pushes the route to the running connector, so no restart is needed. It also
   creates a **proxied (orange) CNAME** `tuner → <tunnel-id>.cfargotunnel.com`, which must stay orange.
5. Check it:
   ```bash
   docker compose logs cloudflared | grep "Updated to new configuration"
   dig +short tuner.example.com        # Cloudflare anycast IPs, not your home IP
   curl -sI https://tuner.example.com | grep -iE "^(HTTP|server|cf-ray)"
   ```
   Then open it on your phone **on mobile data**, so the test really comes from outside your network.

WebSockets (Live CAN) and Server-Sent Events (optimizer progress) work through the tunnel
without extra settings. Cloudflare injects its Web Analytics beacon into proxied HTML, and
the CSP in `deploy/Caddyfile` allows exactly that script. Visits then show up under
Analytics → Web Analytics.

## 3. Path B: direct through the router

Your router's WAN IP matches what whatismyip.com shows, so you are **not** behind CGNAT
and this path is possible.

1. **Give the PC a fixed LAN IP.** In the router, add a DHCP reservation for the PC's
   Ethernet/Wi-Fi MAC address. In PowerShell, `ipconfig` shows the current IPv4.
2. **Port forward** on the router: TCP 80 → PC:80, TCP 443 → PC:443, and UDP 443 → PC:443
   (the UDP rule is optional and enables HTTP/3). Port 80 is only needed for Let's Encrypt's HTTP
   challenge and the redirect to HTTPS.
3. **Windows firewall.** Docker Desktop publishes container ports on the Windows host. When
   you first allowed Docker Desktop through the firewall, Windows usually created a
   **"Docker Desktop Backend"** rule that allows all its ports. Check for it:
   `Get-NetFirewallRule -DisplayName 'Docker Desktop Backend'`. That same rule is why
   `compose.yaml` binds 8080 to 127.0.0.1: anything Docker publishes on 0.0.0.0 is reachable
   from the LAN. Only if that rule is missing, allow the ports (PowerShell **as Administrator**):
   ```powershell
   New-NetFirewallRule -DisplayName "Dynamis HTTP/HTTPS" -Direction Inbound -Protocol TCP -LocalPort 80,443 -Action Allow
   New-NetFirewallRule -DisplayName "Dynamis HTTP/3" -Direction Inbound -Protocol UDP -LocalPort 443 -Action Allow
   ```
4. **DNS + dynamic DNS.** Create a Cloudflare API token (My Profile → API Tokens →
   template "Edit zone DNS", restricted to this zone). Then set up `.env`:
   ```
   DOMAIN_DIRECT=direct.example.com
   ACME_EMAIL=you@example.com
   CF_API_TOKEN=...
   ```
   The `ddns` container creates and updates the `direct` A record with your current public
   IP every 5 minutes, as **DNS only (grey cloud)**. The record must not be proxied, or
   traffic would go through Cloudflare again instead of straight to your router.
   Watch out: a record you add in the dashboard is **proxied by default**. If you created
   one by hand, switch it to DNS only. `dig +short direct.example.com` must print your home
   IP, not Cloudflare's 104.x / 172.67.x addresses.

   Also add `COMPOSE_FILE=compose.yaml:compose.direct.yaml` to `.env`. Plain
   `docker compose ...` commands then include the path B services (`ddns`) without passing
   `-f` twice.
5. Start the configured services. The `COMPOSE_FILE` setting includes the direct overlay and
   `COMPOSE_PROFILES=tunnel` from path A also enables the tunnel when both paths are configured.
   ```bash
   docker compose up -d --wait
   docker compose logs web | grep -iE "certificate obtained|error"
   ```
   Caddy obtains a Let's Encrypt certificate for `direct.example.com` on first start and
   renews it automatically. The certificate is stored in the `caddy_data` volume.
   "certificate obtained successfully" also proves the whole inbound path works: Let's
   Encrypt fetched a challenge file from the internet through your router's port 80.
6. Check from **outside** your network (phone on mobile data). Many routers don't support
   hairpin NAT, so `direct.example.com` may not load from inside your own LAN even when it
   works fine from outside.
   ```bash
   dig +short direct.example.com       # your home public IP
   ```

To switch path B off again, remove the `COMPOSE_FILE` line from `.env`, then run
`docker compose up -d --remove-orphans`. That drops the published 80/443 ports and the DDNS
updater. Then remove the router's port forwards.

## 4. Before a live demo

- Windows **Power & sleep**: never sleep while plugged in. Docker Desktop: **Start when you
  sign in**. Every container has `restart: unless-stopped`.
- Test both URLs from a phone on mobile data the day before.
- Keep a backup: a screen recording of the demo in case the home network fails.

## Security notes

- Only Caddy is reachable from outside. The API container has no published ports.
- Caddy sets HSTS on path B, plus a strict CSP, `X-Frame-Options`, `nosniff` and a
  referrer policy. It limits request bodies to 6 MB (the API also enforces a default 5 MiB upload cap).
- The API validates prediction/optimization parameters against the model domain, checks CSV
  sizes and operating ranges, and rate-limits per client IP and bounds concurrent analysis work.
  On path A the client IP comes from `CF-Connecting-IP`. On path B Caddy strips that header,
  so nobody can forge it to dodge the limiter.
- The API container runs as a non-root user, with memory and CPU limits.
- `.env` holds secrets and is git-ignored. Never commit it.

## Troubleshooting

- **`error getting credentials` on `docker pull` inside WSL.** Docker Desktop's
  credential helper (`credsStore: desktop.exe` in `~/.docker/config.json`) sometimes fails
  from WSL. Use a separate Docker config authenticated to GHCR as the same user running Compose.
- **Optimizer feels slow.** The release container uses CPU inference. Duration depends on host
  performance and the RPM sweep; software-emulated VMs can be substantially slower. Check
  `docker stats`. The API is capped at 2 CPUs' worth of CPU time.
- **Let's Encrypt fails on path B.** Port 80 isn't reaching Caddy (check the forward and the
  firewall), the A record is still proxied (orange cloud), or the ISP blocks port 80.


## Release images with a private model

Release builds use the approved wheel and checkpoint. Public source builds provide the application runtime used by CI.

### Publish a model

Use **Train simulator model** in the private models repository. The job prepares the dataset,
trains and evaluates the checkpoint, builds the inference wheel, and saves artifacts to a draft
Release. After review, publish the Release and approve the pair in the private model lock.

### Build a release in GitHub Actions

Run **Release Dynamis images** in the private [Dynamis models repository](https://github.com/ZXBBT/dynamis-models)
with the full application commit. Its `model.lock.json` selects the approved model release and
SHA-256 values for the checkpoint and inference wheel. The workflow reads both Release attachments
and builds both images on a disposable runner.

Leave **publish** unchecked to test the application commit without using production packages.
Enable **verify_registry** to push to separate private staging packages, pull by digest and test again.
Production publishing requires successful push CI on the specified application commit on `main`.
The workflow records both deployment digests in the run summary after registry pull and smoke tests.
Keep the GHCR packages private because readers of the API image can extract its checkpoint.
The workflow never connects to a deployment host.

For deploying and rolling back the approved digest pair, follow the [cloud server guide](#cloud-server)
above.
