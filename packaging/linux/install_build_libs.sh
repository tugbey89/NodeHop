#!/usr/bin/env bash
# System libraries Qt and QtWebEngine need on a bare Ubuntu machine (GitHub runners)
set -e
sudo apt-get update -qq
sudo apt-get install -y -qq libegl1 libgl1 libglib2.0-0 libdbus-1-3 libnss3 libxkbcommon0 \
    libxkbcommon-x11-0 libxkbfile1 libxcomposite1 libxdamage1 libxrandr2 libxtst6 libxcursor1 \
    libxcb-cursor0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 libxcb-render-util0 libxcb-shape0 \
    libxcb-xinerama0 libfontconfig1 libcups2 libasound2 xvfb sshpass 2>/dev/null ||
sudo apt-get install -y -qq libegl1 libgl1 libglib2.0-0 libdbus-1-3 libnss3 libxkbcommon0 \
    libxkbcommon-x11-0 libxkbfile1 libxcomposite1 libxdamage1 libxrandr2 libxtst6 libxcursor1 \
    libxcb-cursor0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 libxcb-render-util0 libxcb-shape0 \
    libxcb-xinerama0 libfontconfig1 libcups2 libasound2t64 xvfb sshpass
