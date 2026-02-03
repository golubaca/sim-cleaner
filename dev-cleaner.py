#!/usr/bin/env python3
"""dev-cleaner - Cross-Platform Developer Storage Manager.

Analyzes and cleans developer caches, build artifacts, and temporary files.
Single-file CLI tool, no external dependencies.

Requires: Python 3.10+
Supports: macOS, Windows
"""

from __future__ import annotations

import argparse
import json
import os
import platform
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

# ─── Platform Detection ───────────────────────────────────────────────────────

IS_WINDOWS = platform.system() == "Windows"
IS_MACOS = platform.system() == "Darwin"

# Only import plistlib on macOS (not available/needed on Windows)
if IS_MACOS:
    import plistlib

# ─── Constants ────────────────────────────────────────────────────────────────

VERSION = "2.1.0"

UUID_RE = re.compile(
    r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$"
)

# ─── Platform-Specific Paths ──────────────────────────────────────────────────

if IS_WINDOWS:
    # Windows environment paths
    APPDATA = Path(os.environ.get("APPDATA", ""))
    LOCALAPPDATA = Path(os.environ.get("LOCALAPPDATA", ""))
    PROGRAMDATA = Path(os.environ.get("PROGRAMDATA", ""))
    TEMP_DIR = Path(os.environ.get("TEMP", os.environ.get("TMP", "")))
    USER_HOME = Path.home()

    # Windows-specific cache targets
    APP_CACHE_TARGETS: list[tuple[str, Path]] = [
        ("VSCode: Cache", APPDATA / "Code" / "Cache"),
        ("VSCode: CachedData", APPDATA / "Code" / "CachedData"),
        ("VSCode: CachedExtensionVSIXs", APPDATA / "Code" / "CachedExtensionVSIXs"),
        ("VSCode: User Cache", LOCALAPPDATA / "Microsoft" / "vscode-cpptools"),
        ("VSCode: Logs", APPDATA / "Code" / "logs"),
    ]

    # Placeholders for macOS-only paths (not used on Windows)
    CORE_SIM_DIR = Path()
    DEVICES_DIR = Path()
    CACHES_DIR = Path()
    SYSTEM_CACHE_DIRS: list[Path] = []
    USER_CACHE_DIRS: list[Path] = []
    XCODE_DERIVED_DATA = Path()
    XCODE_ARCHIVES = Path()
    XCODE_DEVICE_SUPPORT = Path()

else:  # macOS
    # macOS paths (unchanged from original)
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

    XCODE_DERIVED_DATA = Path.home() / "Library" / "Developer" / "Xcode" / "DerivedData"
    XCODE_ARCHIVES = Path.home() / "Library" / "Developer" / "Xcode" / "Archives"
    XCODE_DEVICE_SUPPORT = Path.home() / "Library" / "Developer" / "Xcode" / "iOS DeviceSupport"

    APP_CACHE_TARGETS = [
        ("Xcode: Build cache", Path.home() / "Library" / "Caches" / "com.apple.dt.Xcode"),
        ("VSCode: Cache", Path.home() / "Library" / "Application Support" / "Code" / "Cache"),
        ("VSCode: CachedData", Path.home() / "Library" / "Application Support" / "Code" / "CachedData"),
        ("VSCode: CachedExtensionVSIXs", Path.home() / "Library" / "Application Support" / "Code" / "CachedExtensionVSIXs"),
        ("VSCode: Cache (Library)", Path.home() / "Library" / "Caches" / "com.microsoft.VSCode"),
        ("VSCode: ShipIt", Path.home() / "Library" / "Caches" / "com.microsoft.VSCode.ShipIt"),
    ]

    # Placeholders for Windows-only variables
    APPDATA = Path()
    LOCALAPPDATA = Path()
    PROGRAMDATA = Path()
    TEMP_DIR = Path()
    USER_HOME = Path.home()


# ─── Unicode Helpers ─────────────────────────────────────────────────────────

# Windows-safe character mappings
if IS_WINDOWS:
    CHAR_HDASH = "-"
    CHAR_HDASH_DBL = "="
    CHAR_BULLET_FILLED = "*"
    CHAR_BULLET_EMPTY = "o"
    CHAR_CHECK = "x"
    CHAR_WARN = "!"
    CHAR_ARROW = "<-"
    SPINNER_FRAMES = "|/-\\"
else:
    CHAR_HDASH = "─"
    CHAR_HDASH_DBL = "═"
    CHAR_BULLET_FILLED = "●"
    CHAR_BULLET_EMPTY = "○"
    CHAR_CHECK = "✗"
    CHAR_WARN = "⚠"
    CHAR_ARROW = "←"
    SPINNER_FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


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
    # Cross-platform
    NODE_MODULES = "node_modules"
    DOCKER = "Docker"
    APP_CACHE = "App Cache"
    # macOS-specific
    RUNTIME = "Runtime"
    DEVICE = "Device"
    ORPHAN = "Orphaned Dir"
    SIM_CACHE = "Sim Cache"
    XCODE_DATA = "Xcode Data"
    HOMEBREW = "Homebrew"
    # Windows-specific
    VS_DATA = "Visual Studio"
    NUGET_CACHE = "NuGet Cache"
    NPM_CACHE = "npm Cache"
    YARN_CACHE = "Yarn Cache"
    PNPM_CACHE = "pnpm Cache"
    PIP_CACHE = "pip Cache"
    GRADLE_CACHE = "Gradle Cache"
    MAVEN_CACHE = "Maven Cache"
    TEMP_FILES = "Temp Files"
    CHOCO_CACHE = "Chocolatey"
    ANDROID_AVD = "Android AVD"
    JETBRAINS_CACHE = "JetBrains Cache"


