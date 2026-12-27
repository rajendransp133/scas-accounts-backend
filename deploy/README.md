# Deploying SCAS Accounts to a VPS

One `docker compose` stack: Postgres + API + web + Caddy (reverse proxy, HTTPS later).
Sized for a 1 GB VPS (Ubuntu 22.04/24.04 assumed).

## 1. On your PC — push both repos to private GitHub

Create two **private** repos on GitHub (e.g. `scas-backend`, `scas-frontend`), then:

```bash
cd backend
git add -A && git commit -m "Production deploy setup"
git remote add origin git@github.com:YOUR_USER/scas-backend.git
git push -u origin main          # or master — whatever `git branch` shows

cd ../frontend
git add -A && git commit -m "Production deploy setup"
git remote add origin git@github.com:YOUR_USER/scas-frontend.git
git push -u origin main
```

## 2. On the VPS — one-time setup

```bash
# Docker
curl -fsSL https://get.docker.com | sh

# 2 GB swap: the Next.js build needs more than 1 GB of RAM
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile
sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab

# Firewall: SSH + web only (Postgres is never exposed)
sudo ufw allow OpenSSH && sudo ufw allow 80 && sudo ufw allow 443 && sudo ufw enable
```

Give the VPS read access to the private repos. The simplest way is a **deploy key**:
run `ssh-keygen -t ed25519` on the VPS, then add `~/.ssh/id_ed25519.pub` under each
GitHub repo → Settings → Deploy keys (read-only).

```bash
sudo mkdir -p /opt/scas && sudo chown $USER /opt/scas && cd /opt/scas
git clone git@github.com:YOUR_USER/scas-backend.git backend
git clone git@github.com:YOUR_USER/scas-frontend.git frontend

cd backend/deploy
cp .env.example .env
nano .env        # set POSTGRES_PASSWORD, JWT_SECRET (openssl rand -base64 36), CORS_ORIGINS
```

## 3. Start it

```bash
cd /opt/scas/backend/deploy
docker compose up -d --build                      # first build takes a few minutes
docker compose exec backend python -m app.cli seed  # creates admin / admin123 (once)
```

Open `http://YOUR_SERVER_IP`, log in as `admin` / `admin123`, and **change the
password immediately**. Then create the accounts-staff logins under Administration → Users.

## Updating after a code change

```bash
cd /opt/scas/backend && git pull
cd /opt/scas/frontend && git pull
cd /opt/scas/backend/deploy && docker compose up -d --build
```

Migrations run automatically when the API container starts.

## Backups (do this — it's real money data)

```bash
# manual dump
docker compose exec -T db pg_dump -U scas scas-accounts-app | gzip > ~/scas-$(date +%F).sql.gz
```

Nightly at 2 AM, keeping 14 days. Run `crontab -e` and add:

```
0 2 * * * cd /opt/scas/backend/deploy && docker compose exec -T db pg_dump -U scas scas-accounts-app | gzip > /opt/scas/backups/scas-$(date +\%F).sql.gz && find /opt/scas/backups -name '*.sql.gz' -mtime +14 -delete
```

(`mkdir -p /opt/scas/backups` first.) Copy backups off the server now and then:
a backup stored only on the same VPS is lost along with the VPS.

## Adding a domain later

1. Point the domain's DNS **A record** at the VPS IP.
2. In `deploy/.env`: `SITE_ADDRESS=accounts.yourdomain.com` and
   `CORS_ORIGINS=https://accounts.yourdomain.com`.
3. `docker compose up -d`. Caddy fetches the HTTPS certificate by itself.

Until then the site is plain HTTP, so passwords travel unencrypted. Fine for a
trial, but add a domain before staff use it for real.

## Useful commands

```bash
docker compose ps                   # what's running
docker compose logs -f backend      # API logs
docker compose restart backend
```
