#!/usr/bin/env python3
"""vps-watchdog: lightweight Linux VPS health checks with Telegram alerts."""

from __future__ import annotations

import argparse
import html
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

DEFAULT_CONFIG = "config.json"
DEFAULT_STATE = "state.json"
DEFAULT_COOLDOWN_MIN = 180


@dataclass
class CheckResult:
    name: str
    ok: bool
    value: float
    threshold: float
    message: str
    skipped: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def now_ts() -> float:
    return time.time()


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def load_config(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as handle:
        cfg = json.load(handle)
    if not isinstance(cfg, dict):
        raise ValueError("config must be a JSON object")
    return cfg


def check_disk(paths: Iterable[str], warn_percent: float) -> List[CheckResult]:
    results: List[CheckResult] = []
    for path in paths:
        try:
            usage = shutil.disk_usage(path)
        except OSError as exc:
            results.append(
                CheckResult(
                    f"disk:{path}",
                    False,
                    0.0,
                    warn_percent,
                    f"cannot stat {path}: {exc}",
                    skipped=True,
                )
            )
            continue
        percent = (usage.used / usage.total * 100) if usage.total else 0.0
        results.append(
            CheckResult(
                f"disk:{path}",
                percent < warn_percent,
                round(percent, 1),
                warn_percent,
                f"{path} is {percent:.1f}% full (warn at {warn_percent:.0f}%)",
            )
        )
    return results


def read_meminfo(path: str = "/proc/meminfo") -> Dict[str, int]:
    data: Dict[str, int] = {}
    with open(path, "r", encoding="utf-8") as handle:
        for line in handle:
            key, _, rest = line.partition(":")
            parts = rest.strip().split()
            if parts and parts[0].isdigit():
                data[key] = int(parts[0])
    return data


def check_memory(warn_percent: float, meminfo_path: str = "/proc/meminfo") -> CheckResult:
    try:
        info = read_meminfo(meminfo_path)
        total = info.get("MemTotal", 0)
        available = info.get("MemAvailable", info.get("MemFree", 0))
        if total <= 0:
            raise ValueError("MemTotal missing")
        percent = (total - available) / total * 100
        return CheckResult(
            "memory",
            percent < warn_percent,
            round(percent, 1),
            warn_percent,
            f"memory is {percent:.1f}% used (warn at {warn_percent:.0f}%)",
        )
    except (OSError, ValueError) as exc:
        return CheckResult(
            "memory", False, 0.0, warn_percent, f"cannot read memory: {exc}", skipped=True
        )


def check_load(
    warn_per_cpu: float,
    load1: Optional[float] = None,
    cpu_count: Optional[int] = None,
) -> CheckResult:
    try:
        load = os.getloadavg()[0] if load1 is None else load1
        cpus = (os.cpu_count() or 1) if cpu_count is None else cpu_count
        per_cpu = load / max(cpus, 1)
        return CheckResult(
            "load",
            per_cpu < warn_per_cpu,
            round(per_cpu, 2),
            warn_per_cpu,
            f"load is {per_cpu:.2f} per CPU (warn at {warn_per_cpu:.2f})",
        )
    except (OSError, AttributeError) as exc:
        return CheckResult(
            "load", False, 0.0, warn_per_cpu, f"cannot read load: {exc}", skipped=True
        )


def check_services(services: Iterable[str]) -> List[CheckResult]:
    results: List[CheckResult] = []
    for name in services:
        try:
            proc = subprocess.run(
                ["systemctl", "is-active", name],
                capture_output=True,
                text=True,
                timeout=5,
            )
            state = proc.stdout.strip() or "unknown"
            ok = state == "active"
            results.append(
                CheckResult(
                    f"service:{name}",
                    ok,
                    1.0 if ok else 0.0,
                    1.0,
                    f"{name} is {state}",
                )
            )
        except FileNotFoundError:
            results.append(
                CheckResult(
                    f"service:{name}", False, 0.0, 1.0, "systemctl not found", skipped=True
                )
            )
        except subprocess.SubprocessError as exc:
            results.append(
                CheckResult(
                    f"service:{name}",
                    False,
                    0.0,
                    1.0,
                    f"systemctl failed: {exc}",
                    skipped=True,
                )
            )
    return results


def load_state(path: str) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            state = json.load(handle)
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(path: str, state: Dict[str, Any]) -> None:
    target = Path(path)
    if str(target.parent) not in ("", "."):
        target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(state, handle, indent=2, sort_keys=True)
    os.replace(tmp, target)


def decide_actions(
    results: Iterable[CheckResult],
    state: Dict[str, Any],
    now: float,
    cooldown_seconds: int,
) -> Tuple[List[Tuple[str, CheckResult]], Dict[str, Any]]:
    actions: List[Tuple[str, CheckResult]] = []
    new_state: Dict[str, Any] = dict(state)

    for result in results:
        if result.skipped:
            continue

        previous = state.get(result.name, {})
        previous_status = previous.get("status")
        last_alert = float(previous.get("last_alert", 0) or 0)

        if not result.ok:
            should_alert = previous_status != "alert" or (now - last_alert) >= cooldown_seconds
            if should_alert:
                actions.append(("alert", result))
                new_state[result.name] = {
                    "status": "alert",
                    "last_alert": now,
                    "message": result.message,
                }
            else:
                new_state[result.name] = {
                    **previous,
                    "status": "alert",
                    "message": result.message,
                }
        else:
            if previous_status == "alert":
                actions.append(("recovery", result))
            new_state[result.name] = {
                "status": "ok",
                "last_alert": last_alert,
                "message": result.message,
            }

    return actions, new_state


def send_telegram(token: str, chat_id: str, text: str, timeout: int = 10) -> None:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = urllib.parse.urlencode(
        {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": "true",
        }
    ).encode()
    request = urllib.request.Request(url, data=payload, method="POST")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read().decode("utf-8", "replace")
    if '"ok":true' not in body:
        raise RuntimeError(f"Telegram API error: {body[:200]}")


def format_message(actions: Iterable[Tuple[str, CheckResult]], hostname: str) -> str:
    lines = [f"<b>vps-watchdog</b> on <code>{html.escape(hostname)}</code>"]
    for kind, result in actions:
        icon = "🔴" if kind == "alert" else "🟢"
        lines.append(f"{icon} {html.escape(result.message)}")
    return "\n".join(lines)


def collect_results(cfg: Dict[str, Any]) -> List[CheckResult]:
    results: List[CheckResult] = []

    disk_cfg = cfg.get("disk")
    if isinstance(disk_cfg, dict):
        results.extend(
            check_disk(
                disk_cfg.get("paths", ["/"]),
                float(disk_cfg.get("warn_percent", 85)),
            )
        )

    memory_cfg = cfg.get("memory")
    if isinstance(memory_cfg, dict):
        results.append(check_memory(float(memory_cfg.get("warn_percent", 90))))

    load_cfg = cfg.get("load")
    if isinstance(load_cfg, dict):
        results.append(check_load(float(load_cfg.get("warn_per_cpu", 2.0))))

    services = cfg.get("services")
    if isinstance(services, list) and services:
        results.extend(check_services([str(name) for name in services]))

    return results


def run(config_path: str, dry_run: bool = False, as_json: bool = False) -> int:
    cfg = load_config(config_path)
    results = collect_results(cfg)

    state_path = str(cfg.get("state_file", DEFAULT_STATE))
    cooldown = int(cfg.get("cooldown_minutes", DEFAULT_COOLDOWN_MIN)) * 60
    state = load_state(state_path)
    actions, new_state = decide_actions(results, state, now_ts(), cooldown)
    hostname = socket.gethostname()

    if as_json:
        print(
            json.dumps(
                {
                    "hostname": hostname,
                    "results": [result.to_dict() for result in results],
                    "actions": [
                        {"type": kind, "check": result.name, "message": result.message}
                        for kind, result in actions
                    ],
                },
                indent=2,
            )
        )
    else:
        print(f"vps-watchdog on {hostname} at {iso(now_ts())}")
        for result in results:
            status = "SKIP" if result.skipped else ("OK" if result.ok else "ALERT")
            print(f"  [{status:5}] {result.message}")
        if actions:
            print("\nActions:")
            for kind, result in actions:
                print(f"  {kind}: {result.message}")
        else:
            print("\nNo state changes.")

    if actions and not dry_run:
        telegram = cfg.get("telegram", {})
        token = os.environ.get("TELEGRAM_BOT_TOKEN") or telegram.get("bot_token", "")
        chat_id = os.environ.get("TELEGRAM_CHAT_ID") or telegram.get("chat_id", "")
        if token and chat_id:
            send_telegram(token, chat_id, format_message(actions, hostname))
            print("Telegram alert sent.")
        else:
            print("Telegram credentials not configured; alert not sent.", file=sys.stderr)
        save_state(state_path, new_state)
    elif actions and dry_run:
        print("Dry run: state not saved, Telegram not sent.")

    return 0 if all(result.ok or result.skipped for result in results) else 1


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Lightweight VPS health checks with Telegram alerts."
    )
    parser.add_argument(
        "--config",
        default=os.environ.get("WATCHDOG_CONFIG", DEFAULT_CONFIG),
        help="path to config.json (default: %(default)s)",
    )
    parser.add_argument("--dry-run", action="store_true", help="do not send or save state")
    parser.add_argument("--json", action="store_true", help="print machine-readable output")
    args = parser.parse_args(argv)

    try:
        return run(args.config, args.dry_run, args.json)
    except (OSError, ValueError) as exc:
        print(f"vps-watchdog: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