@dataclass
class CleanableItem:
    kind: ItemKind
    name: str
    identifier: str  # UUID, path, or command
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


# Section = (group_name, section_title, items)
Section = tuple[str, str, list[CleanableItem]]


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
    """Get directory size. Uses du -sk on macOS, pure Python on Windows."""
    if not path.exists():
        return 0

    if IS_MACOS:
        # Use du -sk on macOS (handles sparse files correctly)
        try:
            result = run_cmd(["du", "-sk", str(path)], timeout=60)
            if result.returncode == 0 and result.stdout.strip():
                kb = int(result.stdout.split()[0])
                return kb * 1024
        except (subprocess.TimeoutExpired, ValueError, IndexError):
            pass
        return 0
    else:
        # Pure Python walk for Windows
        total = 0
        try:
            for dirpath, _, filenames in os.walk(path):
                for f in filenames:
                    try:
                        total += os.path.getsize(os.path.join(dirpath, f))
                    except OSError:
                        pass
        except OSError:
            pass
        return total


def get_active_xcode_runtime_prefix() -> Optional[str]:
    """Get the runtime build version prefix for the current Xcode."""
    try:
        result = run_cmd(["xcodebuild", "-version"], timeout=10)
        if result.returncode == 0:
            for line in result.stdout.strip().splitlines():
                if "Build version" in line:
                    return line.split()[-1]
    except (subprocess.TimeoutExpired, FileNotFoundError):
        pass
    return None


def read_plist(path: Path) -> Optional[dict]:
    """Read a plist file, return dict or None on failure. macOS only."""
    if not IS_MACOS:
        return None
    try:
        with open(path, "rb") as f:
            return plistlib.load(f)
    except Exception:
        return None


def cmd_available(name: str) -> bool:
    """Check if a command is available on PATH."""
    return shutil.which(name) is not None


# ─── Spinner ──────────────────────────────────────────────────────────────────

class Spinner:
    """Animated spinner for long-running operations."""

    FRAMES = SPINNER_FRAMES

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


# ─── Simulator Scanners ──────────────────────────────────────────────────────

def scan_runtimes() -> list[CleanableItem]:
    """Scan installed simulator runtimes via simctl."""
    items: list[CleanableItem] = []

    if not cmd_available("xcrun"):
        return items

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

    runtime_entries = data.values() if isinstance(data, dict) else data

    for rt in runtime_entries:
        if not isinstance(rt, dict):
            continue
        identifier = rt.get("identifier", rt.get("uuid", "unknown"))
        build = rt.get("build", "")
        version = rt.get("version", "")
        platform = rt.get("platformIdentifier", rt.get("platform", ""))
        platform_short = platform.split(".")[-1] if "." in platform else platform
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

    if not cmd_available("xcrun"):
        return items, known_uuids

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
        runtime_short = runtime_short.replace("SimRuntime-", "")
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

    plist_uuids: set[str] = set()
    for candidate in [
        CORE_SIM_DIR / "device_set.plist",
        DEVICES_DIR.parent / "device_set.plist",
    ]:
        plist = read_plist(candidate)
        if plist:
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

        size = dir_size_bytes(entry)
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


def scan_sim_caches() -> list[CleanableItem]:
    """Scan simulator cache directories."""
    items: list[CleanableItem] = []

    for cache_dir in USER_CACHE_DIRS:
        if cache_dir.exists():
            size = dir_size_bytes(cache_dir)
            items.append(CleanableItem(
                kind=ItemKind.SIM_CACHE,
                name=f"User cache: {cache_dir.name}",
                identifier=str(cache_dir),
                size_bytes=size,
                status=Status.ORPHANED,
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
                kind=ItemKind.SIM_CACHE,
                name=f"System cache: {rel}",
                identifier=str(cache_dir),
                size_bytes=size,
                status=Status.ORPHANED,
                detail=f"path={cache_dir}",
                needs_sudo=True,
            ))

    return items


# ─── Xcode Data Scanner ─────────────────────────────────────────────────────

def scan_xcode_data() -> list[CleanableItem]:
    """Scan Xcode DerivedData, Archives, and iOS DeviceSupport."""
    items: list[CleanableItem] = []

    # DerivedData — each project subdirectory
    if XCODE_DERIVED_DATA.exists():
        try:
            for entry in sorted(XCODE_DERIVED_DATA.iterdir()):
                if entry.is_dir() and not entry.name.startswith("."):
                    size = dir_size_bytes(entry)
                    # Project name is the dir name before the hash suffix
                    proj_name = entry.name.split("-")[0] if "-" in entry.name else entry.name
                    items.append(CleanableItem(
                        kind=ItemKind.XCODE_DATA,
                        name=f"DerivedData: {proj_name}",
                        identifier=str(entry),
                        size_bytes=size,
                        status=Status.INACTIVE,
                        detail=f"path={entry}",
                    ))
        except PermissionError:
            pass

    # Archives — whole directory as one item
    if XCODE_ARCHIVES.exists():
        size = dir_size_bytes(XCODE_ARCHIVES)
        if size > 0:
            items.append(CleanableItem(
                kind=ItemKind.XCODE_DATA,
                name="Archives",
                identifier=str(XCODE_ARCHIVES),
                size_bytes=size,
                status=Status.INACTIVE,
                detail=f"path={XCODE_ARCHIVES}",
            ))

    # iOS DeviceSupport — each version directory
    if XCODE_DEVICE_SUPPORT.exists():
        try:
            for entry in sorted(XCODE_DEVICE_SUPPORT.iterdir()):
                if entry.is_dir():
                    size = dir_size_bytes(entry)
                    items.append(CleanableItem(
                        kind=ItemKind.XCODE_DATA,
                        name=f"Device Support: {entry.name}",
                        identifier=str(entry),
                        size_bytes=size,
                        status=Status.INACTIVE,
                        detail=f"path={entry}",
                    ))
        except PermissionError:
            pass

    return items


