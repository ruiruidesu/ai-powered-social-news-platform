# Deploy the desk to AWS with Docker

This guide puts the cloud part of Social News Desk on one AWS server, reachable at your own domain over HTTPS, behind the editor login. Back to the [README](../README.md).

**What runs in the cloud:** PostgreSQL, the API, the editor UI, the orchestrator, the writer (verification, assets, scripts) and, when you switch it on, the collector. They keep working while your computer is off.

**What does not, yet:** the studio (filling Dreamina and publishing to X in your own Edge) and the "Open in Edge" / "Capture in Edge" buttons. They need your browser, so they stay on your computer, and connecting them to the cloud desk is the next step of the project. Until then a story in the cloud desk stops at the video step; keep using the desktop setup for stories you want to publish.

```mermaid
flowchart LR
  you[Your browser] -- HTTPS --> caddy
  subgraph EC2["AWS EC2 server (docker compose)"]
    caddy[Caddy<br/>HTTPS + routing] -- /api/* --> api[API]
    caddy -- everything else --> web[Editor UI]
    api --> db[(PostgreSQL)]
    orch[orchestrator] --> db
    writer[writer] --> db
    collector[collector<br/>optional] --> db
  end
  ghcr[GitHub Container Registry] -. docker compose pull .-> EC2
  actions[GitHub Actions] -- builds and tests images --> ghcr
```

## What it costs

Prices as of December 2026, US West (Oregon); check the AWS pages before you start.

| Item | Price | Per month |
|---|---|---|
| EC2 `t3.medium` (2 vCPU, 4 GiB) | about $0.042 per hour | about $30 |
| Public IPv4 address (the Elastic IP) | $0.005 per hour | about $3.65 |
| 30 GiB disk (gp3) | | a few dollars |
| A domain name | yearly, from your registrar | |

New AWS accounts get $100 in credits (up to $200), and the Free plan runs for 6 months or until the credits are used up. A stopped server costs nothing for compute, but the disk and the Elastic IP are still charged.

Gemini and X API usage is billed by Google and X as before, not by AWS.

## 1. Before AWS: the images on GitHub

Every push to `main` runs **GitHub Actions** (`.github/workflows/ci.yml`): the Python tests against PostgreSQL, the frontend build, then both Docker images built and the whole stack started and checked end to end. On `main` the images are published to GitHub Container Registry:

- `ghcr.io/<your GitHub name>/newsdesk-backend`
- `ghcr.io/<your GitHub name>/newsdesk-web`

1. Open your repository on GitHub, then **Actions**, and wait for the latest run on `main` to turn green.
2. Make the two packages public so the server can download them without a password. They hold only code that is already public; your keys never go into an image. For each package: your GitHub profile, then **Packages**, the package, **Package settings**, **Change visibility**, **Public**.

## 2. AWS account

