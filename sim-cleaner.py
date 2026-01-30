#!/usr/bin/env python3
"""sim-cleaner — iOS Simulator Storage Manager.

Analyzes and cleans iOS simulator runtimes, devices, orphaned data,
and caches. Single-file CLI tool, no external dependencies.

Requires: Python 3.10+, macOS with Xcode command line tools.
"""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import textwrap
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Optional

# ─── Constants ────────────────────────────────────────────────────────────────

VERSION = "1.0.0"

CORE_SIM_DIR = Path.home() / "Library" / "Developer" / "CoreSimulator"
DEVICES_DIR = CORE_SIM_DIR / "Devices"
CACHES_DIR = CORE_SIM_DIR / "Caches"

SYSTEM_CACHE_DIRS = [
    Path("/Library/Developer/CoreSimulator/Volumes"),
    Path("/Library/Developer/CoreSimulator/Images"),
    Path("/Library/Developer/CoreSimulator/Cryptex/Images"),
]

USER_CACHE_DIRS = [
    CACHES_DIR,
    Path.home() / "Library" / "Caches" / "com.apple.dt.Xcode.Simulators",
]

UUID_RE = re.compile(
    r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$"
)


# ─── ANSI Colors ──────────────────────────────────────────────────────────────

class Color:
    """ANSI color codes, auto-disabled when output is not a TTY."""

    _enabled: bool = sys.stdout.isatty()

    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    RED = "\033[31m"
    GREEN = "\033[32m"
    YELLOW = "\033[33m"
    BLUE = "\033[34m"
    MAGENTA = "\033[35m"
    CYAN = "\033[36m"
    WHITE = "\033[37m"

    @classmethod
    def disable(cls) -> None:
        cls._enabled = False

    @classmethod
    def c(cls, code: str, text: str) -> str:
        if not cls._enabled:
            return text
        return f"{code}{text}{cls.RESET}"

    @classmethod
    def bold(cls, text: str) -> str:
        return cls.c(cls.BOLD, text)

    @classmethod
    def dim(cls, text: str) -> str:
        return cls.c(cls.DIM, text)

    @classmethod
    def red(cls, text: str) -> str:
        return cls.c(cls.RED, text)

    @classmethod
    def green(cls, text: str) -> str:
        return cls.c(cls.GREEN, text)

    @classmethod
    def yellow(cls, text: str) -> str:
        return cls.c(cls.YELLOW, text)

    @classmethod
    def blue(cls, text: str) -> str:
        return cls.c(cls.BLUE, text)

    @classmethod
    def cyan(cls, text: str) -> str:
        return cls.c(cls.CYAN, text)

    @classmethod
    def magenta(cls, text: str) -> str:
        return cls.c(cls.MAGENTA, text)


# ─── Data Types ───────────────────────────────────────────────────────────────

class Status(Enum):
    ACTIVE = "ACTIVE"
    INACTIVE = "INACTIVE"
    ORPHANED = "ORPHANED"


class ItemKind(Enum):
    RUNTIME = "Runtime"
    DEVICE = "Device"
    ORPHAN = "Orphaned Directory"
    CACHE = "Cache"


@dataclass
class CleanableItem:
    kind: ItemKind
    name: str
    identifier: str  # UUID or path
    size_bytes: int
    status: Status
    detail: str = ""
    needs_sudo: bool = False
    selected: bool = False

    @property
    def size_human(self) -> str:
        return format_bytes(self.size_bytes)

    @property
    def status_colored(self) -> str:
        match self.status:
            case Status.ACTIVE:
                return Color.green(self.status.value)
            case Status.INACTIVE:
                return Color.yellow(self.status.value)
            case Status.ORPHANED:
                return Color.red(self.status.value)


# ─── Utilities ────────────────────────────────────────────────────────────────

def format_bytes(n: int) -> str:
    """Format byte count as human-readable string."""
    if n < 0:
        return "unknown"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024:
            if unit == "B":
                return f"{n} B"
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} PB"


