"""Verified operating-system integration helpers for launching Wispr Flow without faking status."""

from __future__ import annotations

import os
import platform
import subprocess
from pathlib import Path
from typing import Any


def detect_wispr_desktop_environment() -> dict[str, Any]:
    """Inspect whether Wispr Flow desktop integration is available on this host OS.

    Never claims a recording is active unless genuinely verified.
    """
    system = platform.system()
    in_docker = Path("/.dockerenv").exists()

    if in_docker or system != "Windows":
        return {
            "host_os": system,
            "in_docker": in_docker,
            "can_launch_from_server": False,
            "protocol_uri": "wispr-flow://",
            "desktop_installed": None,
            "desktop_process_running": None,
            "note": (
                "EventVoice is running inside a Linux container or non-Windows host; "
                "use the browser protocol link (wispr-flow://) or open Wispr Flow directly on your computer."
            ),
        }

    local_app_data = os.environ.get("LOCALAPPDATA", "")
    wispr_dir = Path(local_app_data) / "WisprFlow" if local_app_data else None
    installed = bool(wispr_dir and wispr_dir.exists())

    # Check if WisprFlow process is currently running (process presence only, NEVER recording state)
    process_running = False
    try:
        proc = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq Wispr Flow.exe"],
            capture_output=True,
            text=True,
            timeout=4,
            check=False,
        )
        process_running = "wispr" in proc.stdout.lower()
    except Exception:
        process_running = False

    return {
        "host_os": "Windows",
        "in_docker": False,
        "can_launch_from_server": True,
        "protocol_uri": "wispr-flow://",
        "desktop_installed": installed,
        "desktop_process_running": process_running,
        "note": (
            "Wispr Flow desktop detected on Windows. Start Notetaker manually inside Wispr Flow; "
            "EventVoice cannot start or stop Notetaker over MCP."
        ),
    }


def launch_wispr_desktop_app() -> dict[str, Any]:
    """Attempt verified OS launch of Wispr Flow on Windows via its registered wispr-flow:// URI."""
    env_info = detect_wispr_desktop_environment()
    if not env_info["can_launch_from_server"]:
        return {
            "launched": False,
            "fallback_protocol_uri": "wispr-flow://",
            "message": env_info["note"],
        }

    try:
        os.startfile("wispr-flow://")  # type: ignore[attr-defined]
        return {
            "launched": True,
            "fallback_protocol_uri": "wispr-flow://",
            "message": "Sent launch signal to Wispr Flow via wispr-flow:// protocol.",
        }
    except Exception as exc:
        return {
            "launched": False,
            "fallback_protocol_uri": "wispr-flow://",
            "message": f"Could not launch Wispr Flow automatically ({exc}). Please open Wispr Flow manually.",
        }
