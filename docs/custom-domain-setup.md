# Custom domains: setting them up on the AWS server

**Goal:** a customer adds two DNS records for an address like `reports.theircompany.com`, and their
reports open there over https within a few minutes.

**Why it doesn't work today** (checked 21 Dec 2026):

1. Customers are told to point a CNAME at `edge.publishpdf.ai`, but that name has **no DNS record**.
2. The AWS server (`52.63.55.239`) only has a certificate for `api.publishpdf.ai`. Any other
   address gets a TLS error.
3. The program that serves report sites by their address (`app.public`) isn't running on the server.
4. The local `.env.production` still has placeholders, including `TLS_MODE=off`. With that setting a
   domain is marked **Live** without any certificate.

Part A is done **once by us**. Part B is what **each customer** does (and what you do to test it).

---

## Part A: our side (once)

### A1. Create `edge.publishpdf.ai` in BigRock

`publishpdf.ai` uses BigRock's DNS servers, so this record goes in BigRock.

1. BigRock → **Domains** → `publishpdf.ai` → **Manage DNS** → **A Records** → **Add A Record**.
2. **Host name:** `edge` (only that: BigRock adds `.publishpdf.ai` itself).
3. **Destination IPv4:** `52.63.55.239` (the same server `api.publishpdf.ai` points to).
4. **TTL:** 1 hour. Save.

Check from any computer (it can take 5–30 minutes to show):

```bash
dig +short edge.publishpdf.ai
```

The answer must be `52.63.55.239`.

### A2. AWS security group

The server's security group must allow **TCP 80 and 443 from anywhere** (`0.0.0.0/0`). They are
probably open already, because `api.publishpdf.ai` works. Port 80 is needed too: certificates are
issued and http is redirected to https through it.

### A3. Settings in `backend/.env.prod` on the server

Set these values and leave everything else as it is:

```bash
PLATFORM_TARGET_HOSTNAME=edge.publishpdf.ai   # what customers point their CNAME at
VERIFY_PREFIX=publishpdf                      # TXT record name: _publishpdf.<their subdomain>
TLS_MODE=caddy                                # never "off" in production
EDGE_PROBE_ADDRESS=caddy:443                  # how the worker checks each customer's certificate
PUBLIC_SCHEME=https
PUBLIC_PORT_SUFFIX=
INTERNAL_API_TOKEN=<keep the existing value; it must not be empty>
```

- If `VERIFY_PREFIX` already has a different value and a customer has already added a TXT record,
  keep the old value. Changing it invalidates their record.
- If the API also still runs anywhere else (Railway, Vercel), set the same values there.

### A4. Run the report-site server

In `docker-compose.prod.yml`, add a `sites` service next to `api` and `worker`:

```yaml
  sites:
    build: ./backend
    env_file: backend/.env.prod
    command: >
      uvicorn app.public:app --host 0.0.0.0 --port 8080
      --proxy-headers --forwarded-allow-ips=*
    restart: always
    # no "ports": only Caddy talks to it, inside Docker's network
```

Caddy needs the `INTERNAL_API_TOKEN` and nothing else from the secrets. Create `caddy.env` next to
the compose file, holding only that one line:

```bash
echo "INTERNAL_API_TOKEN=<same value as in backend/.env.prod>" > caddy.env
chmod 600 caddy.env
```

Then, in the existing `caddy` service, add:

```yaml
    env_file: caddy.env
    depends_on: [api, sites]
```

### A5. Replace the server's `Caddyfile`

This keeps `api.publishpdf.ai` exactly as it is and adds customer domains. Caddy asks our app
before getting each certificate, so it only gets certificates for domains a customer has verified
(nobody can make it request certificates for random names).

```
{
	email admin@publishpdf.ai
	on_demand_tls {
		ask http://sites:8080/internal/tls-ask?token={$INTERNAL_API_TOKEN}
	}
}

# The API (unchanged)
api.publishpdf.ai {
	reverse_proxy api:8000
}

# Customers' report sites: any verified domain, certificate fetched on its first visit
https:// {
	tls {
		on_demand
	}
	encode zstd gzip
	reverse_proxy sites:8080 {
		header_up Host {host}
	}
	log {
		output file /var/log/caddy/sites.log
		format json
	}
}

http:// {
	redir https://{host}{uri} 308
}
```

Replace `admin@publishpdf.ai` with a mailbox you read: Let's Encrypt sends certificate warnings there.
This is the same setup as `infra/caddy/Caddyfile` in the repo, with the API block added.

### A6. Restart

