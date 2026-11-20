# Sandbox edition — one-click deploy without systemd

For persistent Linux boxes that have SSH but **no systemd** — e.g. an
Altare Sandbox (Ubuntu 24.04, 6 GiB RAM / 1.5 CPU / 10 GiB disk). The
home-VM deployment (`deploy.sh` + systemd units + watchdog timers) does
not work there; this folder is the equivalent that does.

## Quick start

```bash
# on the sandbox, inside a copy of this repo (code only, no data files)
# 1) provide credentials — either put real files at env/<project>.env
#    in the copy before uploading it, or edit each <project>/.env after
#    the first run creates stubs from the .env.example files
bash sandbox/deploy_sandbox.sh
python3 sandbox/sandbox_ctl.py status
```

`deploy_sandbox.sh` checks python3/curl, vendors `shared/common.py`
into every project, installs `.env` files (never overwrites an existing
one), disables the local NLLB translation fallback when the model is not
on the box, then starts the fleet. `NO_START=1 ./sandbox/deploy_sandbox.sh`
prepares everything without launching.

## How the fleet runs without systemd

`sandbox/sandbox_ctl.py` replaces both systemd layers:

| Home VM (systemd) | Sandbox |
| --- | --- |
| `Restart=always` services (polymarket-monitor, breaking-alert, first-shock-detector) | restart wrapper in `sandbox_ctl.py` (relaunch 5 s after exit, backoff after >20 restarts/hour) |
| systemd timers (web3-radar, global-deal-hunter, market-calendar, etf-flow-tracker) | built-in scheduler ticking in **Asia/Shanghai** time; same slots as the timers, incl. the 09:45 / 11:15 dedup-safe catch-ups; fired slots are recorded so a restart never double-fires |
| watchdog timers (log-staleness) | not ported — the restart wrapper covers crashes; check `sandbox_ctl.py status` if a daemon looks stuck |

Commands: `start | stop | restart | status | next | run-once <project>`
(`run-once` is a real run — it pushes to Telegram).

State and logs live in `.sandbox-runtime/` (pid files, scheduler state,
wrapper/scheduler stdout). Each project keeps its own `logs.txt` and
`data/store.db` in its directory, exactly as on the home VM.

## Sandbox-specific behaviour

- **Processes do not survive a sandbox reboot.** There is no init
  system to hook into; re-run `./sandbox/deploy_sandbox.sh` after any
  restart. Logging out of SSH is fine (everything is detached with
  `setsid`/`nohup` semantics).
- **Fresh databases.** The repo carries no data files, so every project
  builds a fresh `data/store.db` on first run. By design the daemons
  seed their "seen" state on the first run instead of flooding old
  items; global-deal-hunter pushes its ≤48 h seed stock once.
  market-calendar's `data/seed.json` and etf-flow-tracker's
  `data/seed.db` are deployment-local: copy them over manually if you
  want the historical seed, otherwise both projects warn and continue.
- **Translation:** MyMemory is primary everywhere. The local NLLB model
  (~835 MB at `~/workspace/translate-local`) is *not* part of this repo;
  without it the deploy script sets `TRANSLATE_LOCAL_FALLBACK=0`. To use
  the local fallback on the sandbox, copy `translate-local/` over and
  remove that line from each `.env`.
- **Disk:** the whole fleet + fresh DBs fits in ~1 GB; the 10 GiB
  sandbox disk is fine as long as the translation model stays off.

## Migration warning

Never run the same project on the home VM and the sandbox at the same
time — both would push to the same Telegram chat (duplicates) and race
their dedup state. Migrate one project at a time: start it on the
sandbox, verify a real push, then stop/disable it on the home VM.