# ─── node_modules Scanner ───────────────────────────────────────────────────

def scan_node_modules(scan_dir: Path, max_depth: int = 5) -> list[CleanableItem]:
    """Walk scan_dir up to max_depth looking for node_modules directories."""
    items: list[CleanableItem] = []
    scan_root = scan_dir.resolve()

    for dirpath, dirnames, _ in os.walk(scan_root):
        current = Path(dirpath)
        depth = len(current.relative_to(scan_root).parts)
        if depth > max_depth:
            dirnames.clear()
            continue

        if "node_modules" in dirnames:
            nm_path = current / "node_modules"
            # Don't descend into node_modules
            dirnames.remove("node_modules")
            size = dir_size_bytes(nm_path)
            # Use parent directory name as project name
            proj_name = current.name
            items.append(CleanableItem(
                kind=ItemKind.NODE_MODULES,
                name=proj_name,
                identifier=str(nm_path),
                size_bytes=size,
                status=Status.INACTIVE,
                detail=f"path={nm_path}",
            ))

        # Skip hidden dirs and common non-project dirs to speed up walk
        dirnames[:] = [
            d for d in dirnames
            if not d.startswith(".")
            and d != "node_modules"
            and d != "__pycache__"
            and d != ".git"
            and d != "venv"
            and d != ".venv"
        ]

    return items


# ─── Docker Scanner ──────────────────────────────────────────────────────────

def scan_docker() -> list[CleanableItem]:
    """Scan Docker reclaimable resources."""
    items: list[CleanableItem] = []

    if not cmd_available("docker"):
        return items

    # Check if daemon is running
    try:
        result = run_cmd(["docker", "info"], timeout=10)
        if result.returncode != 0:
            return items
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return items

    # Get per-type breakdown
    try:
        result = run_cmd(
            ["docker", "system", "df", "--format", "{{json .}}"],
            timeout=30,
        )
        if result.returncode != 0:
            return items
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return items

    _type_to_prune = {
        "Images": "docker image prune -a --force",
        "Containers": "docker container prune --force",
        "Build Cache": "docker builder prune --force",
        "Volumes": "docker volume prune --force",
        "Local Volumes": "docker volume prune --force",
    }

    for line in result.stdout.strip().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue

        dtype = entry.get("Type", "")
        reclaimable_str = entry.get("Reclaimable", "0B")
        # Parse reclaimable size — format like "1.23GB (50%)" or "0B"
        size_bytes = _parse_docker_size(reclaimable_str)

        prune_cmd = _type_to_prune.get(dtype, "")
        if not prune_cmd:
            continue

        items.append(CleanableItem(
            kind=ItemKind.DOCKER,
            name=dtype,
            identifier=prune_cmd,
            size_bytes=size_bytes,
            status=Status.INACTIVE,
            detail=f"reclaimable={reclaimable_str}",
        ))

    return items


def _parse_docker_size(s: str) -> int:
    """Parse Docker size strings like '1.23GB (50%)' or '500MB' into bytes."""
    # Strip percentage part
    s = s.split("(")[0].strip()
    if not s or s == "0B":
        return 0

    multipliers = {
        "B": 1,
        "KB": 1024,
        "MB": 1024 ** 2,
        "GB": 1024 ** 3,
        "TB": 1024 ** 4,
        "kB": 1000,
    }

    for suffix, mult in sorted(multipliers.items(), key=lambda x: -len(x[0])):
        if s.endswith(suffix):
            try:
                num = float(s[: -len(suffix)])
                return int(num * mult)
            except ValueError:
                return 0
    # Try plain number
    try:
        return int(float(s))
    except ValueError:
        return 0


# ─── Homebrew Scanner ────────────────────────────────────────────────────────

def scan_homebrew() -> list[CleanableItem]:
    """Scan Homebrew cache."""
    items: list[CleanableItem] = []

    if not cmd_available("brew"):
        return items

    try:
        result = run_cmd(["brew", "--cache"], timeout=10)
        if result.returncode != 0:
            return items
        cache_dir = Path(result.stdout.strip())
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return items

    if cache_dir.exists():
        size = dir_size_bytes(cache_dir)
        if size > 0:
            items.append(CleanableItem(
                kind=ItemKind.HOMEBREW,
                name="Homebrew download cache",
                identifier=str(cache_dir),
                size_bytes=size,
                status=Status.INACTIVE,
                detail=f"path={cache_dir}",
            ))

    return items


# ─── App Caches Scanner ─────────────────────────────────────────────────────

