# dev-cleaner

macOS Developer Storage Manager. Analyzes and cleans simulator data, Xcode caches, node_modules, Docker resources, Homebrew caches, and app caches.

Single-file Python CLI tool. No external dependencies — Python 3.10+ stdlib only.

## Usage

```bash
./dev-cleaner.py                          # Interactive: show report, then menu
./dev-cleaner.py --analyze                # Report only, no deletion
./dev-cleaner.py --cleanup                # Jump straight to cleanup selection
./dev-cleaner.py --quick                  # Auto-clean safe items
./dev-cleaner.py --dry-run                # Combinable with above, shows what would happen
./dev-cleaner.py --scan-dir ~/Projects    # Override node_modules search root (default: ~)
```

### Examples

Preview what a quick clean would do:
```bash
./dev-cleaner.py --dry-run --quick
```

See full report without deleting anything:
```bash
./dev-cleaner.py --analyze
```

Scan for node_modules only in a specific directory:
```bash
./dev-cleaner.py --scan-dir ~/Projects --analyze
```

## What It Scans

### Simulators

| Category | Source | Deletion Method |
|---|---|---|
| **Runtimes** | `xcrun simctl runtime list` | `simctl runtime delete` |
| **Devices** | `xcrun simctl list devices` | `simctl delete` |
| **Orphaned directories** | Filesystem scan cross-referenced with simctl + `device_set.plist` | `rm -rf` |
| **Simulator caches** | User + system simulator cache dirs | `rm -rf` (sudo for system) |

### Xcode

| Category | Source | Deletion Method |
|---|---|---|
| **DerivedData** | `~/Library/Developer/Xcode/DerivedData/` (per-project) | `rm -rf` |
| **Archives** | `~/Library/Developer/Xcode/Archives/` | `rm -rf` |
| **iOS Device Support** | `~/Library/Developer/Xcode/iOS DeviceSupport/` (per-version) | `rm -rf` |

### Development

| Category | Source | Deletion Method |
|---|---|---|
| **node_modules** | Filesystem walk from `~` (or `--scan-dir`) | `rm -rf` |
| **Docker** | `docker system df` (images, containers, build cache, volumes) | `docker prune` per type |
| **Homebrew** | `brew --cache` directory | `brew cleanup --prune=all` |

### App Caches

| Category | Source | Deletion Method |
|---|---|---|
| **Xcode build cache** | `~/Library/Caches/com.apple.dt.Xcode/` | `rm -rf` |
| **VSCode caches** | `~/Library/Application Support/Code/Cache{,Data,dExtensionVSIXs}/`, `~/Library/Caches/com.microsoft.VSCode{,.ShipIt}/` | `rm -rf` |

## Status Labels

- **ACTIVE** (green) — runtime matches current Xcode, or device is booted
- **INACTIVE** (yellow) — valid but not currently used, or reclaimable
- **ORPHANED** (red) — not associated with anything, safe to delete

## Quick Mode

`--quick` auto-selects these safe-to-delete items:
- Orphaned simulator directories
- Simulator caches
- DerivedData (per-project)
- node_modules
- Docker reclaimable resources
- Homebrew download cache
- App caches (VSCode, Xcode)

It does **not** auto-select: runtimes, devices, archives, or device support.

## Safety

- Active runtimes and booted devices are never pre-selected
- Orphaned items and caches are pre-selected as safe defaults
- Warnings shown if you select active items
- Confirmation prompt before any deletion
- `--dry-run` flag for preview
- Ctrl+C exits cleanly at any point
- System paths prompt for sudo when needed
- Docker and Homebrew scanners skip gracefully if not installed

## Requirements

- macOS
- Python 3.10+
- Xcode Command Line Tools (for simulator scanning; other scanners work without it)
