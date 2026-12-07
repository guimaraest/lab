# lab

repo for compose files

## homelab structure

the homelab structure is declarated in docker and config files that encapsulate its behaviour to a single repo

`~/lab` folder in the server  
https://github.com/guimaraest/lab

some files are left uncommited:

- volumes
- .env
- service data and config

## networking

both the server and client have this setup:

- ufw and ufw-docker enabled
- ufw set to deny incoming
- fail2ban on ssh
- unattended-upgrades & apt-listchanges enabled

server has a single port open to lan for ssh (tcp), it is not 22  
the client has an ssh key into server, client has ssh configured but disabled (only one way control)

> client --> server

the lab will use a cloudflare tunnel to expose its services like nextcloud to the domain

minecraft uses its own tunneling service, playit.gg

## lab cli

custom python cli for managing homelab, the entrypoint is cli.py.

```text
lab up [BEAKER] [--build] [--logs] [-d | --detach] [--tolerance low|high]
lab run [BEAKER] [--build] [--logs] [-d | --detach] [--tolerance low|high]
lab restart [BEAKER] [--build] [--logs] [-d | --detach] [--tolerance low|high]
lab down [BEAKER]
lab test [BEAKER]

lab beaker <BEAKER> {status|up|down|restart|listen|attach|test|flag}
lab beaker <BEAKER> up [--build] [--logs] [-d | --detach] [--tolerance low|high]
lab beaker <BEAKER> restart [--build] [--logs] [-d | --detach] [--tolerance low|high]
lab beaker <BEAKER> attach [SERVICE]
lab beaker <BEAKER> flag autostart {true|false}
```

## automation

the homelab uses cron and systemd to automate periodic tasks and record system lifecycle events.

### cron

scheduled tasks are declared in `/etc/crontab`.

| schedule | user | command | purpose |
|---|---|---|---|
| every hour | `<user>` | `cli.py status --save-log` | collect and save lab status |
| every minute | `<user>` | `cli.py record periodic` | record power sensor readings |
| daily at 04:00 | `<user>` | `cli.py restart --tolerance=high` | restart lab services |

example configuration:

```cron
0 * * * * <user> /usr/bin/python3 <lab-directory>/cli.py status --save-log
* * * * * <user> /usr/bin/python3 <lab-directory>/cli.py record periodic
0 4 * * * <user> /usr/bin/python3 <lab-directory>/cli.py restart --tolerance=high
```

cron runs independently of user sessions.

### systemd

systemd manages system lifecycle events that cannot reliably be handled by cron.

two custom oneshot services are installed under `/etc/systemd/system/`.

**lab-record-poweron.service**

runs during system boot, after local filesystems are mounted.

```ini
[Unit]
Description=Record lab power-on event
After=local-fs.target

[Service]
Type=oneshot
User=<user>
ExecStart=/usr/bin/python3 <lab-directory>/cli.py record poweron

[Install]
WantedBy=multi-user.target
```

**lab-record-shutdown.service**

runs during an orderly system shutdown.

```ini
[Unit]
Description=Record lab shutdown event
DefaultDependencies=no
Before=shutdown.target

[Service]
Type=oneshot
User=<user>
ExecStart=/usr/bin/python3 <lab-directory>/cli.py record shutdown

[Install]
WantedBy=shutdown.target
```

enable the services:

```bash
sudo systemctl daemon-reload
sudo systemctl enable lab-record-poweron.service
sudo systemctl enable lab-record-shutdown.service
```

### power logging

the `lab record` command appends power meter snapshots and lifecycle events to `cli/power.log`.

available commands:

```bash
lab record periodic
lab record poweron
lab record shutdown
```

- `periodic`: records a power meter snapshot.
- `poweron`: records a system boot event.
- `shutdown`: records an orderly shutdown event.

timestamps are stored in utc.

### maintenance

inspect scheduled cron jobs:

```bash
sudo cat /etc/crontab
sudo ls -lah /etc/cron.d/
```

inspect systemd services:

```bash
systemctl status lab-record-poweron.service
systemctl status lab-record-shutdown.service
```

inspect execution logs:

```bash
journalctl -u lab-record-poweron.service
journalctl -u lab-record-shutdown.service
```

reload systemd after modifying service files:

```bash
sudo systemctl daemon-reload
```

**limitations:** shutdown events are only recorded when systemd performs an orderly shutdown. sudden power loss cannot execute the shutdown service. power-on events are recorded on the next successful boot.
