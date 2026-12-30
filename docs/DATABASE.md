# The database

Production (`scores`) and staging (`scores_staging`) are two databases in one MySQL 9.7 container,
`gdg-mysql`, on the same VPS as both Backends. It moved there from Oracle Cloud's MySQL on
30 December 2026. On the old server 18% of production's requests waited 1 to 10 seconds: it delays new
connections after repeated failed logins, and failed logins never stopped arriving.

| | |
|---|---|
| Files on the VPS | `~/gdg-mysql`: `docker-compose.yml`, `data/`, the scripts that did the move |
| Address | `127.0.0.1:3306` on the VPS. Nothing outside it can connect |
| Users | `gdg_prod` and `gdg_staging` own one database each, `gdg_backup` only reads `scores` |
| Passwords | Infisical `prod`, path `/DB`, names starting with `GDG_MYSQL_` |
| After a reboot | the container starts by itself |

Keep the `127.0.0.1:` in the compose file's `ports`. Docker opens published ports past the firewall, so
without it the database is on the internet.

The image is pinned. A newer one upgrades the files in `data/` when it starts, and MySQL can't undo
that, so take a dump first. Stay on 9.x until Databasus, which takes the backups, supports newer.

## Connecting

```bash
ssh oracle2 '~/gdg-mysql/root-sql.sh scores -e "SELECT COUNT(*) FROM members"'   # as root
ssh -N -L 13306:127.0.0.1:3306 oracle2     # then use 127.0.0.1:13306 from your machine
uv run python scripts/run_local_DB.py --source staging   # a copy on your machine
```

`oracle2` is an SSH alias for the VPS. Without one, see [LOGGING.md](LOGGING.md).

## Backups

Databasus dumps `scores` every 6 hours, encrypted, to R2. It keeps 7 daily, 4 weekly and 3 monthly
dumps. It connects through SSH with a key that can open `127.0.0.1:3306` on the VPS and do nothing
else. Never remove the database from Databasus: that deletes its dumps. Staging has no backup.

The container keeps no binary log, so a restore goes back to the last dump, up to 6 hours.

## Going back to the old server

The old server still has everything up to the move, and nothing since. Its addresses are in Infisical
`prod`, `/DB`: `OCI_OLD_DATABASE_URL_PROD` and `OCI_OLD_DATABASE_URL_STAGING`. Going back loses every
write since the move unless you copy them back first, and that replaces the old server's copy. The
steps, on the VPS, for production:

1. `pm2 stop GDG-backend`
2. Dump the old server's copy and keep it:
   `cd ~/gdg-mysql && tools/bin/python move.py dump prod work/old-before-return.sql`
3. Copy today's data to it: `tools/bin/python move.py return prod`. It dumps `gdg-mysql`, loads the
   dump into the old server and compares the two, table by table. Stop if it reports a difference.
4. In Infisical `prod`, `/admin-backend`, set `DATABASE_URL` to `OCI_OLD_DATABASE_URL_PROD`.
5. Run the Backend's deploy workflow on `main`. It starts the API with the new address.
6. Point Databasus's `scores-production` job at the old server.

A release that migrated the database since the move is fine: the copy carries its tables too.
