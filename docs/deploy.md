# Deploying to a VPS

How a merge to `main` reaches the server, and the one-time setup. Written for a Hetzner Cloud server
with Ubuntu 24.04 on an ARM server (CAX11). The CI builds `linux/arm64` images; for an x86 server
change `runs-on` and `platforms` in the `images` job of `.github/workflows/ci.yml`.

```
merge to main ─→ GitHub Actions: checks ─→ images to ghcr.io ─→ ssh deploy@server <sha>
                                                                      │ forced command
                                                                      ▼
                                       scripts/deploy.sh: git checkout <sha>, compose pull + up --wait
```

The deploy key can only run `scripts/deploy.sh` with a commit that is on `main`
([ADR 8](adr/0008-pull-based-deploy-with-forced-command-key.md)).

## 1. Server

1. Create the server (2 GB+ RAM, 200 GB block storage for a month of data, see [Sizing](#sizing)) with **your own SSH key**.
   Disable password login.
2. Cloud firewall: allow inbound **TCP 22 only**. The DB is bound to `127.0.0.1` anyway.
3. As root, install Docker from the [official guide](https://docs.docker.com/engine/install/ubuntu/), then:

```bash
apt install -y git unattended-upgrades
adduser --disabled-password --gecos "" deploy
usermod -aG docker deploy
```

> Note: membership in the `docker` group is equivalent to root on that machine. The forced command
> in step 2 is what keeps the CI key from using it. If that is not enough, switch to rootless Docker.

4. **Attach the block storage and put the database on it.** By default Docker keeps volumes on the system
   disk. If you only add a block-storage volume, the database still fills the system disk. In the Hetzner
   console create the volume, attach it to the server and choose "ext4" with automatic mounting, then:

```bash
sudo mkdir -p /mnt/data/postgres            # mount path shown in the Hetzner console; use a subdirectory
sudo chown 70:70 /mnt/data/postgres         # uid 70 = postgres in the TimescaleDB image
df -h /mnt/data                             # must show the volume's size, not the system disk's
```

   The subdirectory matters: a fresh ext4 volume has a `lost+found` folder in its root, and Postgres
   refuses to start in a directory that is not empty. In step 5, set `TIMESCALE_DATA_DIR=/mnt/data/postgres`
   in `.env`.

5. As `deploy`:

```bash
git clone https://github.com/<owner>/polyDetector.git ~/polydetector
cd ~/polydetector
cp .env.example .env && chmod 600 .env   # set a NEW TIMESCALE_PASS (openssl rand -hex 24), GHCR_OWNER and TIMESCALE_DATA_DIR
```

## 2. Deploy key (CI → server)

On your own machine, create a key that is used **only** by GitHub Actions:

```bash
ssh-keygen -t ed25519 -N "" -C "polydetector-ci" -f polydetector_ci
```

On the server, append the **public** key to `/home/deploy/.ssh/authorized_keys`, restricted to the deploy script:

```
command="/home/deploy/polydetector/scripts/deploy.sh",restrict ssh-ed25519 AAAA... polydetector-ci
```

## 3. GitHub settings

**Settings → Secrets and variables → Actions**

| Kind | Name | Value |
|------|------|-------|
| Secret | `DEPLOY_HOST` | server address |
| Secret | `DEPLOY_USER` | `deploy` |
| Secret | `DEPLOY_SSH_KEY` | content of the **private** key `polydetector_ci` |
| Secret | `DEPLOY_KNOWN_HOSTS` | output of `ssh-keyscan -t ed25519 <server address>`, compared with the fingerprint in the Hetzner console |
| Variable | `DEPLOY_ENABLED` | `true` (only once everything above is set) |

Then delete the private key file from your machine. It now lives only in GitHub.

**Packages:** after the first run on `main`, open both packages (`polydetector-poller`,
`polydetector-ws-subscriber`) under your GitHub profile → Packages → Package settings and set
visibility to **public**. Otherwise the server cannot pull them without a login.

**Protect main:** Settings → Rules → Rulesets → New branch ruleset → target `main`:
"Require a pull request before merging" and "Require status checks to pass" with
`secret-scan`, `poller` and `ws-subscriber`. Checks can only be selected after they ran once.

## Schema changes on an existing database

`db/init/001_schema.sql` only runs on an empty volume. When a release adds a column, run the change on
the server **before** merging to `main` (the merge deploys automatically). As `deploy` in
`~/polydetector`:

```bash
# trades.is_taker (maker rows). Safe to run twice; the running poller ignores the column.
docker compose -f docker-compose.yaml exec -T timescaledb sh -c \
  'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "ALTER TABLE trades ADD COLUMN IF NOT EXISTS is_taker boolean NOT NULL DEFAULT true;"'
```

For a database without `market_texts` (wording history). Until it exists, the poller logs an error each
cycle and keeps collecting everything else:

```bash
docker compose -f docker-compose.yaml exec -T timescaledb sh -c \
  'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<'SQL'
CREATE TABLE IF NOT EXISTS market_texts (
    condition_id      text        NOT NULL,
    seen_at           timestamptz NOT NULL,  -- our clock when first seen; the edit itself may be earlier
    question          text        NOT NULL,
    description       text        NOT NULL,
    resolution_source text        NOT NULL,
    PRIMARY KEY (condition_id, seen_at)
);
SQL
```

For a database created before 2026-11-29, switch `price_changes` to the faster compression (reversible;
the new chunk size applies to new chunks only). Open a prompt with
`docker compose -f docker-compose.yaml exec timescaledb sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'`
and run:

```sql
SELECT compress_chunk(c, if_not_compressed => true)  -- frees space now: all chunks of finished days
FROM show_chunks('price_changes', older_than => date_trunc('day', now(), 'UTC')) c;
BEGIN;
SELECT remove_compression_policy('price_changes');
SELECT add_compression_policy('price_changes', compress_after => INTERVAL '2 hours', schedule_interval => INTERVAL '1 hour');
SELECT set_chunk_time_interval('price_changes', INTERVAL '6 hours');
COMMIT;
```

## 4. Backups and alarm (cron, as `deploy`)

```bash
crontab -e
```

```
COMPOSE="docker compose -f docker-compose.yaml"
*/15 * * * * cd ~/polydetector && scripts/healthcheck.sh >/dev/null 2>&1
30 3 * * *   cd ~/polydetector && scripts/backup.sh ~/backups >> ~/backup.log 2>&1
```

- **Alarm:** create a free check at [healthchecks.io](https://healthchecks.io) (period 15 min, grace
  15 min) and put its ping URL into `.env` as `HEALTHCHECK_URL`. It alerts by mail when data stops
  arriving *or* when the server is down, because the pings stop.
- **Backups** on the same server do not survive losing the server. Copy them off it: the Hetzner backup
  option (whole server), a storage bucket, or simply fetch them to your machine:
  `scp deploy@<server>:backups/*.dump .`
- `pg_dump` prints warnings about circular foreign keys in TimescaleDB's catalog. They are harmless.

### Restore a dump

```bash
# into a new database "restored" on a running stack
compose exec -T timescaledb sh -c 'psql -U "$POSTGRES_USER" -d postgres -c "CREATE DATABASE restored"'
compose exec -T timescaledb sh -c 'psql -U "$POSTGRES_USER" -d restored -c "CREATE EXTENSION timescaledb; SELECT timescaledb_pre_restore();"'
compose exec -T timescaledb sh -c 'pg_restore -U "$POSTGRES_USER" -d restored --no-owner' < polydetector-<date>.dump
compose exec -T timescaledb sh -c 'psql -U "$POSTGRES_USER" -d restored -c "SELECT timescaledb_post_restore();"'
```

## Daily off-site copy (a Raspberry Pi or any Linux box at home)

The home machine **pulls**; the server holds no credentials for it. Each finished UTC day is fetched once
as zstd-compressed CSV, missed days are caught up on the next run.

On the home machine (backup disk mounted, target directory created **on the disk**):

```bash
ssh-keygen -t ed25519 -f ~/.ssh/polydetector-backup -N "" -C polydetector-backup
cat >> ~/.ssh/config <<'EOF'
Host polydetector-backup
  HostName <server>
  User deploy
  IdentityFile ~/.ssh/polydetector-backup
  IdentitiesOnly yes
EOF
```

On the server, append the **public** key to `/home/deploy/.ssh/authorized_keys`, restricted to the export script:

```
command="/home/deploy/polydetector/scripts/export.sh",restrict ssh-ed25519 AAAA... polydetector-backup
```

The key has no passphrase so cron can use it. With this restriction it can only read table exports.

Back on the home machine, copy `scripts/pull-backup.sh` there, connect once by hand to check the server's
host key (`ssh polydetector-backup spikes 2026-12-01 | zstd -dc | head`), then `crontab -e`:

```
0 5 * * * flock -n /tmp/pull-backup.lock nice ~/pull-backup.sh /mnt/backup/polydetector >> ~/pull-backup.log 2>&1
```

Put `PING_URL=<ping URL of a second healthchecks.io check, period 1 day>` on its own line above it to get a
mail when the copy stops.

To load a file back, create the tables from `db/init/` and name the columns from the CSV header:

```bash
cols=$(zstd -dc trades-<date>.csv.zst | head -1)
zstd -dc trades-<date>.csv.zst | psql <connection> -c "COPY trades ($cols) FROM STDIN WITH (FORMAT csv, HEADER)"
```

## Sizing

Measured on the server on 2026-11-29 (39 tags, 72 h window, about 1,100 markets):

| | Value |
|---|---|
| RAM | 2.9 of 3.7 GB still available |
| order-book changes, uncompressed | about 26 GB in the first 18 hours of a day, so about 34 GB per day |
| compression | factor 13 on a partial day of 630 MB (from before the window was widened) |

If the factor holds, that is about 2.6 GB per day or **about 80 GB per month compressed**, plus up to
about 9 hours of uncompressed rows (about 13 GB), plus dumps and WAL. **100 GB is not enough for a month
at this rate: plan 200 GB** (a Hetzner volume can grow online, then run `resize2fs` on its device; it
cannot shrink). These are projections from one day; check after a few days:

```sql
SELECT pg_size_pretty(hypertable_size('price_changes')) AS total,
       pg_size_pretty(before_compression_total_bytes) AS compressed_chunks_before,
       pg_size_pretty(after_compression_total_bytes) AS compressed_chunks_after
FROM hypertable_compression_stats('price_changes');
```

`scripts/backup.sh` only dumps while twice the database size is free, so copy data off the server early.
