#!/usr/bin/env python3

from __future__ import annotations

import argparse
import logging
from pathlib import Path
import shlex
import subprocess
import sys
import threading

ROOT = Path(__file__).resolve().parent
CONFIG = ROOT / "config.yaml"
LOG = ROOT / "lab.log"


def load_services() -> dict[str, bool]:
    """Read the deliberately small services mapping in config.yaml."""
    services: dict[str, bool] = {}
    in_services = False
    for number, raw in enumerate(CONFIG.read_text().splitlines(), 1):
        line = raw.split("#", 1)[0].rstrip()
        if not line:
            continue
        if not raw.startswith((" ", "\t")):
            if line == "services:":
                in_services = True
                continue
            in_services = False
        if in_services:
            if not line.startswith("  ") or ":" not in line:
                raise ValueError(f"invalid service entry at {CONFIG}:{number}")
            name, value = (part.strip() for part in line.strip().split(":", 1))
            if not name or value not in {"true", "false"}:
                raise ValueError(f"invalid service entry at {CONFIG}:{number}")
            services[name] = value == "true"
    return services


def projects() -> dict[str, Path]:
    registered = load_services()
    found = {
        path.parent.name: path.parent
        for path in ROOT.glob("*/docker-compose.yml")
        if path.parent.is_dir()
    }
    unknown = sorted(set(registered) - set(found))
    if unknown:
        raise ValueError("config.yaml lists missing Compose projects: " + ", ".join(unknown))
    unregistered = sorted(set(found) - set(registered))
    if unregistered:
        raise ValueError("config.yaml is missing Compose projects: " + ", ".join(unregistered))
    return {name: found[name] for name in registered}


def logger() -> logging.Logger:
    log = logging.getLogger("lab")
    log.setLevel(logging.INFO)
    if not log.handlers:
        handler = logging.FileHandler(LOG)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(handler)
    return log


def compose_command(directory: Path, operation: str, flags: list[str], service: str | None = None) -> list[str]:
    command = [
        "docker", "compose",
        "--project-name", directory.name,
        "--file", "docker-compose.yml",
        "--env-file", str(directory / ".env"),
        operation,
    ]
    command.extend(flags)
    if service:
        command.append(service)
    return command


def run_operation(operation: str, requested: str | None, flags: list[str]) -> int:
    log = logger()
    available = projects()
    if requested:
        if requested not in available:
            print(f"lab: unknown service '{requested}'", file=sys.stderr)
            return 2
        selected = {requested: available[requested]}
    else:
        enabled = load_services()
        selected = {name: path for name, path in available.items() if enabled[name]}
    if not selected:
        print("lab: no enabled services found", file=sys.stderr)
        return 1

    detached = "-d" in flags or "--detach" in flags or operation == "down"
    failures: list[str] = []
    started: list[tuple[str, Path]] = []
    for name, directory in selected.items():
        cmd = compose_command(directory, operation, flags)
        log.info("operation=%s service=%s command=%s", operation, name, shlex.join(cmd))
        print(f"[{name}] {operation}", flush=True)
        try:
            if operation == "up" and not detached:
                # Start and verify each project in order. Logs are attached after all
                # startup operations complete so every project can stream together.
                internal = [flag for flag in flags if flag not in {"-d", "--detach"}]
                cmd = compose_command(directory, "up", [*internal, "--detach"])
                result = subprocess.run(cmd, cwd=directory, check=False, capture_output=True, text=True)
                for output_line in (result.stdout + result.stderr).splitlines():
                    print(f"{name:<9} | {output_line}", flush=True)
                if result.returncode == 0:
                    started.append((name, directory))
            else:
                result = subprocess.run(cmd, cwd=directory, check=False)
            if result.returncode:
                failures.append(name)
                log.error("operation=%s service=%s exit_code=%d", operation, name, result.returncode)
            else:
                log.info("operation=%s service=%s result=success", operation, name)
        except OSError as exc:
            failures.append(name)
            log.exception("operation=%s service=%s failed", operation, name)
            print(f"[{name}] {exc}", file=sys.stderr)

    if operation == "up" and not detached and started:
        stream_logs(started, flags, log, failures)
    if failures:
        print("lab: failed services: " + ", ".join(failures), file=sys.stderr)
        return 1
    return 0


def stream_logs(started: list[tuple[str, Path]], flags: list[str], log: logging.Logger, failures: list[str]) -> None:
    processes: list[tuple[str, subprocess.Popen[str]]] = []

    def read_output(name: str, process: subprocess.Popen[str]) -> None:
        assert process.stdout is not None
        for line in iter(process.stdout.readline, ""):
            if line:
                print(f"{name:<9} | {line.rstrip()}", flush=True)
        code = process.wait()
        if code:
            failures.append(name)
            log.error("operation=logs service=%s exit_code=%d", name, code)

    try:
        for name, directory in started:
            cmd = compose_command(directory, "logs", ["--follow", "--no-color", *[f for f in flags if f.startswith("--since=")]])
            log.info("operation=logs service=%s command=%s", name, shlex.join(cmd))
            process = subprocess.Popen(cmd, cwd=directory, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
            processes.append((name, process))
        threads = [threading.Thread(target=read_output, args=item, daemon=True) for item in processes]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    except KeyboardInterrupt:
        log.info("operation=logs result=interrupted")
    finally:
        for _, process in processes:
            if process.poll() is None:
                process.terminate()
        for _, process in processes:
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()


def main() -> int:
    parser = argparse.ArgumentParser(prog="lab", description="Run Docker Compose projects from this repository.")
    parser.add_argument("operation", choices=("up", "down", "restart"))
    parser.add_argument("service", nargs="?", help="enabled Compose project name")
    args, flags = parser.parse_known_args()
    try:
        return run_operation(args.operation, args.service, flags)
    except (OSError, ValueError) as exc:
        print(f"lab: {exc}", file=sys.stderr)
        logger().error("operation=%s failed: %s", args.operation, exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