1. Sign up at [aws.amazon.com](https://aws.amazon.com/). Pick the **Free plan**.
2. Secure the root user: top right menu, **Security credentials**, **Assign MFA device** (an authenticator app on your phone).
3. Set a spending alarm: search **Budgets**, **Create budget**, **Use a template**, **Monthly cost budget**, amount `$20`, your email. You get an email at 85% and 100%.
4. Top right, choose the region **US West (Oregon) us-west-2** (close to Seattle). Everything below happens in this region.

## 3. Launch the server

Search **EC2**, then **Launch instance**:

| Setting | Value |
|---|---|
| Name | `newsdesk` |
| Image | **Ubuntu Server 24.04 LTS**, 64-bit (x86) |
| Instance type | **t3.medium** |
| Key pair | **Create new key pair**, name `newsdesk`, type ED25519, format `.pem`. The file downloads once: move it to `C:\Users\<you>\.ssh\newsdesk.pem` |
| Network settings | **Create security group**: allow SSH from **My IP**; tick **Allow HTTPS traffic from the internet** and **Allow HTTP traffic from the internet** |
| Storage | **30 GiB**, gp3 |

Click **Launch instance**.

Port 80 must be open even though the desk uses HTTPS: Caddy uses it to get the certificate. SSH (port 22) is open only to your current IP; if your home IP changes, edit the rule under **Security groups**.

## 4. A fixed IP address

Without this the address changes every time the server stops.

1. **EC2**, left menu **Elastic IPs**, **Allocate Elastic IP address**, **Allocate**.
2. Select it, **Actions**, **Associate Elastic IP address**, instance `newsdesk`, **Associate**.
3. Note the address, for example `54.12.34.56`.

## 5. Point your domain at the server

At the company where you bought the domain (Route 53, Cloudflare, Namecheap…), add a DNS record:

| Type | Name | Value |
|---|---|---|
| A | `desk` (gives `desk.yourdomain.com`) | the Elastic IP |

If you use Cloudflare, set the record to **DNS only** (grey cloud) so Caddy can get its certificate.

Check from PowerShell after a few minutes: `nslookup desk.yourdomain.com` should print the Elastic IP.

## 6. Connect to the server

In PowerShell on your computer. The first command makes the key file private, which SSH requires on Windows:

```powershell
icacls "$HOME\.ssh\newsdesk.pem" /inheritance:r /grant:r "$($env:USERNAME):(R)"
ssh -i "$HOME\.ssh\newsdesk.pem" ubuntu@54.12.34.56
```

Answer `yes` to the fingerprint question the first time. You are now in a Linux shell on the server; everything below runs there.

## 7. Install Docker

```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker ubuntu
exit
```

Connect again (the `ssh` line from step 6) so the group change applies, then check: `docker run --rm hello-world`.

Add 2 GiB of swap as a safety margin for memory spikes:

```bash
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
```

## 8. Get the project and write its settings

```bash
git clone https://github.com/<your GitHub name>/ai-powered-social-news-platform.git newsdesk
cd newsdesk
cp deploy/.env.example .env
chmod 600 .env
```

Make five random passwords, one per line:

```bash
for i in 1 2 3 4 5; do openssl rand -hex 24; done
```

Make the editor login (it asks for your new password twice and prints two lines):

```bash
docker run --rm -it ghcr.io/<your GitHub name>/newsdesk-backend python -m ai_power_social_news_platform.api.auth hash-password
```

Now edit `.env` with `nano .env` (arrow keys to move, Ctrl+O then Enter to save, Ctrl+X to quit):

- `DOMAIN`: `desk.yourdomain.com`
- `POSTGRES_PASSWORD` and the four `DB_PASSWORD_*` lines: the five random values
- `NEWSDESK_PASSWORD_HASH` and `NEWSDESK_SESSION_SECRET`: the two printed lines
- `GEMINI_API_KEY`, `GEMINI_MODEL`, `X_BEARER_TOKEN`: as on your computer
- `GITHUB_OWNER`: your GitHub name

## 9. Start the desk

```bash
docker compose pull
docker compose up -d
docker compose ps
```

The first start takes a minute: `setup` creates the database, applies the migrations and the service logins, then exits; the other services start after it. Follow along with `docker compose logs -f setup api`.

Open `https://desk.yourdomain.com` and log in. The first visit may take a few seconds while Caddy gets the certificate.

The collector is off until you start it, because it spends X API money:

```bash
docker compose --profile collector up -d
```

## Everyday tasks

| Task | Command (in `~/newsdesk` on the server) |
|---|---|
| See what runs | `docker compose ps` |
| Logs of one service | `docker compose logs -f --tail 100 writer` |
| Update to the latest `main` | `git pull && docker compose pull && docker compose up -d` |
| Change a setting | edit `.env`, then `docker compose up -d` |
| New editor password | run the `hash-password` command again, replace both lines, `docker compose up -d` |
| Stop the collector | `docker compose stop collector` |
| Back up the database | `docker compose exec -T db pg_dump -U postgres newsdesk \| gzip > newsdesk-$(date +%F).sql.gz` |

Automatic backups: in **EC2**, **Lifecycle Manager**, create a policy that snapshots the server's volume every day and keeps the last 7. Restoring a snapshot brings back the database, the assets and the certificates together.

To pause spending, stop the instance in the EC2 console (the disk and the Elastic IP are still charged). To end it all: terminate the instance, release the Elastic IP, delete the snapshots.

## Troubleshooting

| You see | Likely cause |
|---|---|
| The browser can't reach the site | DNS not pointing at the Elastic IP yet, or ports 80/443 missing from the security group |
| Certificate error | Caddy couldn't get a certificate: check `docker compose logs caddy`; port 80 must be open and the domain must resolve to the server |
| 502 Bad Gateway | The API or the UI is not up: `docker compose ps`, then the logs of the one that is not `running` |
| `Set … in .env` when running compose | A required line in `.env` is empty |
| The login page says too many wrong passwords | Wait 15 minutes; restarting the API also clears it |
| `setup` exited with an error | `docker compose logs setup`; a common cause is a password with characters other than letters and digits |
| The server is slow or a service restarts | Memory: `free -h`; a `t3.large` (8 GiB) gives more room |
