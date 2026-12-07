"""Power usage recording and reports backed exclusively by power.log."""

import csv
import fcntl
import json
import math
import os
import re
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Protocol

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from cli.constants import CLI_ROOT

POWER_LOG = CLI_ROOT / "power.log"
SCHEMA_VERSION = 1
EVENTS = {"periodic", "shutdown", "poweron"}
POWER_INDIGO = "#6366F1"
POWER_INDIGO_FILL = "#818CF8"
POWER_INDIGO_LIGHT = "#A78BFA"


@dataclass(frozen=True)
class PowerReading:
    """A meter snapshot; implementors may provide cumulative joules or watts."""

    method: str
    domain: str
    energy_j: float | None = None
    max_energy_j: float | None = None
    power_w: float | None = None
    label: str | None = None
    scope: str = "component"
    include_in_total: bool = True


class PowerMeter(Protocol):
    """Interface for adding another power measurement backend."""

    def snapshot(self) -> Iterable[PowerReading]: ...


class LinuxPowercapMeter:
    """Read cumulative energy counters exposed by Linux powercap drivers."""

    method = "linux-powercap"

    def __init__(self, roots=None):
        self.roots = tuple(roots or (Path("/sys/class/powercap"), Path("/sys/class/power_cap")))

    def snapshot(self) -> list[PowerReading]:
        readings = []
        seen_counters = set()
        for root in self.roots:
            if not root.is_dir():
                continue
            try:
                controllers = list(root.iterdir())
            except OSError:
                continue
            for controller in controllers:
                if not controller.is_dir():
                    continue
                zones = [controller] if (controller / "energy_uj").is_file() else []
                if not zones:
                    try:
                        zones = [zone for zone in controller.iterdir() if zone.is_dir() and (zone / "energy_uj").is_file()]
                    except OSError:
                        continue
                for zone in zones:
                    energy_path = zone / "energy_uj"
                    counter_path = energy_path.resolve()
                    if counter_path in seen_counters:
                        continue
                    seen_counters.add(counter_path)
                    try:
                        energy_j = int(energy_path.read_text().strip()) / 1_000_000
                        max_path = zone / "max_energy_range_uj"
                        max_energy_j = int(max_path.read_text().strip()) / 1_000_000 if max_path.is_file() else None
                        label_path = zone / "name"
                        label = label_path.read_text().strip() if label_path.is_file() else zone.name
                    except (OSError, ValueError):
                        continue
                    try:
                        domain = zone.resolve().relative_to(root.resolve()).as_posix()
                    except ValueError:
                        domain = zone.resolve().as_posix()
                    readings.append(PowerReading(self.method, domain, energy_j, max_energy_j, label=label))
        return readings


class LinuxHwmonMeter:
    """Read instantaneous power values from Linux hwmon devices."""

    method = "linux-hwmon"

    def __init__(self, root=Path("/sys/class/hwmon")):
        self.root = Path(root)

    def snapshot(self) -> list[PowerReading]:
        readings = []
        if not self.root.is_dir():
            return readings
        try:
            devices = list(self.root.iterdir())
        except OSError:
            return readings

        seen_sensors = set()
        for device in devices:
            if not device.is_dir():
                continue
            try:
                device_name = (device / "name").read_text().strip()
                attributes = list(device.iterdir())
            except OSError:
                continue

            power_channels = {}
            for attribute in attributes:
                match = re.fullmatch(r"power(\d+)_(input|average)", attribute.name)
                if match:
                    channel, kind = match.groups()
                    power_channels.setdefault(channel, {})[kind] = attribute

            for channel, paths in power_channels.items():
                path = paths.get("average") or paths.get("input")
                if path is None:
                    continue
                sensor_path = path.resolve()
                if sensor_path in seen_sensors:
                    continue
                seen_sensors.add(sensor_path)
                try:
                    power_w = int(path.read_text().strip()) / 1_000_000
                    label_path = device / f"power{channel}_label"
                    label = label_path.read_text().strip() if label_path.is_file() else f"power{channel}"
                except (OSError, ValueError):
                    continue
                if not math.isfinite(power_w) or power_w < 0:
                    continue
                readings.append(
                    PowerReading(
                        self.method,
                        f"{device.resolve().as_posix()}/{label}",
                        power_w=power_w,
                        label=label,
                        scope="unclassified",
                        include_in_total=False,
                    )
                )
        return readings


