# Lab

This repository contains independent Docker Compose projects. `config.yaml` is
the only service registry; every immediate subdirectory with a
`docker-compose.yml` has one boolean entry under `services`. Enabled projects
are included in commands that omit a service name. A disabled project can
still be targeted by name.

Each project reads its local `.env` file. Use the matching `.env.example` as a
blank template and keep `.env` files private.

## CLI

Run `./cli.py` (or install/symlink it as `lab`) from any directory:

```text
lab up [service] [Compose options]
lab down [service] [Compose options]
lab restart [service] [Compose options]
```

Examples:

```sh
lab up -d --build
lab up nextcloud -d
lab down jellyfin
lab restart servarr
```

Attached `up` starts projects sequentially, then streams their logs together
with project name prefixes. Detached `up` leaves containers running without
attaching to logs. Operations continue after project failures and return a
nonzero status if any project fails. CLI activity is recorded in `lab.log`.
