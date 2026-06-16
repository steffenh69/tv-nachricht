#!/bin/bash
cd "$(dirname "$0")"
if [ -f .pid ]; then
  kill $(cat .pid) 2>/dev/null && echo "TV Nachricht gestoppt." || echo "Prozess nicht gefunden."
  rm -f .pid
else
  echo "Keine PID-Datei gefunden."
fi
