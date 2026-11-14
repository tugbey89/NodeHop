#!/usr/bin/env bash
# Kept for older launchers: the Linux launcher now lives in platforms/linux/
exec "$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )/platforms/linux/run.sh" "$@"
