# Migration Plan: Move Peace Paths Updates to Ubuntu VM

**Status: ✅ COMPLETE** (migrated 2026-06-04)

## Current Setup (before migration)

| Component | Location | Details |
|-----------|----------|---------|
| AI pipeline (`ai-analyze-prod.py`) | Windows laptop | Runs via Windows Task Scheduler |
| llama.cpp server | Ubuntu VM (`<AI_SERVER_IP>`) | LLM inference endpoint |
| Cloudflare KV upload | Windows laptop | Via `npx wrangler` (Node.js) |
| Config files (`.env`, `rss-feeds.json`, `categories.json`) | Windows laptop | Git-ignored, local only |
| Frontend (`app/`) | GitHub repo | Auto-deploys via Cloudflare Pages |

**Problem:** Updates only work when the Windows laptop is on. If the laptop sleeps or is offline, no updates happen.

## Target Setup (after migration)

All update logic runs on the **Ubuntu VM** (`<AI_SERVER_IP>`, user `erez`). The Windows laptop is a passive development machine only.

| Component | Location | Details |
|-----------|----------|---------|
| AI pipeline | `~/peace-paths/` on Ubuntu VM | Runs via systemd user timers |
| llama.cpp server | Same VM (`localhost:8080`) | LLM inference |
| Cloudflare KV upload | Same VM | Python `urllib` REST API (no Node.js) |
| Scheduling | systemd user timers | Fast: hourly, Daily: 2 AM |

## What Changed

1. **KV upload** — replaced `npx wrangler` with Python `urllib` PUT to `/values/data.json` (no Node.js needed)
2. **Scheduling** — replaced Windows Task Scheduler with systemd user timers
3. **Config files** — transferred `.env`, `rss-feeds.json`, `categories.json`, `stakeholders.json`, `app/data.json` via `scp`

## Scheduling

| Timer | Interval | Service | Duration |
|-------|----------|---------|----------|
| `peace-paths-fast.timer` | Every 1 hour | `--fast` (last 2h articles, merge) | ~55s |
| `peace-paths-daily.timer` | 2:00 AM daily | `--daily` (7-day window, full narrative) | ~5-10 min |

## Monitoring

```bash
# Check timer status
systemctl --user list-timers --all | grep peace

# View recent logs
journalctl --user -u peace-paths-fast.service --since "1 hour ago"
journalctl --user -u peace-paths-daily.service --since "1 day ago"

# Follow live
journalctl --user -u peace-paths-fast.service -f
```

---

## Step 1: Prerequisites on Ubuntu VM

### 1.1 Python environment

The pipeline needs: `python3`, `beautifulsoup4`, `python-dotenv`. No `feedparser` (uses `urllib` directly).

```bash
# Check Python version
python3 --version  # Need 3.8+

# Install dependencies
pip3 install beautifulsoup4 python-dotenv

# If Node.js is not installed (needed for wrangler):
# Option A: Install Node.js
curl -fsSL https://deb.nodesource.com/setup_20.x | sudo -E bash -
sudo apt install -y nodejs

# Option B: Skip wrangler, use curl-based KV upload instead (see Step 3)
```

### 1.2 Clone the repository

```bash
cd ~
git clone https://github.com/ErezIsrael/peace-paths.git
cd peace-paths
```

### 1.3 Copy config files from Windows laptop

These files are git-ignored and must be transferred:

```
.env              — Secrets (LLAMA_CPP_URL, Cloudflare credentials)
rss-feeds.json    — 75 RSS feed URLs
categories.json   — Category definitions with trilingual phases
prompts.json      — AI prompts (this IS in git, but sync anyway)
source-profiles.json — Source bias mappings (in git)
stakeholders.json — Stakeholder data (in git)
```

**Transfer method:** Use `scp` from Windows:

```bash
# On Windows, from the project directory:
scp .env rss-feeds.json categories.json ubuntu-user@<AI_SERVER_IP>:~/peace-paths/
```

Or copy via any shared method (USB, cloud, etc.).

### 1.4 Modify `.env` on Ubuntu

On the Ubuntu VM, `LLAMA_CPP_URL` should point to localhost since llama.cpp runs on the same machine:

```
LLAMA_CPP_URL=http://localhost:8080
AI_MODEL=Qwen3.6-27B
CLOUDFLARE_API_TOKEN=<same token>
CLOUDFLARE_ACCOUNT_ID=<same account id>
```

