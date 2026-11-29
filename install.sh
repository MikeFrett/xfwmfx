#!/usr/bin/env bash
# One-time setup: installs the system packages the tray app needs.
# (Uses system Python on purpose - the desktop/tray bindings live there.)
set -e
sudo apt update
sudo apt install -y python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-wnck-3.0 \
    gir1.2-ayatanaappindicator3-0.1
echo
echo "Done. Start it with:  ./run.sh"
echo "Start on every login:  ./run.sh --autostart"