class NvidiaSmiMeter:
    """Read NVIDIA GPU board power when the local nvidia-smi utility is available."""

    method = "nvidia-smi"
    query = "index,pci.bus_id,name,power.draw"

    def __init__(self, executable=None):
        self.executable = executable

    def snapshot(self) -> list[PowerReading]:
        executable = self.executable or shutil.which("nvidia-smi")
        if executable is None:
            return []
        try:
            result = subprocess.run(
                [
                    executable,
                    f"--query-gpu={self.query}",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            print(f"warning: could not read nvidia power telemetry: {error}".lower(), file=sys.stderr)
            return []
        if result.returncode != 0:
            detail = result.stderr.strip().lower() or f"exit status {result.returncode}"
            print(f"warning: could not read nvidia power telemetry: {detail}".lower(), file=sys.stderr)
            return []

        readings = []
        for row in csv.reader(result.stdout.splitlines(), skipinitialspace=True):
            if len(row) != 4:
                print("warning: ignoring malformed nvidia-smi power reading", file=sys.stderr)
                continue
            index, bus_id, name, power = (value.strip() for value in row)
            try:
                power_w = float(power)
            except ValueError:
                continue
            if not math.isfinite(power_w) or power_w < 0:
                continue
            readings.append(
                PowerReading(
                    self.method,
                    bus_id or index,
                    power_w=power_w,
                    label=name or f"GPU {index}",
                    scope="gpu-board",
                )
            )
        return readings


# Prefer counters; instantaneous GPU and hwmon sources are integrated between samples.
POWER_METERS: tuple[PowerMeter, ...] = (
    LinuxPowercapMeter(),
    LinuxHwmonMeter(),
    NvidiaSmiMeter(),
)


def collect_readings(meters=None):
    readings = []
    for meter in POWER_METERS if meters is None else meters:
        readings.extend(meter.snapshot())
    return readings


def _timestamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def _serialize_reading(reading):
    result = {key: value for key, value in asdict(reading).items() if value is not None}
    if reading.power_w is not None:
        result["power_w_kind"] = "instantaneous"
    return result


def _include_in_total(measurement):
    return measurement.get("include_in_total", True)


def _print_message(message, title="power"):
    Console().print(
        Panel(
            escape(message.lower()),
            title=f"[bold {POWER_INDIGO}]{title.lower()}[/bold {POWER_INDIGO}]",
            border_style=POWER_INDIGO_FILL,
            expand=False,
        )
    )


def _counter_delta(previous, current):
    old = previous.get("energy_j")
    new = current.get("energy_j")
    if old is None or new is None:
        return None
    if new >= old:
        return new - old
    maximum = current.get("max_energy_j") or previous.get("max_energy_j")
    if maximum and old >= maximum * 0.8 and new <= maximum * 0.2:
        return maximum - old + new
    return None


def _load_events(stream):
    events = []
    for line_number, line in enumerate(stream, 1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
            if not isinstance(event, dict):
                raise ValueError("each event must be a mapping")
            if event.get("schema_version") != SCHEMA_VERSION or event.get("event") not in EVENTS:
                raise ValueError("unknown power event schema or type")
            if not isinstance(event.get("timestamp"), str):
                raise ValueError("timestamp must be a string")
            _timestamp(event["timestamp"])
            if not isinstance(event.get("measurements"), list):
                raise ValueError("measurements must be a list")
            if any(not isinstance(measurement, dict) for measurement in event["measurements"]):
                raise ValueError("each measurement must be a mapping")
            if any(
                not isinstance(measurement.get("method"), str)
                or not isinstance(measurement.get("domain"), str)
                for measurement in event["measurements"]
            ):
                raise ValueError("each measurement requires method and domain strings")
            if any(
                "include_in_total" in measurement
                and not isinstance(measurement["include_in_total"], bool)
                for measurement in event["measurements"]
            ):
                raise ValueError("measurement include_in_total must be a boolean")
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as error:
            raise SystemExit(f"invalid power.log line {line_number}: {str(error).lower()}")
        events.append(event)
    return events


def read_power_log(path=POWER_LOG):
    if not path.exists():
        return []
    with path.open() as log_file:
        return _load_events(log_file)


def _last_measurement(events, method, domain):
    for event in reversed(events):
        for measurement in reversed(event["measurements"]):
            if measurement.get("method") == method and measurement.get("domain") == domain:
                return event, measurement
    return None, None


def _record_event(event_type, path=POWER_LOG, meters=None):
    readings = collect_readings(meters)
    if event_type == "periodic" and not readings:
        raise SystemExit(
            "no readable power sensors are available; check sensor permissions for the cron user "
            "and the host's supported powercap, hwmon, or GPU telemetry"
        )

    timestamp = datetime.now(timezone.utc).isoformat()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as log_file:
        fcntl.flock(log_file.fileno(), fcntl.LOCK_EX)
        log_file.seek(0)
        events = _load_events(log_file)
        measurements = [_serialize_reading(reading) for reading in readings]
        if event_type == "periodic":
            current_time = _timestamp(timestamp)
            for measurement in measurements:
                previous_event, previous = _last_measurement(
                    events, measurement["method"], measurement["domain"]
                )
                if previous is None or previous_event["event"] == "shutdown":
                    continue
                elapsed = (current_time - _timestamp(previous_event["timestamp"])).total_seconds()
                energy_delta = _counter_delta(previous, measurement)
                if elapsed > 0 and energy_delta is not None:
                    measurement["power_w"] = energy_delta / elapsed
                    measurement["power_w_kind"] = "interval-average"

        record = {
            "schema_version": SCHEMA_VERSION,
            "timestamp": timestamp,
            "event": event_type,
            "measurements": measurements,
        }
        log_file.seek(0, os.SEEK_END)
        log_file.write(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")
        log_file.flush()
        os.fsync(log_file.fileno())
        fcntl.flock(log_file.fileno(), fcntl.LOCK_UN)

    if event_type == "periodic":
        estimates = [
            item["power_w"]
            for item in measurements
            if item.get("power_w") is not None and _include_in_total(item)
        ]
        if estimates:
            _print_message(f"recorded power snapshot; observed component power: {sum(estimates):.1f} w")
        else:
            _print_message("recorded power snapshot; component power will be available after the next sample")
    else:
        _print_message(f"recorded system {event_type} event")


def cmd_record(args):
    _record_event(args.event)


def _month_bounds(year, month):
    start = datetime(year, month, 1, tzinfo=timezone.utc)
    end = datetime(year + (month == 12), 1 if month == 12 else month + 1, 1, tzinfo=timezone.utc)
    return start, end


def _overlap_fraction(start, end, target_start, target_end):
    duration = (end - start).total_seconds()
    if duration <= 0:
        return 0.0
    overlap_start = max(start, target_start)
    overlap_end = min(end, target_end)
    overlap = (overlap_end - overlap_start).total_seconds()
    return max(0.0, overlap / duration)


def monthly_energy(events, year, month):
    """Calculate measured joules from power.log intervals overlapping a UTC month."""
    target_start, target_end = _month_bounds(year, month)
    previous = {}
    totals = {}
    excluded_totals = {}
    interval_count = 0
    excluded_interval_count = 0

    for event in events:
        current_time = _timestamp(event["timestamp"])
        if event["event"] == "poweron":
            previous.clear()
        for measurement in event["measurements"]:
            key = (measurement.get("method"), measurement.get("domain"))
            prior = previous.get(key)
            if prior is not None:
                prior_event, prior_measurement = prior
                prior_time = _timestamp(prior_event["timestamp"])
                delta_j = _counter_delta(prior_measurement, measurement)
                supports_power_integration = (
                    prior_measurement.get("energy_j") is None
                    or measurement.get("energy_j") is None
                    or (
                        prior_measurement.get("power_w_kind") == "instantaneous"
                        and measurement.get("power_w_kind") == "instantaneous"
                    )
                )
                if delta_j is None and supports_power_integration:
                    old_w = prior_measurement.get("power_w")
                    new_w = measurement.get("power_w")
                    if old_w is not None and new_w is not None:
                        delta_j = (old_w + new_w) * 0.5 * (current_time - prior_time).total_seconds()
                fraction = _overlap_fraction(prior_time, current_time, target_start, target_end)
                if delta_j is not None and fraction:
                    method = measurement.get("method", "unknown")
                    if _include_in_total(measurement):
                        totals[method] = totals.get(method, 0.0) + delta_j * fraction
                        interval_count += 1
                    else:
                        excluded_totals[method] = excluded_totals.get(method, 0.0) + delta_j * fraction
                        excluded_interval_count += 1
            previous[key] = (event, measurement)
        if event["event"] == "shutdown":
            previous.clear()

    return totals, excluded_totals, interval_count, excluded_interval_count


def report_month(month, path=POWER_LOG):
    try:
        year, month_number = (int(part) for part in month.split("-", 1))
        datetime(year, month_number, 1)
    except (ValueError, TypeError):
        raise SystemExit("month must use yyyy-mm format")

    events = read_power_log(path)
    totals, excluded_totals, intervals, excluded_intervals = monthly_energy(events, year, month_number)
    console = Console()
    if not totals and not excluded_totals:
        _print_message("no measurable power intervals recorded in power.log for this month", "power report")
        return

    summary = Table(box=None, show_header=False, padding=(0, 1), expand=False)
    summary.add_column("label", style="bold", no_wrap=True)
    summary.add_column("value")
    summary.add_row("month", f"{year:04d}-{month_number:02d} (utc)")
    if totals:
        summary.add_row(
            "observed component subtotal",
            f"{sum(totals.values()) / 3_600_000:.3f} kwh across {intervals} intervals",
        )
    console.print(
        Panel(
            summary,
            title=f"[bold {POWER_INDIGO}]power report[/bold {POWER_INDIGO}]",
            border_style=POWER_INDIGO_FILL,
            expand=False,
        )
    )

    sources = Table(box=None, show_header=True, header_style=POWER_INDIGO_LIGHT, padding=(0, 1), expand=False)
    sources.add_column("source", no_wrap=True)
    sources.add_column("energy", no_wrap=True)
    sources.add_column("status", no_wrap=True)
    for method, energy_j in sorted(totals.items()):
        sources.add_row(escape(str(method).lower()), f"{energy_j / 3_600_000:.3f} kwh", "included")
    if excluded_totals:
        for method, energy_j in sorted(excluded_totals.items()):
            sources.add_row(
                escape(str(method).lower()),
                f"{energy_j / 3_600_000:.3f} kwh",
                "unclassified; excluded",
            )
    if sources.row_count:
        console.print(
            Panel(
                sources,
                title=f"[bold {POWER_INDIGO_LIGHT}]sensor breakdown[/bold {POWER_INDIGO_LIGHT}]",
                border_style=POWER_INDIGO_LIGHT,
                expand=False,
            )
        )
    note = (
        "not whole-system wall energy: unobserved components and psu conversion losses are not included. "
        "unclassified readings are excluded to avoid double-counting."
    )
    if excluded_totals:
        note += f" unclassified readings cover {excluded_intervals} intervals."
    console.print(
        Panel(
            note,
            title=f"[bold {POWER_INDIGO}]limitations[/bold {POWER_INDIGO}]",
            border_style=POWER_INDIGO_FILL,
            expand=False,
        )
    )


def cmd_power_report(args):
    month = args.month or datetime.now(timezone.utc).strftime("%Y-%m")
    report_month(month)