---

## Step 2: KV Upload Method

The pipeline calls `npx wrangler kv key put` to upload data to Cloudflare KV. Two options:

### Option A: Install Node.js + wrangler on Ubuntu (recommended)

```bash
# Install Node.js 20.x
curl -fsSL https://deb.nodesource.com/setup_20.x | sudo -E bash -
sudo apt install -y nodejs

# Install wrangler globally
npm install -g wrangler

# Verify
npx wrangler --version
```

Then the pipeline works as-is — no code changes needed.

### Option B: Replace wrangler with curl (lighter, no Node.js needed)

Replace the `upload_to_cloudflare()` function in `ai-analyze-prod.py` with a direct Cloudflare API call:

```python
def upload_to_cloudflare(data):
    """Push data.json to Cloudflare KV via REST API."""
    if not CLOUDFLARE_TOKEN or not CLOUDFLARE_ACCOUNT:
        print("\n⚠ CLOUDFLARE_API_TOKEN / CLOUDFLARE_ACCOUNT_ID not set")
        return False
    
    import urllib.request, urllib.parse
    
    kv_id = os.environ["CLOUDFLARE_KV_NAMESPACE_ID"]   # this deployment's namespace
    url = f"https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT}/storage/kv/namespaces/{kv_id}/bulk"
    
    with open(DATA_JSON_FILE, "rb") as f:
        content = f.read()
    
    # Build multipart form data
    boundary = "----FormBoundary" + hashlib.md4(os.urandom(16)).hexdigest()
    body = f"--{boundary}\r\n".encode()
    body += b'Content-Disposition: form-data; name="data.json"\r\n\r\n'
    body += content + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Authorization", f"Bearer {CLOUDFLARE_TOKEN}")
    req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            if resp.status == 200:
                print("  ✓ data.json uploaded to KV")
                return True
            else:
                print(f"  ⚠ KV upload failed: HTTP {resp.status}")
                return False
    except Exception as e:
        print(f"  ⚠ KV upload failed: {e}")
        return False
```

This eliminates the Node.js dependency entirely.

---

## Step 3: Scheduling on Ubuntu

Replace Windows Task Scheduler with **systemd timers** (more reliable than cron for long-running tasks).

### 3.1 Create the service unit

```ini
# /etc/systemd/system/peace-paths-update.service
[Unit]
Description=Peace Paths AI Update
After=network-online.target

[Service]
Type=oneshot
User=ubuntu
WorkingDirectory=/home/ubuntu/peace-paths
Environment=PYTHONIOENCODING=utf-8
ExecStart=/usr/bin/python3 ai-analyze-prod.py {ARGS}
TimeoutSec=1800  # 30 min max

[Install]
WantedBy=multi-user.target
```

### 3.2 Create the fast timer (hourly)

```ini
# /etc/systemd/system/peace-paths-fast.timer
[Unit]
Description=Hourly fast update for Peace Paths (last 2h articles)

[Timer]
OnBootSec=5min
OnUnitActiveSec=1h
AccuracySec=1min

[Install]
WantedBy=timers.target
```

```ini
# /etc/systemd/system/peace-paths-fast.service
[Unit]
Description=Peace Paths Fast Update
After=network-online.target

[Service]
Type=oneshot
User=ubuntu
WorkingDirectory=/home/ubuntu/peace-paths
Environment=PYTHONIOENCODING=utf-8
ExecStart=/usr/bin/python3 ai-analyze-prod.py --fast
TimeoutSec=900  # 15 min

[Install]
WantedBy=multi-user.target
```

### 3.3 Create the daily timer (2 AM)

```ini
# /etc/systemd/system/peace-paths-daily.timer
[Unit]
Description=Daily full update for Peace Paths (7-day window)

[Timer]
OnCalendar=*-*-* 02:00:00
Persistent=true

[Install]
WantedBy=timers.target
```

```ini
# /etc/systemd/system/peace-paths-daily.service
[Unit]
Description=Peace Paths Daily Update
After=network-online.target

[Service]
Type=oneshot
User=ubuntu
WorkingDirectory=/home/ubuntu/peace-paths
Environment=PYTHONIOENCODING=utf-8
ExecStart=/usr/bin/python3 ai-analyze-prod.py --daily
TimeoutSec=1800  # 30 min

[Install]
WantedBy=multi-user.target
```

