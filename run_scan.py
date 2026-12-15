#!/usr/bin/env python3
"""CLI utility to scan the local network for IP cameras and NVRs.

Usage:
    python3 run_scan.py [--subnet 192.168.1.0/24] [--timeout 4.0] [--json] [--verbose]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

# Ensure sibling modules resolve cleanly regardless of current working directory
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import scanner  # noqa: E402


def _format_table(cameras: list[dict]) -> str:
    headers = ["IP", "Vendor", "Model / Name", "Ports", "Protocols", "Auth", "Perm", "Conf", "Sources"]
    rows: list[list[str]] = []

    for cam in cameras:
        label = cam["model"] if cam["model"] else cam["name"]
        if cam["model"] and cam["name"] and cam["model"] not in cam["name"]:
            label = f"{cam['model']} ({cam['name']})"
        if len(label) > 32:
            label = label[:29] + "..."

        ports_str = ",".join(str(p) for p in cam["open_ports"]) if cam["open_ports"] else "-"
        protos_str = ",".join(cam["protocols"]) if cam["protocols"] else "-"
        auth_str = "yes" if cam["requires_auth"] else "no"
        perm_str = "yes" if cam.get("requires_permission") else "no"
        sources_str = ",".join(cam["discovery_sources"]) if cam["discovery_sources"] else "-"

        rows.append(
            [
                cam["ip"],
                cam["vendor"],
                label,
                ports_str,
                protos_str,
                auth_str,
                perm_str,
                cam["confidence"],
                sources_str,
            ]
        )

    widths = [len(h) for h in headers]
    for row in rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], len(cell))

    sep = "+-" + "-+-".join("-" * w for w in widths) + "-+"
    header_line = "| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(headers)) + " |"
    lines = [sep, header_line, sep]
    for row in rows:
        lines.append("| " + " | ".join(row[i].ljust(widths[i]) for i in range(len(headers))) + " |")
    lines.append(sep)
    return "\n".join(lines)


def _format_mobile_table(mobile_devices: list[dict]) -> str:
    headers = ["Name", "Brand", "Model", "IP", "MAC", "Sources"]
    rows: list[list[str]] = []

    for dev in mobile_devices:
        name = dev.get("name") or "-"
        if len(name) > 34:
            name = name[:31] + "..."
        brand = dev.get("brand") or "Unknown"
        if len(brand) > 30:
            brand = brand[:27] + "..."
        model = dev.get("model") or "Unknown"
        if len(model) > 30:
            model = model[:27] + "..."
        ip = dev.get("ip") or "-"
        mac = dev.get("mac") or "-"
        sources_list = dev.get("discovery_sources") or []
        sources_str = ",".join(sources_list) if sources_list else "-"

        rows.append([name, brand, model, ip, mac, sources_str])

    widths = [len(h) for h in headers]
    for row in rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], len(cell))

    sep = "+-" + "-+-".join("-" * w for w in widths) + "-+"
    header_line = "| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(headers)) + " |"
    lines = [sep, header_line, sep]
    for row in rows:
        lines.append("| " + " | ".join(row[i].ljust(widths[i]) for i in range(len(headers))) + " |")
    lines.append(sep)
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Standards-based local network IP camera, NVR, and mobile device scanner."
    )
    parser.add_argument(
        "--subnet",
        default=None,
        help="CIDR subnet to scan (e.g. 192.168.1.0/24). Auto-detects active LAN /24 if omitted.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=4.0,
        help="Scan timeout budget in seconds (default: 4.0).",
    )
    parser.add_argument(
        "--no-local",
        action="store_true",
        help="Skip local built-in / USB webcam discovery.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output discovered cameras and mobile devices as formatted JSON.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Print detected interface/subnet and timing details to stderr.",
    )
    args = parser.parse_args(argv)

    net_info = scanner.detect_local_network(subnet_override=args.subnet)
    if args.verbose or not args.json:
        stream = sys.stderr if args.json else sys.stdout
        print(
            f"Scanning {net_info['subnet']} "
            f"(interface={net_info['interface']}, local_ip={net_info['local_ip']}, "
            f"timeout={args.timeout:.1f}s, include_local={not args.no_local})...",
            file=stream,
        )

    start = time.monotonic()
    result = scanner.discover_network(
        subnet=args.subnet,
        timeout=args.timeout,
        include_local=not args.no_local,
    )
    cameras = result.get("cameras", [])
    mobile_devices = result.get("mobile_devices", [])
    elapsed = time.monotonic() - start

    if args.json:
        print(json.dumps({"cameras": cameras, "mobile_devices": mobile_devices}, indent=2))
        if args.verbose:
            print(
                f"Found {len(cameras)} camera(s) and {len(mobile_devices)} mobile device(s) in {elapsed:.2f}s.",
                file=sys.stderr,
            )
        return 0

    print("\n=== Cameras ===")
    if not cameras:
        print(f"No IP cameras or NVRs detected on {net_info['subnet']}.")
    else:
        print(_format_table(cameras))
        print(f"\nFound {len(cameras)} camera(s).")
        print("\nCandidate Stream / RTSP URLs:")
        for cam in cameras:
            first_rtsp = cam["rtsp_urls"][0] if cam["rtsp_urls"] else "-"
            mac_str = f" [{cam['mac']}]" if cam["mac"] else ""
            print(f"  - {cam['id']} ({cam['vendor']}{mac_str}): {first_rtsp}")

    print("\n=== Mobile Devices on Network ===")
    if not mobile_devices:
        print(f"No mobile devices detected on {net_info['subnet']}.")
    else:
        print(_format_mobile_table(mobile_devices))
        print(f"\nFound {len(mobile_devices)} mobile device(s).")

    print(f"\nScan completed in {elapsed:.2f}s.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