def scan_app_caches() -> list[CleanableItem]:
    """Scan targeted application cache directories."""
    items: list[CleanableItem] = []

    for label, cache_dir in APP_CACHE_TARGETS:
        if cache_dir.exists():
            size = dir_size_bytes(cache_dir)
            if size > 0:
                items.append(CleanableItem(
                    kind=ItemKind.APP_CACHE,
                    name=label,
                    identifier=str(cache_dir),
                    size_bytes=size,
                    status=Status.INACTIVE,
                    detail=f"path={cache_dir}",
                ))

    return items


# ─── Windows-Specific Scanners ───────────────────────────────────────────────

def scan_visual_studio() -> list[CleanableItem]:
    """Scan Visual Studio caches and component model cache."""
    items: list[CleanableItem] = []
    if not IS_WINDOWS:
        return items

    vs_base = LOCALAPPDATA / "Microsoft" / "VisualStudio"
    if not vs_base.exists():
        return items

    try:
        for version_dir in vs_base.iterdir():
            if not version_dir.is_dir():
                continue
            # ComponentModelCache
            cmc = version_dir / "ComponentModelCache"
            if cmc.exists():
                size = dir_size_bytes(cmc)
                if size > 0:
                    items.append(CleanableItem(
                        kind=ItemKind.VS_DATA,
                        name=f"VS {version_dir.name}: ComponentModelCache",
                        identifier=str(cmc),
                        size_bytes=size,
                        status=Status.INACTIVE,
                        detail=f"path={cmc}",
                    ))
            # Designer/ShadowCache
            shadow = version_dir / "Designer" / "ShadowCache"
            if shadow.exists():
                size = dir_size_bytes(shadow)
                if size > 0:
                    items.append(CleanableItem(
                        kind=ItemKind.VS_DATA,
                        name=f"VS {version_dir.name}: ShadowCache",
                        identifier=str(shadow),
                        size_bytes=size,
                        status=Status.INACTIVE,
                        detail=f"path={shadow}",
                    ))
    except PermissionError:
        pass

    return items


def scan_nuget_cache() -> list[CleanableItem]:
    """Scan NuGet package cache."""
    items: list[CleanableItem] = []
    if not IS_WINDOWS:
        return items

    cache_dir = Path.home() / ".nuget" / "packages"
    if not cache_dir.exists():
        return items

    size = dir_size_bytes(cache_dir)
    if size > 0:
        items.append(CleanableItem(
            kind=ItemKind.NUGET_CACHE,
            name="NuGet packages",
            identifier=str(cache_dir),
            size_bytes=size,
            status=Status.INACTIVE,
            detail=f"path={cache_dir}",
        ))

    return items


def scan_npm_cache() -> list[CleanableItem]:
    """Scan global npm cache."""
    items: list[CleanableItem] = []
    if not IS_WINDOWS:
        return items

    cache_dir = APPDATA / "npm-cache"
    if not cache_dir.exists():
        return items

    size = dir_size_bytes(cache_dir)
    if size > 0:
        items.append(CleanableItem(
            kind=ItemKind.NPM_CACHE,
            name="npm cache",
            identifier=str(cache_dir),
            size_bytes=size,
            status=Status.INACTIVE,
            detail=f"path={cache_dir}",
        ))

    return items


def scan_yarn_cache() -> list[CleanableItem]:
    """Scan global Yarn cache."""
    items: list[CleanableItem] = []
    if not IS_WINDOWS:
        return items

    cache_dir = LOCALAPPDATA / "Yarn" / "Cache"
    if not cache_dir.exists():
        return items

    size = dir_size_bytes(cache_dir)
    if size > 0:
        items.append(CleanableItem(
            kind=ItemKind.YARN_CACHE,
            name="Yarn cache",
            identifier=str(cache_dir),
            size_bytes=size,
            status=Status.INACTIVE,
            detail=f"path={cache_dir}",
        ))

    return items


def scan_pnpm_cache() -> list[CleanableItem]:
    """Scan global pnpm cache."""
    items: list[CleanableItem] = []
    if not IS_WINDOWS:
        return items

    # pnpm can be in multiple locations
    cache_locations = [
        LOCALAPPDATA / "pnpm-cache",
        LOCALAPPDATA / "pnpm" / "store",
        Path.home() / ".pnpm-store",
    ]

    for cache_dir in cache_locations:
        if cache_dir.exists():
            size = dir_size_bytes(cache_dir)
            if size > 0:
                items.append(CleanableItem(
                    kind=ItemKind.PNPM_CACHE,
                    name=f"pnpm: {cache_dir.name}",
                    identifier=str(cache_dir),
                    size_bytes=size,
                    status=Status.INACTIVE,
                    detail=f"path={cache_dir}",
                ))

    return items


def scan_pip_cache() -> list[CleanableItem]:
    """Scan pip package cache."""
    items: list[CleanableItem] = []
    if not IS_WINDOWS:
        return items

    cache_dir = LOCALAPPDATA / "pip" / "cache"
    if not cache_dir.exists():
        return items

    size = dir_size_bytes(cache_dir)
    if size > 0:
        items.append(CleanableItem(
            kind=ItemKind.PIP_CACHE,
            name="pip cache",
            identifier=str(cache_dir),
            size_bytes=size,
            status=Status.INACTIVE,
            detail=f"path={cache_dir}",
        ))

    return items


