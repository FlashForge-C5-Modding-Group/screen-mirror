#!/bin/sh
for py in /usr/data/python-hf/bin/python3 /opt/bin/python3 /usr/data/opencreator/klipper/klippy-env/bin/python python3; do
    command -v "$py" >/dev/null 2>&1 && exec "$py" -u "$(dirname "$0")/screen_mirror.py"
done
echo "screen-mirror: no Python found"
exit 1
