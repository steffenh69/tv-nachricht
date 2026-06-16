#!/bin/bash
cd "$(dirname "$0")"
./venv/bin/python app.py &
echo $! > .pid
echo "TV Nachricht gestartet auf http://localhost:5053 (PID: $!)"