def scan_gradle_cache() -> list[CleanableItem]:
    """Scan Gradle build caches."""
    items: list[CleanableItem] = []
    if not IS_WINDOWS:
        return items

    gradle_home = Path.home() / ".gradle"
    if not gradle_home.exists():
        return items

    # Caches directory
    caches_dir = gradle_home / "caches"
    if caches_dir.exists():
        size = dir_size_bytes(caches_dir)
        if size > 0:
            items.append(CleanableItem(
                kind=ItemKind.GRADLE_CACHE,
                name="Gradle caches",
                identifier=str(caches_dir),
                size_bytes=size,
                status=Status.INACTIVE,
                detail=f"path={caches_dir}",
            ))

    # Wrapper directory
    wrapper_dir = gradle_home / "wrapper" / "dists"
    if wrapper_dir.exists():
        size = dir_size_bytes(wrapper_dir)
        if size > 0:
            items.append(CleanableItem(
                kind=ItemKind.GRADLE_CACHE,
                name="Gradle wrapper dists",
                identifier=str(wrapper_dir),
                size_bytes=size,
                status=Status.INACTIVE,
                detail=f"path={wrapper_dir}",
            ))

    return items


def scan_maven_cache() -> list[CleanableItem]:
    """Scan Maven repository cache."""
    items: list[CleanableItem] = []
    if not IS_WINDOWS:
        return items

    repo_dir = Path.home() / ".m2" / "repository"
    if not repo_dir.exists():
        return items

    size = dir_size_bytes(repo_dir)
    if size > 0:
        items.append(CleanableItem(
            kind=ItemKind.MAVEN_CACHE,
            name="Maven repository",
            identifier=str(repo_dir),
            size_bytes=size,
            status=Status.INACTIVE,
            detail=f"path={repo_dir}",
        ))

    return items


def scan_windows_temp() -> list[CleanableItem]:
    """Scan Windows temp directory."""
    items: list[CleanableItem] = []
    if not IS_WINDOWS:
        return items

    if not TEMP_DIR.exists():
        return items

    size = dir_size_bytes(TEMP_DIR)
    if size > 0:
        items.append(CleanableItem(
            kind=ItemKind.TEMP_FILES,
            name="Windows temp files",
            identifier=str(TEMP_DIR),
            size_bytes=size,
            status=Status.INACTIVE,
            detail=f"path={TEMP_DIR}",
        ))

    return items


def scan_chocolatey() -> list[CleanableItem]:
    """Scan Chocolatey package cache."""
    items: list[CleanableItem] = []
    if not IS_WINDOWS:
        return items

    cache_dir = TEMP_DIR / "chocolatey"
    if not cache_dir.exists():
        return items

    size = dir_size_bytes(cache_dir)
    if size > 0:
        items.append(CleanableItem(
            kind=ItemKind.CHOCO_CACHE,
            name="Chocolatey cache",
            identifier=str(cache_dir),
            size_bytes=size,
            status=Status.INACTIVE,
            detail=f"path={cache_dir}",
        ))

    return items


def scan_android_avd() -> list[CleanableItem]:
    """Scan Android emulator AVD data."""
    items: list[CleanableItem] = []
    if not IS_WINDOWS:
        return items

    android_dir = Path.home() / ".android"
    if not android_dir.exists():
        return items

    # AVD directory
    avd_dir = android_dir / "avd"
    if avd_dir.exists():
        try:
            for entry in avd_dir.iterdir():
                if entry.is_dir() and entry.suffix == ".avd":
                    size = dir_size_bytes(entry)
                    if size > 0:
                        avd_name = entry.stem
                        items.append(CleanableItem(
                            kind=ItemKind.ANDROID_AVD,
                            name=f"AVD: {avd_name}",
                            identifier=str(entry),
                            size_bytes=size,
                            status=Status.INACTIVE,
                            detail=f"path={entry}",
                        ))
        except PermissionError:
            pass

    # Cache directory
    cache_dir = android_dir / "cache"
    if cache_dir.exists():
        size = dir_size_bytes(cache_dir)
        if size > 0:
            items.append(CleanableItem(
                kind=ItemKind.ANDROID_AVD,
                name="Android SDK cache",
                identifier=str(cache_dir),
                size_bytes=size,
                status=Status.INACTIVE,
                detail=f"path={cache_dir}",
            ))

    return items


def scan_jetbrains_caches() -> list[CleanableItem]:
    """Scan JetBrains IDE caches (IntelliJ, WebStorm, PyCharm, Rider, etc.)."""
    items: list[CleanableItem] = []
    if not IS_WINDOWS:
        return items

    jetbrains_dir = LOCALAPPDATA / "JetBrains"
    if not jetbrains_dir.exists():
        return items

    try:
        for ide_dir in jetbrains_dir.iterdir():
            if not ide_dir.is_dir():
                continue

            # Caches subdirectory
            caches_dir = ide_dir / "caches"
            if caches_dir.exists():
                size = dir_size_bytes(caches_dir)
                if size > 0:
                    items.append(CleanableItem(
                        kind=ItemKind.JETBRAINS_CACHE,
                        name=f"{ide_dir.name}: caches",
                        identifier=str(caches_dir),
                        size_bytes=size,
                        status=Status.INACTIVE,
                        detail=f"path={caches_dir}",
                    ))

            # Local history
            history_dir = ide_dir / "LocalHistory"
            if history_dir.exists():
                size = dir_size_bytes(history_dir)
                if size > 0:
                    items.append(CleanableItem(
                        kind=ItemKind.JETBRAINS_CACHE,
                        name=f"{ide_dir.name}: LocalHistory",
                        identifier=str(history_dir),
                        size_bytes=size,
                        status=Status.INACTIVE,
                        detail=f"path={history_dir}",
                    ))

            # Index directory
            index_dir = ide_dir / "index"
            if index_dir.exists():
                size = dir_size_bytes(index_dir)
                if size > 0:
                    items.append(CleanableItem(
                        kind=ItemKind.JETBRAINS_CACHE,
                        name=f"{ide_dir.name}: index",
                        identifier=str(index_dir),
                        size_bytes=size,
                        status=Status.INACTIVE,
                        detail=f"path={index_dir}",
                    ))
    except PermissionError:
        pass

    return items


