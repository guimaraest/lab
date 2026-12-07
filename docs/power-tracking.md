# Power tracking

Power records are stored as JSON Lines in `cli/power.log`. This file is the sole
input to `lab power report`; the report does not read historical usage from
system sensors or another database.

The collector prefers cumulative energy counters exposed by Linux powercap.
These commonly report CPU/package energy rather than whole-system consumption.
it can also read instantaneous power from Linux hwmon and, when `nvidia-smi` is
already installed, NVIDIA GPU board power. Generic hwmon sources are retained
for visibility but excluded from the combined subtotal because their scope
cannot be reliably identified; this avoids adding potentially overlapping
sensors. Counter readings are totaled by deltas; instantaneous readings are
integrated between samples.

The report's combined component subtotal is not wall power. It excludes
unobserved components and PSU conversion losses, and software sensors alone
cannot establish total AC input or be calibrated to it. A sensor's availability
depends on the host, driver, and permissions granted to the cron user.
Power commands use compact terminal panels and tables; displayed text is lowercase.

## Commands

```sh
python3 /path/to/lab/cli.py record periodic
python3 /path/to/lab/cli.py record shutdown
python3 /path/to/lab/cli.py record poweron
python3 /path/to/lab/cli.py power report
python3 /path/to/lab/cli.py power report --month 2026-11
```

The report month is UTC. The default report month is the current UTC month.

`record periodic` requires at least one readable supported sensor and fails
explicitly when none is available. The shutdown and poweron commands still
record their events when a sensor is unavailable; their measurements will be
empty. The next periodic sample after a recorded poweron establishes a new
counter baseline so a reboot reset is not counted as negative or fictitious
energy.

## Cron sampling

Add this line to the crontab for a user that can read the host's supported
power sensors:

```cron
* * * * * /usr/bin/python3 /path/to/lab/cli.py record periodic
```

This samples every minute. Frequent sampling is needed to integrate
instantaneous power readings and improves allocation at month boundaries;
cumulative energy counters still capture energy between samples. Replace
`/path/to/lab` with the repository's absolute path. The CLI writes directly to
`cli/power.log`; no crontab or cron configuration is installed by the CLI.

## systemd hooks

Create these unit files manually, replacing `/path/to/lab` with the repository's
absolute path.

`/etc/systemd/system/lab-record-poweron.service`:

```ini
[Unit]
Description=Record lab power-on event
After=local-fs.target

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /path/to/lab/cli.py record poweron

[Install]
WantedBy=multi-user.target
```

`/etc/systemd/system/lab-record-shutdown.service`:

```ini
[Unit]
Description=Record lab shutdown event
DefaultDependencies=no
Before=shutdown.target

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /path/to/lab/cli.py record shutdown

[Install]
WantedBy=shutdown.target
```

After creating or editing unit files, apply them manually with:

```sh
sudo systemctl daemon-reload
sudo systemctl enable lab-record-poweron.service lab-record-shutdown.service
```

The shutdown unit is ordered before `shutdown.target`, which systemd uses for
poweroff, halt, and reboot. Neither unit is installed or enabled automatically.
