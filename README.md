# sim-cleaner

iOS Simulator Storage Manager. Analyzes and cleans simulator runtimes, devices, orphaned data, and caches.

Single-file Python CLI tool. No external dependencies — Python 3.10+ stdlib only.

## Usage

```bash
./sim-cleaner.py              # Interactive: show report, then menu
./sim-cleaner.py --analyze    # Report only, no deletion
./sim-cleaner.py --cleanup    # Jump straight to cleanup selection
./sim-cleaner.py --quick      # Auto-select orphans + caches for cleanup
./sim-cleaner.py --dry-run    # Combinable with above, shows what would happen
```

### Examples

Preview what a quick clean would do:
```bash
./sim-cleaner.py --dry-run --quick
```

See full report without deleting anything:
```bash
./sim-cleaner.py --analyze
```

## What It Scans

| Category | Source | Deletion Method |
|---|---|---|
| **Runtimes** | `xcrun simctl runtime list` | `simctl runtime delete` |
| **Devices** | `xcrun simctl list devices` | `simctl delete` |
| **Orphaned directories** | Filesystem scan cross-referenced with simctl + `device_set.plist` | `rm -rf` |
| **Caches** | User + system simulator cache dirs | `rm -rf` (sudo for system) |

## Status Labels

- **ACTIVE** (green) — runtime matches current Xcode, or device is booted
- **INACTIVE** (yellow) — valid but not currently used
- **ORPHANED** (red) — not associated with anything, safe to delete

## Safety

- Active runtimes and booted devices are never pre-selected
- Orphaned items and caches are pre-selected as safe defaults
- Warnings shown if you select active items
- Confirmation prompt before any deletion
- `--dry-run` flag for preview
- Ctrl+C exits cleanly at any point
- System paths prompt for sudo when needed

## Requirements

- macOS with Xcode Command Line Tools (`xcode-select --install`)
- Python 3.10+
