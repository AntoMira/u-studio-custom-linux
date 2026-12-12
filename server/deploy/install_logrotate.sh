#!/bin/bash
# Installs the daily log rotation and restarts the service (needs sudo).
set -e
DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
mkdir -p "$DIR/../logs"
# Create the log as this user: systemd would create it as root and logrotate (su zee) could not truncate it
touch "$DIR/../logs/streamdeck.log"
sudo install -D -m 644 "$DIR/streamdeck-log.conf" /etc/systemd/system/streamdeck.service.d/log.conf
sudo install -m 644 "$DIR/streamdeck.logrotate" /etc/logrotate.d/streamdeck
sudo systemctl daemon-reload
sudo systemctl restart streamdeck.service
echo "[INFO] Log: $(cd "$DIR/.." && pwd)/logs/streamdeck.log"
