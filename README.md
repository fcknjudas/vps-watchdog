# vps-watchdog

Lightweight health checks for a Linux VPS with Telegram alerts.

It checks disk, memory, load per CPU, and systemd services. It sends one alert
when a check goes bad, respects a cooldown, and sends a recovery message when
the check comes back. No dependencies outside the Python standard library.

## Why

Most monitoring stacks are heavier than the box they watch. This is one script
you can run from cron or a systemd timer, with a JSON config and a small state
file.

## Quick start

```sh
git clone https://github.com/fcknjudas/vps-watchdog.git
cd vps-watchdog
cp config.example.json config.json
chmod 600 config.json
# edit config.json: Telegram token/chat id, thresholds, services
python3 watchdog.py --dry-run
```

Example output:

```text
vps-watchdog on vps at 2026-12-03 12:00:00 UTC
  [OK   ] / is 42.1% full (warn at 85%)
  [OK   ] memory is 38.4% used (warn at 90%)
  [OK   ] load is 0.12 per CPU (warn at 2.00)
  [OK   ] nginx is active
No state changes.
```

Run it for real:

```sh
python3 watchdog.py
```

`--json` prints machine-readable output. `--dry-run` never sends Telegram and
never writes state.

## Config

```json
{
  "disk": { "paths": ["/"], "warn_percent": 85 },
  "memory": { "warn_percent": 90 },
  "load": { "warn_per_cpu": 2.0 },
  "services": ["nginx", "docker"],
  "telegram": { "bot_token": "", "chat_id": "" },
  "state_file": "state.json",
  "cooldown_minutes": 180
}
```

Environment variables `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` override the
config. Keep `config.json` private: it contains the bot token.

## Cron

```cron
*/5 * * * * cd /opt/vps-watchdog && /usr/bin/python3 watchdog.py >> watchdog.log 2>&1
```

## systemd timer

See `systemd/vps-watchdog.service` and `systemd/vps-watchdog.timer`:

```sh
sudo cp systemd/vps-watchdog.* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now vps-watchdog.timer
```

## Tests

```sh
python3 -m unittest discover -s tests -v
```

## Exit codes

- `0` — all checks passed (skipped checks do not fail the run)
- `1` — at least one check is in alert
- `2` — config or runtime error

## License

MIT
