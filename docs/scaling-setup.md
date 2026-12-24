# Traffic spikes and a separate worker: what to set up

The code for all of this is in the repo. This page is the part done by hand, in order. Each part
works without the ones after it.

## 1. Deploy the code

On the API server, as in `DEPLOY.md` (no migration in this change):

```bash
git pull
docker compose -f docker-compose.prod.yml up -d --build
```

Then push `main`, so Vercel deploys `frontend/vercel.json` (it turns on Vercel's cache for `/sites/...`).

**Job slots change on this deploy.** With `JOB_CONCURRENCY` not set in `backend/.env.prod`, a 2 GB server
now runs 1 job at a time (it was 3) and a 4 GB server 2. To keep 3 until part 2 is done, set
`JOB_CONCURRENCY=3`; remove the line afterwards.

Check the cache: open a published report twice, then look at one of its pictures. The second answer
must say `x-vercel-cache: HIT`:

```bash
curl -sI "https://publishpdf.ai/sites/<workspace>/en-us/<report>/pages/p0001.webp?v=<code from the page>" | grep -i "cache"
```

## 2. The worker on its own server

1. EC2 → Launch instance: **t4g.medium** (4 GB), Ubuntu 24.04 **Arm64**, 30 GB gp3, the same VPC and region as
   the API server and the database. Security group: port 22 from your IP only; nothing else.
2. RDS security group: allow 5432 from the new server's security group.
3. On the new server, install Docker and get the code (as in `docs/aws-migration.md`, Phase 5). Copy
   `backend/.env.prod` from the API server. Remove `JOB_CONCURRENCY` from it.
4. Start it:
   ```bash
   docker compose -f docker-compose.worker.yml up -d --build
   docker compose -f docker-compose.worker.yml logs --tail=50
   ```
   The log must say `supervising 2 worker slots`.
5. Only then, on the API server, stop the old worker:
   ```bash
   docker compose -f docker-compose.prod.yml stop worker
   ```
   and delete the `worker` service from its `docker-compose.prod.yml`, so `up -d` doesn't start it again.
6. `curl -s https://api.publishpdf.ai/healthz` must show `"workers_alive": 2`. Upload a PDF.

From now on a release goes to both: API server first (with its migration), then the worker server.

## 3. The second worker, only when uploads wait

The first worker starts a second server once an upload has waited 10 minutes, and stops it after 15 minutes
with no work. A stopped server costs only its disk.

1. EC2 → the worker server → Actions → **Image and templates → Create image**. Launch a second
   **t4g.medium** from that image, same security group. `restart: always` starts its worker at every boot.
2. On the second server make sure `backend/.env.prod` has **no** `STANDBY_WORKER_INSTANCE_ID`. Then stop the
   server (Stop, not Terminate) and copy its instance ID.
3. IAM → Policies → Create, with your region, account number and the second server's ID:
   ```json
   {"Version": "2012-10-17", "Statement": [{"Effect": "Allow",
     "Action": ["ec2:StartInstances", "ec2:StopInstances"],
     "Resource": "arn:aws:ec2:ap-southeast-2:<ACCOUNT>:instance/<SECOND SERVER ID>"}]}
   ```
   IAM → Roles → Create (EC2) with that policy. If its disk is encrypted with your own KMS key, the role
   needs that key too.
4. EC2 → the **first** worker → Actions → Security → **Modify IAM role** → that role. Then Actions → Instance
   settings → **Modify instance metadata options** → hop limit **2** (the worker runs inside Docker).
5. First worker's `backend/.env.prod`: `STANDBY_WORKER_INSTANCE_ID=<SECOND SERVER ID>`, then
   `docker compose -f docker-compose.worker.yml up -d --force-recreate`.

At each release, start the second server, update it like the first, and stop it again. An old copy would
otherwise build reports with old code.

`STANDBY_START_MINUTES` (10) and `STANDBY_STOP_MINUTES` (15) change the timings.

## 4. Customers' own domains behind Cloudflare

First finish `docs/custom-domain-setup.md`: this part goes in front of that setup. It moves the DNS of
`publishpdf.ai`, so do it at a quiet time, and try it with one spare domain first: it is tested here
against a stand-in for Cloudflare, not a real account.

1. Cloudflare → Add a site → `publishpdf.ai` (Free plan). Compare every record it found with BigRock's:
   the website (Vercel), `api`, `edge`, mail (MX, SPF, DKIM, DMARC) and the Google verification TXT. Add any
   that are missing. Set **all of them to DNS only** (grey cloud).
2. BigRock → `publishpdf.ai` → Name servers → the two Cloudflare gives you. Wait until Cloudflare says
   **Active**, then check the website, sign-in and email.
3. SSL/TLS → Overview → **Full**. (Not Flexible: it would redirect forever. "Full" encrypts the way to our server
   but doesn't check its certificate; try **Full (strict)** once a domain works.)
   SSL/TLS → Edge Certificates → **Always Use HTTPS: off** (Caddy needs plain http to renew certificates).
4. DNS → `edge` → **Proxied** (orange cloud). SSL/TLS → **Custom Hostnames** → enable (it asks for a card: 100
   hostnames are included, then $0.10 each a month) → Fallback origin `edge.publishpdf.ai` → wait for **Active**.
   Any customer domain already live stops at this moment unless you register it by hand here first.
5. My Profile → API Tokens → Create: permission **Zone → SSL and Certificates → Edit**, only the zone
   `publishpdf.ai`. Copy the Zone ID from the site's Overview page.
6. In `backend/.env.prod` on **the API server and every worker**:
   ```bash
   CLOUDFLARE_API_TOKEN=<the token>
   CLOUDFLARE_ZONE_ID=<the zone id>
   EDGE_PROBE_ADDRESS=
   ```
   (`EDGE_PROBE_ADDRESS` empty: certificates are then checked at Cloudflare, where visitors get them.) Restart with
   `up -d --force-recreate`.
7. Connect a spare domain in the dashboard. It must reach **Live** and appear under Custom Hostnames.

Customers change nothing: their CNAME still points at `edge.publishpdf.ai`.

**To go back:** set `edge` to DNS only, put `EDGE_PROBE_ADDRESS` back, and empty the two Cloudflare settings.

## 5. Limits on spending

- AWS → Billing → **Budgets**: a monthly budget with an email at 80%.
- Vercel → Settings → Billing → **Spend Management**: an amount and an email.
- EC2 → the API server → Monitoring → **CPU credit balance**: if it nears 0 in busy hours, the server is too small.

## Settings

| Setting | Default | What it does |
|---|---|---|
| `PUBLIC_CACHE_MB` | 96 | Published files kept in the web server's memory (each process); 0 = none |
| `VIEW_LOG_SECONDS` | 2 | Page views are written together this often; 0 = each at once |
| `VIEW_KEEP_DAYS` | 400 | Older page views are deleted, hourly; never less than 366; 0 = keep all |
| `JOB_CONCURRENCY` | by memory | Jobs at once: one per 2 GB, at most 3 |
| `STANDBY_WORKER_INSTANCE_ID` | none | The second worker server (first worker only) |
| `STANDBY_WORKER_REGION` | ap-southeast-2 | Its region |
| `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ZONE_ID` | none | Both set = customers' domains go through Cloudflare |
