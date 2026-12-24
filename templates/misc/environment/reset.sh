#!/bin/bash
set -eu
rm -f toyvault.py.in
chmod 644 puzzle.json vault.bin
chmod 755 toyvault.py