def run_cmd(args: list[str], timeout: int = 30) -> subprocess.CompletedProcess:
    """Run a command, return CompletedProcess. Raises on timeout."""
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def dir_size_bytes(path: Path) -> int:
    """Get directory size using du -sk (handles macOS sparse files correctly)."""
    if not path.exists():
        return 0
    try:
        result = run_cmd(["du", "-sk", str(path)], timeout=60)
        if result.returncode == 0 and result.stdout.strip():
            kb = int(result.stdout.split()[0])
            return kb * 1024
    except (subprocess.TimeoutExpired, ValueError, IndexError):
        pass
    return 0


def get_active_xcode_runtime_prefix() -> Optional[str]:
    """Get the runtime build version prefix for the current Xcode."""
    try:
        result = run_cmd(["xcodebuild", "-version"], timeout=10)
        if result.returncode == 0:
            # Extract build version like "16C5032a" from output
            for line in result.stdout.strip().splitlines():
                if "Build version" in line:
                    return line.split()[-1]
    except (subprocess.TimeoutExpired, FileNotFoundError):
        pass
    return None


def read_plist(path: Path) -> Optional[dict]:
    """Read a plist file, return dict or None on failure."""
    try:
        with open(path, "rb") as f:
            return plistlib.load(f)
    except Exception:
        return None


# ─── Spinner ──────────────────────────────────────────────────────────────────

