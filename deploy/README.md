# deploy/ — server settings for the performance update (perf-optimization)

Nothing in this folder is applied automatically. Every step has an undo.

| File | What it is |
|---|---|
| `nginx_pgpc_static.conf` | gzip + nginx serving `/static/` (images 7 days, CSS/JS 1 hour). Uploads still go through the app. |
| `gunicorn_service_line.txt` | the `ExecStart=` line with threads; worker count to be filled in from `nproc` / `free -m` |
| `optional_indexes.sql` | 3 optional additive indexes, each with its rollback line |

## Settings added by this update (all optional, in `.env`)

| Variable | Default | Meaning |
|---|---|---|
| `LIVE_DATA_CACHE_SECONDS` | `10` | how long the auto-refresh fingerprint is shared (0 = off) |
| `MAINTENANCE_CACHE_SECONDS` | `10` | how often the maintenance switch is re-read (0 = every request, as before) |
| `HOME_CACHE_SECONDS` | `60` | how long the public home page data is kept (0 = off) |
| `MISSED_EXAM_CHECK_SECONDS` | `300` | the "Did Not Attend" update runs at most every 5 min per worker (approved). `0` = every admin list load, as before |
| `DB_POOL_RECYCLE` | `280` | seconds before SQLAlchemy replaces an idle DB connection |

Any staff save clears the caches in every worker at once (file `instance/content_version.stamp`).

## 1. nginx (gzip + static files)

```bash
sudo cp /etc/nginx/sites-available/pgpc ~/pgpc_nginx_before_perf.conf        # backup
sudo nano /etc/nginx/sites-available/pgpc       # paste deploy/nginx_pgpc_static.conf inside server { }, above location /
sudo nginx -t && sudo systemctl reload nginx
curl -sI https://YOUR-DOMAIN/static/images/event.jpg | grep -iE "cache-control|expires"
curl -sI -H "Accept-Encoding: gzip" https://YOUR-DOMAIN/ | grep -i content-encoding
```
Undo:
```bash
sudo cp ~/pgpc_nginx_before_perf.conf /etc/nginx/sites-available/pgpc && sudo nginx -t && sudo systemctl reload nginx
```
If `nginx -t` reports a duplicate `gzip` line, your main `/etc/nginx/nginx.conf` already has
`gzip on;`: delete the `gzip on;` line from the snippet and keep the others.

## 2. gunicorn threads

See `gunicorn_service_line.txt`. Apply:
```bash
sudo cp /etc/systemd/system/pgpc.service ~/pgpc_service_before_perf.service   # backup
sudo systemctl edit --full pgpc                 # replace only the ExecStart= line
sudo systemctl daemon-reload && sudo systemctl restart pgpc && sudo systemctl status pgpc --no-pager
```
Undo:
```bash
sudo cp ~/pgpc_service_before_perf.service /etc/systemd/system/pgpc.service
sudo systemctl daemon-reload && sudo systemctl restart pgpc
```

## 3. Optional indexes

Read the top of `optional_indexes.sql` first (EXPLAIN on the clone, off-peak, mysqldump before).