# ─── Report ───────────────────────────────────────────────────────────────────

def print_header() -> None:
    print()
    print(Color.bold("dev-cleaner") + Color.dim(f" v{VERSION}"))
    platform_name = "Windows" if IS_WINDOWS else "macOS"
    print(Color.dim(f"{platform_name} Developer Storage Manager"))
    print(Color.dim(CHAR_HDASH * 60))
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

    print(f"    {'#':<4} {'Name':<42} {'Size':>10}  {'Status':<10}")
    print(f"    {CHAR_HDASH*4} {CHAR_HDASH*42} {CHAR_HDASH*10}  {CHAR_HDASH*10}")

    for idx, item in enumerate(items, 1):
        name = item.name
        if len(name) > 40:
            name = name[:37] + "..."
        print(f"    {idx:<4} {name:<42} {item.size_human:>10}  {item.status_colored}")

    print()


def print_group_header(title: str) -> None:
    """Print a group separator."""
    pad = (56 - len(title)) // 2
    line = CHAR_HDASH_DBL * pad
    print(f"  {Color.bold(f'{line} {title} {line}')}")
    print()


def print_report(sections: list[Section]) -> None:
    """Print the full analysis report with grouped sections."""
    all_items: list[CleanableItem] = []
    current_group = ""

    for group, title, items in sections:
        if group != current_group:
            current_group = group
            print_group_header(group)
        print_section(title, items)
        all_items.extend(items)

    total_size = sum(i.size_bytes for i in all_items)
    deletable = [i for i in all_items if i.status != Status.ACTIVE]
    deletable_size = sum(i.size_bytes for i in deletable)

    print(Color.dim("  " + CHAR_HDASH * 30))
    print(f"  Total developer storage: {Color.bold(format_bytes(total_size))}")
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

        case ItemKind.ORPHAN | ItemKind.SIM_CACHE:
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
                return False, f"Permission denied: {path} - try running with sudo"
            except Exception as e:
                return False, f"Error deleting {path}: {e}"

        case ItemKind.XCODE_DATA | ItemKind.NODE_MODULES | ItemKind.APP_CACHE:
            path = Path(item.identifier)
            if not path.exists():
                return True, f"Already gone: {path}"
            try:
                shutil.rmtree(path)
                return True, f"Deleted: {path}"
            except PermissionError:
                return False, f"Permission denied: {path}"
            except Exception as e:
                return False, f"Error deleting {path}: {e}"

        case ItemKind.DOCKER:
            prune_cmd = item.identifier  # Stored as the prune command string
            try:
                parts = prune_cmd.split()
                result = run_cmd(parts, timeout=120)
                if result.returncode == 0:
                    return True, f"Docker pruned: {item.name}"
                else:
                    err = result.stderr.strip() or result.stdout.strip()
                    return False, f"Docker prune failed ({item.name}): {err}"
            except subprocess.TimeoutExpired:
                return False, f"Timeout pruning Docker {item.name}"
            except Exception as e:
                return False, f"Error pruning Docker {item.name}: {e}"

        case ItemKind.HOMEBREW:
            try:
                result = run_cmd(
                    ["brew", "cleanup", "--prune=all"],
                    timeout=120,
                )
                if result.returncode == 0:
                    return True, f"Homebrew cache cleaned"
                else:
                    err = result.stderr.strip() or result.stdout.strip()
                    return False, f"Homebrew cleanup failed: {err}"
            except subprocess.TimeoutExpired:
                return False, f"Timeout running brew cleanup"
            except Exception as e:
                return False, f"Error running brew cleanup: {e}"

        # Windows-specific ItemKinds — all use path-based deletion
        case (ItemKind.VS_DATA | ItemKind.NUGET_CACHE | ItemKind.NPM_CACHE |
              ItemKind.YARN_CACHE | ItemKind.PNPM_CACHE | ItemKind.PIP_CACHE |
              ItemKind.GRADLE_CACHE | ItemKind.MAVEN_CACHE | ItemKind.TEMP_FILES |
              ItemKind.CHOCO_CACHE | ItemKind.ANDROID_AVD | ItemKind.JETBRAINS_CACHE):
            path = Path(item.identifier)
            if not path.exists():
                return True, f"Already gone: {path}"
            try:
                shutil.rmtree(path)
                return True, f"Deleted: {path}"
            except PermissionError:
                return False, f"Permission denied: {path}"
            except Exception as e:
                return False, f"Error deleting {path}: {e}"


# ─── Interactive UI ───────────────────────────────────────────────────────────