class Spinner:
    """Animated spinner for long-running operations."""

    FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

    def __init__(self, message: str = "Scanning"):
        self._message = message
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def _spin(self) -> None:
        idx = 0
        while not self._stop_event.is_set():
            if sys.stdout.isatty():
                frame = self.FRAMES[idx % len(self.FRAMES)]
                sys.stdout.write(f"\r{Color.cyan(frame)} {self._message}...")
                sys.stdout.flush()
            idx += 1
            self._stop_event.wait(0.08)
        if sys.stdout.isatty():
            sys.stdout.write("\r" + " " * (len(self._message) + 10) + "\r")
            sys.stdout.flush()

    def start(self) -> Spinner:
        self._thread = threading.Thread(target=self._spin, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread:
            self._thread.join()


# ─── Scanners ─────────────────────────────────────────────────────────────────

def scan_runtimes() -> list[CleanableItem]:
    """Scan installed simulator runtimes via simctl."""
    items: list[CleanableItem] = []
    try:
        result = run_cmd(["xcrun", "simctl", "runtime", "list", "-j"], timeout=30)
        if result.returncode != 0:
            print(Color.yellow("  Warning: could not list runtimes"), file=sys.stderr)
            return items
        data = json.loads(result.stdout)
    except (subprocess.TimeoutExpired, json.JSONDecodeError, FileNotFoundError) as e:
        print(Color.yellow(f"  Warning: runtime scan failed: {e}"), file=sys.stderr)
        return items

    xcode_build = get_active_xcode_runtime_prefix()

    # data is a dict keyed by UUID, values are runtime info dicts
    runtime_entries = data.values() if isinstance(data, dict) else data

    for rt in runtime_entries:
        if not isinstance(rt, dict):
            continue
        identifier = rt.get("identifier", rt.get("uuid", "unknown"))
        build = rt.get("build", "")
        version = rt.get("version", "")
        platform = rt.get("platformIdentifier", rt.get("platform", ""))
        platform_short = platform.split(".")[-1] if "." in platform else platform
        # Map simulator platform names to friendly names
        _platform_map = {
            "iphonesimulator": "iOS",
            "appletvsimulator": "tvOS",
            "watchsimulator": "watchOS",
            "xrsimulator": "visionOS",
        }
        platform_short = _platform_map.get(platform_short.lower(), platform_short)
        state = rt.get("state", "").lower()
        size = rt.get("sizeBytes", 0) or 0
        name = f"{platform_short} {version}"
        if build:
            name += f" ({build})"

        # Determine status
        if state == "ready":
            status = Status.ACTIVE
        elif xcode_build and build and build.startswith(xcode_build[:3]):
            status = Status.ACTIVE
        else:
            status = Status.INACTIVE

        items.append(CleanableItem(
            kind=ItemKind.RUNTIME,
            name=name,
            identifier=identifier,
            size_bytes=size,
            status=status,
            detail=f"state={state}",
        ))

    return items


def scan_devices() -> tuple[list[CleanableItem], set[str]]:
    """Scan simulator devices via simctl. Returns items and set of known UUIDs."""
    items: list[CleanableItem] = []
    known_uuids: set[str] = set()

    try:
        result = run_cmd(["xcrun", "simctl", "list", "devices", "-j"], timeout=30)
        if result.returncode != 0:
            print(Color.yellow("  Warning: could not list devices"), file=sys.stderr)
            return items, known_uuids
        data = json.loads(result.stdout)
    except (subprocess.TimeoutExpired, json.JSONDecodeError, FileNotFoundError) as e:
        print(Color.yellow(f"  Warning: device scan failed: {e}"), file=sys.stderr)
        return items, known_uuids

    devices = data.get("devices", {})
    for runtime_id, device_list in devices.items():
        runtime_short = runtime_id.split(".")[-1] if "." in runtime_id else runtime_id
        # Convert SimRuntime-iOS-26-2 to iOS 26.2
        runtime_short = runtime_short.replace("SimRuntime-", "")
        # Replace dashes between digits with dots, others with spaces
        runtime_short = re.sub(r"(\d)-(\d)", r"\1.\2", runtime_short)
        runtime_short = runtime_short.replace("-", " ")

        for dev in device_list:
            udid = dev.get("udid", "")
            if udid:
                known_uuids.add(udid.upper())

            name = dev.get("name", "Unknown")
            state = dev.get("state", "").lower()
            data_path = dev.get("dataPath", "")
            size = dev.get("dataPathSize", 0) or 0

            # If size is 0, try to measure
            if size == 0 and data_path:
                dp = Path(data_path)
                if dp.exists():
                    size = dir_size_bytes(dp)

            if state == "booted":
                status = Status.ACTIVE
            elif dev.get("isAvailable", True):
                status = Status.INACTIVE
            else:
                status = Status.ORPHANED

            full_name = f"{name} — {runtime_short}"

            items.append(CleanableItem(
                kind=ItemKind.DEVICE,
                name=full_name,
                identifier=udid,
                size_bytes=size,
                status=status,
                detail=f"state={state}",
            ))

    return items, known_uuids


def scan_orphaned_devices(known_uuids: set[str]) -> list[CleanableItem]:
    """Scan for orphaned device directories not tracked by simctl."""
    items: list[CleanableItem] = []

    if not DEVICES_DIR.exists():
        return items

    # Also read device_set.plist for UUIDs managed by CoreSimulator
    plist_uuids: set[str] = set()
    device_set_plist = CORE_SIM_DIR / "Devices" / ".." / "device_set.plist"
    # Try the standard location
    for candidate in [
        CORE_SIM_DIR / "device_set.plist",
        DEVICES_DIR.parent / "device_set.plist",
    ]:
        plist = read_plist(candidate)
        if plist:
            # Walk the plist to find all UUID strings
            _extract_uuids_from_plist(plist, plist_uuids)
            break

    all_known = known_uuids | plist_uuids

    try:
        entries = list(DEVICES_DIR.iterdir())
    except PermissionError:
        print(Color.yellow("  Warning: cannot read Devices directory"), file=sys.stderr)
        return items

    for entry in entries:
        if not entry.is_dir():
            continue
        dirname = entry.name.upper()
        if not UUID_RE.match(dirname):
            continue
        if dirname in all_known:
            continue

        # This directory is not tracked — orphaned
        size = dir_size_bytes(entry)
        # Try to get device name from device.plist
        dev_name = "Unknown device"
        dev_plist = read_plist(entry / "device.plist")
        if dev_plist:
            dev_name = dev_plist.get("name", dev_name)
            runtime = dev_plist.get("runtime", "")
            if runtime:
                runtime_short = runtime.split(".")[-1] if "." in runtime else runtime
                dev_name = f"{dev_name} — {runtime_short}"

        items.append(CleanableItem(
            kind=ItemKind.ORPHAN,
            name=dev_name,
            identifier=str(entry),
            size_bytes=size,
            status=Status.ORPHANED,
            detail=f"path={entry}",
        ))

    return items


def _extract_uuids_from_plist(obj: object, out: set[str]) -> None:
    """Recursively extract UUID strings from a plist structure."""
    if isinstance(obj, str):
        if UUID_RE.match(obj):
            out.add(obj.upper())
    elif isinstance(obj, dict):
        for v in obj.values():
            _extract_uuids_from_plist(v, out)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _extract_uuids_from_plist(v, out)


def scan_caches() -> list[CleanableItem]:
    """Scan simulator cache directories."""
    items: list[CleanableItem] = []

    for cache_dir in USER_CACHE_DIRS:
        if cache_dir.exists():
            size = dir_size_bytes(cache_dir)
            items.append(CleanableItem(
                kind=ItemKind.CACHE,
                name=f"User cache: {cache_dir.name}",
                identifier=str(cache_dir),
                size_bytes=size,
                status=Status.ORPHANED,  # Caches are always safe to delete
                detail=f"path={cache_dir}",
                needs_sudo=False,
            ))

    sys_base = Path("/Library/Developer/CoreSimulator")
    for cache_dir in SYSTEM_CACHE_DIRS:
        if cache_dir.exists():
            size = dir_size_bytes(cache_dir)
            try:
                rel = cache_dir.relative_to(sys_base)
            except ValueError:
                rel = cache_dir.name
            items.append(CleanableItem(
                kind=ItemKind.CACHE,
                name=f"System cache: {rel}",
                identifier=str(cache_dir),
                size_bytes=size,
                status=Status.ORPHANED,
                detail=f"path={cache_dir}",
                needs_sudo=True,
            ))

    return items


# ─── Report ───────────────────────────────────────────────────────────────────

def print_header() -> None:
    print()
    print(Color.bold("sim-cleaner") + Color.dim(f" v{VERSION}"))
    print(Color.dim("iOS Simulator Storage Manager"))
    print(Color.dim("─" * 60))
    print()


def print_section(title: str, items: list[CleanableItem]) -> None:
    """Print a report section with table formatting."""
    if not items:
        print(f"  {Color.dim(title)}: {Color.dim('none found')}")
        print()
        return

    total = sum(i.size_bytes for i in items)
    print(f"  {Color.bold(title)} ({len(items)} items, {format_bytes(total)} total)")
    print()

    # Table header
    print(f"    {'#':<4} {'Name':<42} {'Size':>10}  {'Status':<10}")
    print(f"    {'─'*4} {'─'*42} {'─'*10}  {'─'*10}")

    for idx, item in enumerate(items, 1):
        name = item.name
        if len(name) > 40:
            name = name[:37] + "..."
        print(f"    {idx:<4} {name:<42} {item.size_human:>10}  {item.status_colored}")

    print()


def print_report(
    runtimes: list[CleanableItem],
    devices: list[CleanableItem],
    orphans: list[CleanableItem],
    caches: list[CleanableItem],
) -> None:
    """Print the full analysis report."""
    all_items = runtimes + devices + orphans + caches
    total_size = sum(i.size_bytes for i in all_items)
    deletable = [i for i in all_items if i.status != Status.ACTIVE]
    deletable_size = sum(i.size_bytes for i in deletable)

    print_section("Runtimes", runtimes)
    print_section("Devices", devices)
    print_section("Orphaned Directories", orphans)
    print_section("Caches", caches)

    print(Color.dim("  ─" * 30))
    print(f"  Total simulator storage: {Color.bold(format_bytes(total_size))}")
    print(f"  Potentially reclaimable: {Color.bold(Color.yellow(format_bytes(deletable_size)))}")
    print()


# ─── Deletion ─────────────────────────────────────────────────────────────────

def delete_item(item: CleanableItem, dry_run: bool = False) -> tuple[bool, str]:
    """Delete a single item. Returns (success, message)."""
    label = f"{item.kind.value}: {item.name}"

    if dry_run:
        return True, f"[DRY RUN] Would delete {label} ({item.size_human})"

    match item.kind:
        case ItemKind.RUNTIME:
            try:
                result = run_cmd(
                    ["xcrun", "simctl", "runtime", "delete", item.identifier],
                    timeout=120,
                )
                if result.returncode == 0:
                    return True, f"Deleted runtime: {item.name}"
                else:
                    err = result.stderr.strip() or result.stdout.strip()
                    return False, f"Failed to delete runtime {item.name}: {err}"
            except subprocess.TimeoutExpired:
                return False, f"Timeout deleting runtime {item.name}"

        case ItemKind.DEVICE:
            try:
                result = run_cmd(
                    ["xcrun", "simctl", "delete", item.identifier],
                    timeout=60,
                )
                if result.returncode == 0:
                    return True, f"Deleted device: {item.name}"
                else:
                    err = result.stderr.strip() or result.stdout.strip()
                    return False, f"Failed to delete device {item.name}: {err}"
            except subprocess.TimeoutExpired:
                return False, f"Timeout deleting device {item.name}"

        case ItemKind.ORPHAN | ItemKind.CACHE:
            path = Path(item.identifier)
            if not path.exists():
                return True, f"Already gone: {path}"
            try:
                if item.needs_sudo:
                    result = run_cmd(["sudo", "rm", "-rf", str(path)], timeout=120)
                    if result.returncode != 0:
                        return False, f"Failed (try with sudo): {path}"
                    return True, f"Deleted (sudo): {path}"
                else:
                    shutil.rmtree(path)
                    return True, f"Deleted: {path}"
            except PermissionError:
                return False, f"Permission denied: {path} — try running with sudo"
            except Exception as e:
                return False, f"Error deleting {path}: {e}"


# ─── Interactive UI ───────────────────────────────────────────────────────────

def interactive_select(items: list[CleanableItem], pre_select_safe: bool = True) -> list[CleanableItem]:
    """Interactive toggle selection of items. Returns selected items."""
    if not items:
        print(Color.dim("  No items to select."))
        return []

    # Pre-select safe items (orphaned/cache, not active)
    if pre_select_safe:
        for item in items:
            if item.status == Status.ORPHANED:
                item.selected = True
            elif item.status == Status.INACTIVE and item.kind == ItemKind.CACHE:
                item.selected = True

    while True:
        print()
        print(Color.bold("  Select items to delete:"))
        print(Color.dim("  Toggle: type number | a=select all | n=select none | d=delete selected | q=quit"))
        print()

        for idx, item in enumerate(items, 1):
            check = Color.green("●") if item.selected else Color.dim("○")
            name = item.name
            if len(name) > 38:
                name = name[:35] + "..."
            kind_tag = Color.dim(f"[{item.kind.value}]")
            warn = ""
            if item.status == Status.ACTIVE:
                warn = Color.red(" ⚠ ACTIVE")
            print(f"    {check} {idx:>3}) {name:<38} {item.size_human:>10} {kind_tag}{warn}")

        selected_count = sum(1 for i in items if i.selected)
        selected_size = sum(i.size_bytes for i in items if i.selected)
        print()
        print(f"  Selected: {selected_count} items ({format_bytes(selected_size)})")
        print()

        try:
            choice = input(Color.cyan("  > ")).strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return []

        if choice == "q":
            return []
        elif choice == "d":
            return [i for i in items if i.selected]
        elif choice == "a":
            for item in items:
                item.selected = True
        elif choice == "n":
            for item in items:
                item.selected = False
        else:
            # Try to parse as number(s) — support "1 3 5" or "1,3,5"
            nums = re.findall(r"\d+", choice)
            for num_str in nums:
                num = int(num_str)
                if 1 <= num <= len(items):
                    items[num - 1].selected = not items[num - 1].selected


def confirm_deletion(items: list[CleanableItem], dry_run: bool = False) -> bool:
    """Show summary and get confirmation."""
    print()
    if dry_run:
        print(Color.yellow(Color.bold("  DRY RUN — no files will be deleted")))
        print()

    total = sum(i.size_bytes for i in items)
    active_items = [i for i in items if i.status == Status.ACTIVE]
    sudo_items = [i for i in items if i.needs_sudo]

    print(Color.bold(f"  About to delete {len(items)} items ({format_bytes(total)}):"))
    print()

    for item in items:
        prefix = Color.red("  ✗")
        warn = ""
        if item.status == Status.ACTIVE:
            warn = Color.red(" ← ACTIVE!")
        print(f"  {prefix} {item.kind.value}: {item.name} ({item.size_human}){warn}")

    print()

    if active_items:
        print(Color.red(Color.bold(f"  WARNING: {len(active_items)} active item(s) selected!")))
        print(Color.red("  This may affect currently usable simulators."))
        print()

    if sudo_items:
        print(Color.yellow(f"  Note: {len(sudo_items)} item(s) require sudo access."))
        print()

    try:
        answer = input(Color.bold("  Proceed? (y/N): ")).strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return False

    return answer == "y"


def execute_deletion(items: list[CleanableItem], dry_run: bool = False) -> None:
    """Delete selected items and report results."""
    print()
    freed = 0
    success_count = 0
    fail_count = 0

    for idx, item in enumerate(items, 1):
        progress = f"[{idx}/{len(items)}]"
        print(f"  {Color.dim(progress)} ", end="", flush=True)

        ok, msg = delete_item(item, dry_run=dry_run)
        if ok:
            print(Color.green(msg))
            freed += item.size_bytes
            success_count += 1
        else:
            print(Color.red(msg))
            fail_count += 1

    print()
    print(Color.dim("  ─" * 30))
    if dry_run:
        print(Color.yellow(f"  DRY RUN: would free {format_bytes(freed)}"))
    else:
        print(Color.green(f"  Freed: {format_bytes(freed)}"))
    if fail_count:
        print(Color.red(f"  Failed: {fail_count} item(s)"))
    print()


# ─── Full Scan ────────────────────────────────────────────────────────────────

def full_scan() -> tuple[
    list[CleanableItem],
    list[CleanableItem],
    list[CleanableItem],
    list[CleanableItem],
]:
    """Run all scanners. Returns (runtimes, devices, orphans, caches)."""
    spinner = Spinner("Scanning simulator storage").start()

    runtimes = scan_runtimes()
    devices, known_uuids = scan_devices()
    orphans = scan_orphaned_devices(known_uuids)
    caches = scan_caches()

    spinner.stop()
    return runtimes, devices, orphans, caches


# ─── CLI Modes ────────────────────────────────────────────────────────────────

def mode_analyze() -> None:
    """Analyze and report only."""
    print_header()
    runtimes, devices, orphans, caches = full_scan()
    print_report(runtimes, devices, orphans, caches)


def mode_cleanup(dry_run: bool = False) -> None:
    """Jump to cleanup selection."""
    print_header()
    runtimes, devices, orphans, caches = full_scan()
    print_report(runtimes, devices, orphans, caches)

    all_items = runtimes + devices + orphans + caches
    if not all_items:
        print(Color.green("  Nothing to clean up!"))
        return

    selected = interactive_select(all_items)
    if not selected:
        print(Color.dim("  Nothing selected. Exiting."))
        return

    if confirm_deletion(selected, dry_run=dry_run):
        execute_deletion(selected, dry_run=dry_run)
    else:
        print(Color.dim("  Cancelled."))


def mode_quick(dry_run: bool = False) -> None:
    """Auto-select orphans + caches for deletion."""
    print_header()
    runtimes, devices, orphans, caches = full_scan()
    print_report(runtimes, devices, orphans, caches)

    # Auto-select orphans and caches
    auto_selected = [i for i in orphans + caches if i.size_bytes > 0]

    if not auto_selected:
        print(Color.green("  No orphaned data or caches to clean!"))
        return

    total = sum(i.size_bytes for i in auto_selected)
    print(Color.bold(f"  Quick clean: {len(auto_selected)} items ({format_bytes(total)})"))

    if confirm_deletion(auto_selected, dry_run=dry_run):
        execute_deletion(auto_selected, dry_run=dry_run)
    else:
        print(Color.dim("  Cancelled."))


def mode_interactive(dry_run: bool = False) -> None:
    """Full interactive mode: report then menu."""
    print_header()
    runtimes, devices, orphans, caches = full_scan()
    print_report(runtimes, devices, orphans, caches)

    all_items = runtimes + devices + orphans + caches
    if not all_items:
        print(Color.green("  No simulator data found."))
        return

    safe_items = [i for i in orphans + caches if i.size_bytes > 0]
    all_non_empty = [i for i in all_items if i.size_bytes > 0]

    print(Color.bold("  What would you like to do?"))
    print()
    print(f"    {Color.cyan('[1]')} Interactive cleanup (select individual items)")
    print(f"    {Color.cyan('[2]')} Quick clean (orphans + caches only, {format_bytes(sum(i.size_bytes for i in safe_items))})")
    print(f"    {Color.cyan('[q]')} Quit")
    print()

    try:
        choice = input(Color.cyan("  > ")).strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return

    if choice == "1":
        selected = interactive_select(all_non_empty)
        if not selected:
            print(Color.dim("  Nothing selected. Exiting."))
            return
        if confirm_deletion(selected, dry_run=dry_run):
            execute_deletion(selected, dry_run=dry_run)
        else:
            print(Color.dim("  Cancelled."))

    elif choice == "2":
        if not safe_items:
            print(Color.green("  No orphaned data or caches to clean!"))
            return
        if confirm_deletion(safe_items, dry_run=dry_run):
            execute_deletion(safe_items, dry_run=dry_run)
        else:
            print(Color.dim("  Cancelled."))

    elif choice == "q":
        print(Color.dim("  Bye!"))
    else:
        print(Color.dim("  Invalid choice."))


# ─── Main ─────────────────────────────────────────────────────────────────────

def main() -> None:
    # Graceful Ctrl+C
    signal.signal(signal.SIGINT, lambda *_: (print("\n" + Color.dim("  Interrupted.")), sys.exit(130)))

    parser = argparse.ArgumentParser(
        prog="sim-cleaner",
        description="iOS Simulator Storage Manager — analyze and clean simulator data.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=textwrap.dedent("""\
            examples:
              sim-cleaner.py                  Interactive mode
              sim-cleaner.py --analyze        Report only
              sim-cleaner.py --cleanup        Jump to cleanup
              sim-cleaner.py --quick          Auto-clean orphans + caches
              sim-cleaner.py --dry-run --quick  Preview what quick clean would do
        """),
    )
    parser.add_argument("--analyze", action="store_true", help="Report only, no deletion")
    parser.add_argument("--cleanup", action="store_true", help="Jump to cleanup selection")
    parser.add_argument("--quick", action="store_true", help="Auto-select orphans + caches")
    parser.add_argument("--dry-run", action="store_true", help="Preview only, no actual deletion")
    parser.add_argument("--version", action="version", version=f"sim-cleaner {VERSION}")

    args = parser.parse_args()

    # Auto-disable colors when not a TTY
    if not sys.stdout.isatty():
        Color.disable()

    # Verify xcrun is available
    if shutil.which("xcrun") is None:
        print("Error: xcrun not found. Install Xcode Command Line Tools:", file=sys.stderr)
        print("  xcode-select --install", file=sys.stderr)
        sys.exit(1)

    if args.analyze:
        mode_analyze()
    elif args.quick:
        mode_quick(dry_run=args.dry_run)
    elif args.cleanup:
        mode_cleanup(dry_run=args.dry_run)
    else:
        mode_interactive(dry_run=args.dry_run)


if __name__ == "__main__":
    main()
