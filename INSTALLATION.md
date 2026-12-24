# Installation Guide

This is a troubleshooting guide for installing [Screenipy](https://github.com/pranjal-joshi/Screeni-py) on your computer.

## Momentum terminal: stand-alone download

Get the file for your system from the [latest release](https://github.com/pranjal-joshi/Screeni-py/releases/latest). It needs no Python.

| System | File |
| :-- | :-- |
| Windows 10/11 (x64) | `screenipy-tui-<version>-windows-x64.zip` |
| macOS 14 or newer, Apple Silicon (M1 and later) | `screenipy-tui-<version>-macos-arm64.tar.gz` |
| macOS 14 or newer, Intel | `screenipy-tui-<version>-macos-x64.tar.gz` |
| Linux x64 / arm64 (Ubuntu 22.04, Debian 12 or newer) | `screenipy-tui-<version>-linux-x64.tar.gz` / `-linux-arm64.tar.gz` |

These builds are **not signed** with a paid Apple or Microsoft certificate, so the system may warn you. Download only from the release page above, and compare the file with `SHA256SUMS.txt` there: `shasum -a 256 <file>` on macOS, `sha256sum <file>` on Linux, `Get-FileHash <file>` in PowerShell. If you prefer no warnings, run from source instead.

The first start can take half a minute while the system checks the files.

### Windows

1. Right-click the `.zip`, choose **Extract All**.
2. Open the `screenipy-tui` folder in Windows Terminal and run `.\screenipy-tui.exe`.
3. If SmartScreen appears and the checksum matched, choose **More info**, then **Run anyway**.

### macOS

```bash
cd ~/Downloads
tar xzf screenipy-tui-*-macos-*.tar.gz
xattr -dr com.apple.quarantine screenipy-tui     # only after the checksum matched
./screenipy-tui/screenipy-tui
```

### Linux

```bash
tar xzf screenipy-tui-*-linux-*.tar.gz
./screenipy-tui/screenipy-tui
```

Settings, the trade journal and your Kite login stay in `.screenipy` in your home folder, so a new version can simply replace the old folder. If something looks broken, run it with `--self-test`.

## Everything else

The classic screener and browser app run [in Docker](README.md) or [from source](README.md#momentum-terminal-windows--macos--linux).