### 3.4 Enable and start

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now peace-paths-fast.timer
sudo systemctl enable --now peace-paths-daily.timer

# Verify
systemctl list-timers --all | grep peace
```

### 3.5 Logging

systemd logs are viewable with:

```bash
# Recent fast update logs
journalctl -u peace-paths-fast.service --since "1 hour ago"

# Recent daily update logs
journalctl -u peace-paths-daily.service --since "1 day ago"

# Follow live
journalctl -u peace-paths-fast.service -f
```

---

## Step 4: Testing on Ubuntu

### 4.1 Test the pipeline manually

```bash
cd ~/peace-paths
python3 ai-analyze-prod.py --fast --skip-upload
# Verify app/data.json was written correctly

python3 ai-analyze-prod.py --fast  # Test with actual KV upload
```

### 4.2 Test systemd timer

```bash
# Trigger manually
sudo systemctl start peace-paths-fast.service

# Check it ran
journalctl -u peace-paths-fast.service -n 50

# Check timers
systemctl list-timers --all | grep peace
```

### 4.3 Verify live site updates

After a successful run, check that the live site data matches:

```bash
curl -s https://peace-paths.pages.dev/data.json | python3 -c "
import sys, json
data = json.load(sys.stdin)
total = sum(len(s.get('events',[])) for s in data.get('solutions',[]))
print(f'Live: {total} events, {len(data[\"solutions\"])} solutions')
print(f'Last updated: {data.get(\"lastUpdated\", \"unknown\")}')
"
```

---

## Step 5: Decommission Windows Scheduled Tasks

Once Ubuntu is confirmed working for at least 24 hours:

```powershell
# On Windows, remove old tasks
Unregister-ScheduledTask -TaskName "PeacePaths-FastUpdate" -Confirm:$false
Unregister-ScheduledTask -TaskName "PeacePaths-DailyUpdate" -Confirm:$false
```

Remove or archive: `auto-fast-update.bat`, `auto-daily-update.bat`, `setup-tasks.ps1`.

---

## Step 6: Ongoing Maintenance

### Syncing config changes

When you modify `categories.json`, `rss-feeds.json`, or `.env` on Windows, copy them to the Ubuntu VM:

```bash
scp categories.json rss-feeds.json ubuntu-user@<AI_SERVER_IP>:~/peace-paths/
```

Or set up a simple sync script on the VM that pulls from GitHub (for files that ARE in git).

### Updating the pipeline code

When you push pipeline changes to GitHub, update the VM:

```bash
cd ~/peace-paths
git pull
# Restart timers if service files changed
sudo systemctl daemon-reload
sudo systemctl restart peace-paths-fast.timer peace-paths-daily.timer
```

### Monitoring

- Check `journalctl -u peace-paths-fast.service` for errors
- The `staging/` directory on the VM has intermediate pipeline outputs for debugging
- The `aiHealth` field in `data.json` tracks LLM refusals

---

## Files to Transfer (git-ignored)

| File | Purpose | Must Transfer? |
|------|---------|----------------|
| `.env` | Secrets (LLAMA_CPP_URL, Cloudflare tokens) | **Yes** |
| `rss-feeds.json` | 75 RSS feed URLs | **Yes** |
| `categories.json` | Category definitions | **Yes** |
| `app/data.json` | Current site data | Optional (pipeline regenerates) |
| `app/solutions.json` | Legacy data | Optional (pipeline regenerates) |

---

## Files Already in Git (auto-sync via `git pull`)

| File | Purpose |
|------|---------|
| `ai-analyze-prod.py` | Pipeline script |
| `prompts.json` | AI prompts |
| `source-profiles.json` | Source bias mappings |
| `stakeholders.json` | Stakeholder data |
| `functions/data.json.js` | Pages Function |
| `app/` | Frontend (JS, CSS, HTML) |
| `wrangler.toml` | KV namespace config |

---

## Decision Points

1. **Option A vs B for KV upload:** If the VM already has Node.js, use Option A (simpler). If not, Option B avoids installing Node.js but requires a code change to `ai-analyze-prod.py`.

2. **Single service or dual timers:** The plan uses separate `.service` files for fast and daily. Alternatively, use one service with different `--fast`/`--daily` arguments triggered by two timers.

3. **Keep Windows tasks as backup:** Consider keeping Windows tasks running for a week as a fallback while testing Ubuntu, then decommission.
