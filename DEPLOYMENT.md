# Deploying SCAS Accounts to the VPS (from GitHub)

Follow this file where it differs from `deploy/README.md`.

- Run the steps in order. Stop at the first error.
- Replace `YOUR_IP` with the VPS address and `accounts.yourcollege.com` with the real domain.
- Assumes Ubuntu and root login.
- Never commit `.env` files or database dumps.

## 1. PC: push the code

Both repos should be **Private** on GitHub (repo → Settings → General):

- `rajendransp133/scas-accounts-backend`
- `rajendransp133/scas-accounts-frontend`

Before deploying, check that everything works and is pushed (PowerShell):

```powershell
cd D:\scas-accounts\backend
uv run pytest
git status        # should be clean and up to date with origin/master

cd ..\frontend
npm run build
git status
```

## 2. VPS: check for room and free ports

```bash
ssh root@YOUR_IP
free -h; df -h /; uname -m
ss -tlnp | grep -E ':(80|443) '
```

Look at **available** RAM, not free: the app needs roughly 400-500 MB. There should
also be about 2 GB of swap, because the web build needs it.

If the last command prints anything, another site is using port 80 or 443. **Do not
stop it.** Steps 3-7 are still safe, but the ports must be sorted out before step 8.

## 3. VPS: install tools and create GitHub keys

```bash
apt update && apt install -y git curl
command -v docker || curl -fsSL https://get.docker.com | sh
mkdir -p /opt/scas/backups && chmod 700 /opt/scas/backups
mkdir -p ~/.ssh && chmod 700 ~/.ssh

for r in backend frontend; do
  ssh-keygen -t ed25519 -N "" -f ~/.ssh/scas_$r
  printf 'Host github-scas-%s\n  HostName github.com\n  User git\n  IdentityFile ~/.ssh/scas_%s\n  IdentitiesOnly yes\n\n' $r $r >> ~/.ssh/config
done
cat ~/.ssh/scas_backend.pub
cat ~/.ssh/scas_frontend.pub
```

GitHub does not allow one deploy key on two repos, so there are two. In each repo go to
**Settings → Deploy keys → Add deploy key** and leave write access off:

- first key → `scas-accounts-backend`
- second key → `scas-accounts-frontend`

## 4. VPS: download the code

```bash
cd /opt/scas
git clone git@github-scas-backend:rajendransp133/scas-accounts-backend.git backend
git clone git@github-scas-frontend:rajendransp133/scas-accounts-frontend.git frontend
```

## 5. VPS: settings

```bash
cd /opt/scas/backend/deploy
cp .env.example .env && chmod 600 .env
openssl rand -hex 32
openssl rand -hex 32
nano .env
```

```
POSTGRES_PASSWORD=<first random value>
JWT_SECRET=<second random value>
SITE_ADDRESS=:80
CORS_ORIGINS=http://YOUR_IP
WEB_CONCURRENCY=1
```

## 6. VPS: build, one at a time

```bash
docker compose build backend
docker compose build frontend
```

The frontend build leans on swap, so it can be slow and slow down other sites on the
VPS. Do it at a quiet time.

If it says `Killed`, build on the PC instead (Docker Desktop running, PowerShell):

```powershell
cd D:\scas-accounts
docker build --platform linux/amd64 -t deploy-backend .\backend
docker build --platform linux/amd64 -t deploy-frontend .\frontend
docker save -o D:\scas-images.tar deploy-backend deploy-frontend
scp D:\scas-images.tar root@YOUR_IP:/opt/scas/
```

```bash
docker load -i /opt/scas/scas-images.tar && rm /opt/scas/scas-images.tar
```

## 7. Load the data (first time only)

**To keep the PC's data:** stop entering data on the PC, then in PowerShell:

```powershell
Start-ScheduledTask 'SCAS Database Backup'
Start-Sleep 15
Get-Content D:\scas-backups\backup.log -Tail 1     # must be a new OK line
$f = Get-ChildItem D:\scas-backups\*.dump | Sort-Object Name | Select-Object -Last 1
scp $f.FullName root@YOUR_IP:/opt/scas/backups/initial.dump
```

On the VPS, restore **before** the app first starts:

```bash
cd /opt/scas/backend/deploy
docker compose up -d --wait db
docker compose exec -T db pg_restore -U scas -d scas-accounts-app --no-owner --exit-on-error < /opt/scas/backups/initial.dump
```

The PC runs Postgres 18 and the server 17. If the restore reports an error, stop there.

**To start empty instead:** skip this step, and after step 8 run
`docker compose exec backend python -m app.cli seed` (creates `admin` / `admin123`).

## 8. VPS: start

```bash
ss -tlnp | grep -E ':(80|443) '      # must print nothing before the first start
docker compose up -d
docker compose ps
docker compose logs --tail 50 backend
```

Open `http://YOUR_IP` and check that the page loads. This connection is not encrypted,
so do not use real passwords or enter student data yet.

## 9. Turn on HTTPS before real use

1. Point the domain's DNS A record at `YOUR_IP`.
2. In `deploy/.env`, set:
   ```
   SITE_ADDRESS=accounts.yourcollege.com
   CORS_ORIGINS=https://accounts.yourcollege.com
   ```
3. Run `docker compose up -d`.
4. Log in at the `https://` address. If the password is still `admin123`, change it
   under Administration → Users.

From now on, enter data only on the VPS site. The PC copy does not sync.

## 10. VPS: daily backup

Run `crontab -e` and add this as one line (2 AM server time, kept for 30 days):

```
0 2 * * * cd /opt/scas/backend/deploy && f=/opt/scas/backups/scas-$(date +\%F).dump && docker compose exec -T db pg_dump -U scas -Fc scas-accounts-app > $f.partial && mv $f.partial $f && find /opt/scas/backups -name 'scas-*.dump' -mtime +30 -delete
```

Copy these off the VPS regularly: backups stored only there are lost along with it.

## Updating later

On the PC, in the repo that changed:

```powershell
git add -A
git status        # check: no .env or .dump files
git commit -m "What changed"
git push
```

On the VPS:

```bash
git -C /opt/scas/backend pull
git -C /opt/scas/frontend pull
cd /opt/scas/backend/deploy
docker compose build backend
docker compose build frontend
docker compose up -d
```

Database migrations run automatically when the backend starts.