def interactive_select(items: list[CleanableItem], pre_select_safe: bool = True) -> list[CleanableItem]:
    """Interactive toggle selection of items. Returns selected items."""
    if not items:
        print(Color.dim("  No items to select."))
        return []

    if pre_select_safe:
        for item in items:
            if item.status == Status.ORPHANED:
                item.selected = True
            elif item.status == Status.INACTIVE and item.kind in (
                ItemKind.SIM_CACHE, ItemKind.APP_CACHE,
            ):
                item.selected = True

    while True:
        print()
        print(Color.bold("  Select items to delete:"))
        print(Color.dim("  Toggle: type number | a=select all | n=select none | d=delete selected | q=quit"))
        print()

        for idx, item in enumerate(items, 1):
            check = Color.green(CHAR_BULLET_FILLED) if item.selected else Color.dim(CHAR_BULLET_EMPTY)
            name = item.name
            if len(name) > 38:
                name = name[:35] + "..."
            kind_tag = Color.dim(f"[{item.kind.value}]")
            warn = ""
            if item.status == Status.ACTIVE:
                warn = Color.red(f" {CHAR_WARN} ACTIVE")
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
            nums = re.findall(r"\d+", choice)
            for num_str in nums:
                num = int(num_str)
                if 1 <= num <= len(items):
                    items[num - 1].selected = not items[num - 1].selected


def confirm_deletion(items: list[CleanableItem], dry_run: bool = False) -> bool:
    """Show summary and get confirmation."""
    print()
    if dry_run:
        print(Color.yellow(Color.bold("  DRY RUN - no files will be deleted")))
        print()

    total = sum(i.size_bytes for i in items)
    active_items = [i for i in items if i.status == Status.ACTIVE]
    sudo_items = [i for i in items if i.needs_sudo]

    print(Color.bold(f"  About to delete {len(items)} items ({format_bytes(total)}):"))
    print()

    for item in items:
        prefix = Color.red(f"  {CHAR_CHECK}")
        warn = ""
        if item.status == Status.ACTIVE:
            warn = Color.red(f" {CHAR_ARROW} ACTIVE!")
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
    print(Color.dim("  " + CHAR_HDASH * 30))
    if dry_run:
        print(Color.yellow(f"  DRY RUN: would free {format_bytes(freed)}"))
    else:
        print(Color.green(f"  Freed: {format_bytes(freed)}"))
    if fail_count:
        print(Color.red(f"  Failed: {fail_count} item(s)"))
    print()


# ─── Full Scan ────────────────────────────────────────────────────────────────

def full_scan(scan_dir: Path | None = None) -> tuple[list[Section], list[CleanableItem]]:
    """Run all scanners. Returns (sections, flat_items)."""
    spinner = Spinner("Scanning developer storage").start()

    sections: list[Section] = []

    if IS_MACOS:
        # macOS-specific scanners
        runtimes = scan_runtimes()
        devices, known_uuids = scan_devices()
        orphans = scan_orphaned_devices(known_uuids)
        sim_caches = scan_sim_caches()
        xcode_data = scan_xcode_data()
        homebrew = scan_homebrew()

        sections.extend([
            ("Simulators", "Runtimes", runtimes),
            ("Simulators", "Devices", devices),
            ("Simulators", "Orphaned Directories", orphans),
            ("Simulators", "Simulator Caches", sim_caches),
            ("Xcode", "DerivedData / Archives / Device Support", xcode_data),
            ("Development", "Homebrew", homebrew),
        ])

    if IS_WINDOWS:
        # Windows-specific scanners
        vs_data = scan_visual_studio()
        jetbrains = scan_jetbrains_caches()
        nuget = scan_nuget_cache()
        npm_cache = scan_npm_cache()
        yarn_cache = scan_yarn_cache()
        pnpm_cache = scan_pnpm_cache()
        pip_cache = scan_pip_cache()
        gradle = scan_gradle_cache()
        maven = scan_maven_cache()
        temp = scan_windows_temp()
        choco = scan_chocolatey()
        android = scan_android_avd()

        sections.extend([
            ("IDE Data", "Visual Studio", vs_data),
            ("IDE Data", "JetBrains", jetbrains),
            ("Package Managers", "NuGet Cache", nuget),
            ("Package Managers", "npm Cache", npm_cache),
            ("Package Managers", "Yarn Cache", yarn_cache),
            ("Package Managers", "pnpm Cache", pnpm_cache),
            ("Package Managers", "pip Cache", pip_cache),
            ("Build Tools", "Gradle Cache", gradle),
            ("Build Tools", "Maven Cache", maven),
            ("System", "Windows Temp", temp),
            ("System", "Chocolatey Cache", choco),
            ("Mobile Dev", "Android AVD", android),
        ])

    # Cross-platform scanners
    nm_root = scan_dir if scan_dir else Path.home()
    node_modules = scan_node_modules(nm_root)
    docker = scan_docker()
    app_caches = scan_app_caches()

    sections.extend([
        ("Development", "node_modules", node_modules),
        ("Development", "Docker", docker),
        ("App Caches", "Application Caches", app_caches),
    ])

    spinner.stop()

    all_items: list[CleanableItem] = []
    for _, _, items in sections:
        all_items.extend(items)

    return sections, all_items


# ─── CLI Modes ────────────────────────────────────────────────────────────────

def mode_analyze(scan_dir: Path | None = None) -> None:
    """Analyze and report only."""
    print_header()
    sections, _ = full_scan(scan_dir)
    print_report(sections)


def mode_cleanup(dry_run: bool = False, scan_dir: Path | None = None) -> None:
    """Jump to cleanup selection."""
    print_header()
    sections, all_items = full_scan(scan_dir)
    print_report(sections)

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


