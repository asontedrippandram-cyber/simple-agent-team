#!/bin/bash
set -eu
cd -P -- "$(dirname "$0")"
exec python3 -B -m duet_core.launcher stop
