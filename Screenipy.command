#!/bin/bash
# Double-click in Finder to open the momentum terminal.
exec "$(dirname "${BASH_SOURCE[0]}")/screenipy" tui