```bash
docker compose -f docker-compose.prod.yml up -d --build --force-recreate api worker sites caddy
docker compose -f docker-compose.prod.yml ps
```

All four should be `running`. `--force-recreate` matters: the containers only read `.env.prod`
when they're recreated.

### A7. Check our side

```bash
# 1. the API still works
curl -s https://api.publishpdf.ai/healthz

# 2. the report-site server answers inside Docker
docker compose -f docker-compose.prod.yml exec caddy wget -qO- http://sites:8080/healthz

# 3. Caddy refuses certificates for names nobody verified (expect 404 "no")
docker compose -f docker-compose.prod.yml exec caddy \
  wget -qSO- "http://sites:8080/internal/tls-ask?domain=random.example.com&token=$(grep INTERNAL_API_TOKEN caddy.env | cut -d= -f2)"

# 4. the edge name resolves
dig +short edge.publishpdf.ai
```

If any of these fail, see *Troubleshooting* below before going on.

---

## Part B: a customer's domain (and your first test)

Test with a spare subdomain of **another** domain you control, for example `reports.intelidex.ai`.
Addresses under `publishpdf.ai` are refused, because that's the platform's own domain.
The workspace needs a plan that includes custom domains (the **Domain** page shows a lock otherwise).

### B1. Add the domain in the dashboard

Dashboard → **Domain** → enter `reports.yourcompany.com` → **Connect subdomain**. It shows two records: a
**CNAME** and a **TXT**, with a long code in the TXT value.

### B2. Find out where the domain's DNS is managed

```bash
dig +short NS yourcompany.com
```

- `dns1.bigrock.in` … → add the records in **BigRock**.
- `ns1.vercel-dns.com` … → the DNS is managed in **Vercel** (Vercel → Domains → your domain → DNS
  Records). Records added in BigRock are then ignored, which is a common reason nothing happens.
- Anything else (Cloudflare, GoDaddy, Route 53…) → add them there.

### B3. Add the two records (BigRock)

BigRock → **Domains** → your domain → **Manage DNS**.

| Tab | Host name (type only this) | Value |
| --- | --- | --- |
| **CNAME Records** | `reports` | `edge.publishpdf.ai` |
| **TXT Records** | `_publishpdf.reports` | `publishpdf-verify=…` (copy it exactly from the dashboard) |

- **BigRock adds your domain to the host name automatically.** Typing `reports.yourcompany.com`
  creates `reports.yourcompany.com.yourcompany.com` and the check never finds it.
- Remove any **A**, **AAAA** or other **CNAME** record already on `reports`: a CNAME can't share its
  name with other records.
- If `reports.yourcompany.com` was also added to a **Vercel project**, remove it there. Report
  sites are served by our AWS server, not by Vercel.

### B4. Check the records

```bash
dig +short CNAME reports.yourcompany.com            # expect: edge.publishpdf.ai.
dig +short TXT _publishpdf.reports.yourcompany.com  # expect: "publishpdf-verify=…"
```

Both usually show within 5–30 minutes (up to 48 hours in rare cases).

### B5. Wait for Live

The worker checks the domain automatically (or click **Check now**), and the Domain page shows the
steps: **Pending DNS → Verified → Issuing SSL → Live**. Issuing SSL takes a minute or two after
verification. A problem shows as **Needs attention** with the reason. Then open `https://reports.yourcompany.com`: the published reports load there,
and the old preview address redirects to it.

---

## Troubleshooting

| What the Domain page says | What to do |
| --- | --- |
| "The CNAME record … wasn't found" | Check B2 (right DNS provider?) and B3 (host name typed with the domain twice?). Run the `dig` in B4. |
| "… points to X, not to edge.publishpdf.ai" | Change the CNAME's value. If X mentions cloudflare, set the record to "DNS only" (grey cloud). |
| "The verification TXT record … wasn't found yet" | Host name must be `_publishpdf.reports` (with the underscore). Wait a few minutes and check B4. |
| "The TXT record … has a different value" | Copy the value again from the dashboard, with no spaces or quotes. |
| "Your domain's CAA records don't allow our certificate issuer" | Add a CAA record on the main domain: `0 issue "letsencrypt.org"`. |
| Stuck on **Issuing SSL** for more than 10 minutes | On the server: `docker compose -f docker-compose.prod.yml logs --tail=100 caddy`. Usually port 80/443 is closed (A2), `edge` doesn't resolve (A1), or the ask token doesn't match (A4). |
| **Live** but the browser shows a certificate error | `TLS_MODE` is still `off` somewhere (A3). Fix it, recreate the containers (A6), and the next check moves the domain back through Issuing SSL. |