def mode_quick(dry_run: bool = False, scan_dir: Path | None = None) -> None:
    """Auto-select safe items for deletion."""
    print_header()
    sections, all_items = full_scan(scan_dir)
    print_report(sections)

    # Quick mode: auto-select safe items (caches that can be regenerated)
    # YES: orphaned dirs, sim caches, DerivedData, node_modules,
    #      Docker reclaimable, Homebrew cache, app caches, package manager caches
    # NO:  runtimes, devices, archives, device support, Android AVDs
    safe_kinds = {
        # Cross-platform
        ItemKind.NODE_MODULES,
        ItemKind.DOCKER,
        ItemKind.APP_CACHE,
        # macOS
        ItemKind.ORPHAN,
        ItemKind.SIM_CACHE,
        ItemKind.HOMEBREW,
        # Windows
        ItemKind.VS_DATA,
        ItemKind.NPM_CACHE,
        ItemKind.YARN_CACHE,
        ItemKind.PNPM_CACHE,
        ItemKind.PIP_CACHE,
        ItemKind.GRADLE_CACHE,
        ItemKind.MAVEN_CACHE,
        ItemKind.NUGET_CACHE,
        ItemKind.TEMP_FILES,
        ItemKind.CHOCO_CACHE,
        ItemKind.JETBRAINS_CACHE,
    }

    auto_selected = [
        i for i in all_items
        if i.size_bytes > 0 and (
            i.kind in safe_kinds
            or (i.kind == ItemKind.XCODE_DATA and i.name.startswith("DerivedData:"))
        )
    ]

    if not auto_selected:
        print(Color.green("  No safe items to clean!"))
        return

    total = sum(i.size_bytes for i in auto_selected)
    print(Color.bold(f"  Quick clean: {len(auto_selected)} items ({format_bytes(total)})"))

    if confirm_deletion(auto_selected, dry_run=dry_run):
        execute_deletion(auto_selected, dry_run=dry_run)
    else:
        print(Color.dim("  Cancelled."))


def mode_interactive(dry_run: bool = False, scan_dir: Path | None = None) -> None:
    """Full interactive mode: report then menu."""
    print_header()
    sections, all_items = full_scan(scan_dir)
    print_report(sections)

    if not all_items:
        print(Color.green("  No developer data found."))
        return

    # Calculate quick-clean items for display
    safe_kinds = {
        # Cross-platform
        ItemKind.NODE_MODULES,
        ItemKind.DOCKER,
        ItemKind.APP_CACHE,
        # macOS
        ItemKind.ORPHAN,
        ItemKind.SIM_CACHE,
        ItemKind.HOMEBREW,
        # Windows
        ItemKind.VS_DATA,
        ItemKind.NPM_CACHE,
        ItemKind.YARN_CACHE,
        ItemKind.PNPM_CACHE,
        ItemKind.PIP_CACHE,
        ItemKind.GRADLE_CACHE,
        ItemKind.MAVEN_CACHE,
        ItemKind.NUGET_CACHE,
        ItemKind.TEMP_FILES,
        ItemKind.CHOCO_CACHE,
        ItemKind.JETBRAINS_CACHE,
    }
    safe_items = [
        i for i in all_items
        if i.size_bytes > 0 and (
            i.kind in safe_kinds
            or (i.kind == ItemKind.XCODE_DATA and i.name.startswith("DerivedData:"))
        )
    ]
    all_non_empty = [i for i in all_items if i.size_bytes > 0]

    print(Color.bold("  What would you like to do?"))
    print()
    print(f"    {Color.cyan('[1]')} Interactive cleanup (select individual items)")
    print(f"    {Color.cyan('[2]')} Quick clean (safe items, {format_bytes(sum(i.size_bytes for i in safe_items))})")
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
            print(Color.green("  No safe items to clean!"))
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
    signal.signal(signal.SIGINT, lambda *_: (print("\n" + Color.dim("  Interrupted.")), sys.exit(130)))

    parser = argparse.ArgumentParser(
        prog="dev-cleaner",
        description="Cross-Platform Developer Storage Manager - analyze and clean developer caches and artifacts.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=textwrap.dedent("""\
            examples:
              dev-cleaner.py                          Interactive mode
              dev-cleaner.py --analyze                Report only
              dev-cleaner.py --cleanup                Jump to cleanup
              dev-cleaner.py --quick                  Auto-clean safe items
              dev-cleaner.py --dry-run --quick        Preview what quick clean would do
              dev-cleaner.py --scan-dir ~/Projects    Override node_modules search root
        """),
    )
    parser.add_argument("--analyze", action="store_true", help="Report only, no deletion")
    parser.add_argument("--cleanup", action="store_true", help="Jump to cleanup selection")
    parser.add_argument("--quick", action="store_true", help="Auto-select safe items for cleanup")
    parser.add_argument("--dry-run", action="store_true", help="Preview only, no actual deletion")
    parser.add_argument(
        "--scan-dir",
        type=Path,
        default=None,
        help="Root directory for node_modules search (default: ~)",
    )
    parser.add_argument("--version", action="version", version=f"dev-cleaner {VERSION}")

    args = parser.parse_args()

    if not sys.stdout.isatty():
        Color.disable()

    scan_dir = args.scan_dir

    if args.analyze:
        mode_analyze(scan_dir)
    elif args.quick:
        mode_quick(dry_run=args.dry_run, scan_dir=scan_dir)
    elif args.cleanup:
        mode_cleanup(dry_run=args.dry_run, scan_dir=scan_dir)
    else:
        mode_interactive(dry_run=args.dry_run, scan_dir=scan_dir)


if __name__ == "__main__":
    main()
