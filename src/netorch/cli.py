"""CLI entrypoint for network-orchestrator."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path

import uvicorn
from dotenv import load_dotenv

from .api import create_app
from .config import AppSettings, load_site_bundle
from .drivers import OmadaOpenApiDriver
from .engine import OrchestratorCoordinator
from .mcp_server import build_mcp_server
from .storage import FlightRecorder


def _cmd_check_site(site_dir: Path) -> int:
    bundle = load_site_bundle(site_dir)
    print(f"OK: Loaded site '{bundle.site.name}' ({bundle.site.site_id})")
    print(
        f"  Devices: {len(bundle.topology.devices)} | "
        f"Uplinks: {len(bundle.topology.links)} | "
        f"Power links: {len(bundle.topology.power_links)} | "
        f"Goals: {len(bundle.site.goals)}"
    )
    return 0


async def _run_bottlenecks(site_dir: Path, data_dir: Path, as_json: bool) -> int:
    settings = AppSettings(site_dir=site_dir, data_dir=data_dir, read_only=True)
    bundle = load_site_bundle(site_dir)
    recorder = FlightRecorder(data_dir)
    coord = OrchestratorCoordinator(bundle, recorder, settings)
    try:
        await coord.probe_all_capabilities()
        findings = coord.bottlenecks()
    finally:
        recorder.close()

    if as_json:
        print(json.dumps([f.model_dump(mode="json") for f in findings], indent=2))
        return 0

    print(f"\n=== Capability & Bottleneck Report: {bundle.site.name} ===\n")
    for f in findings:
        tag = f.status.upper()
        print(f"[{tag:8}] {f.goal_title} (assurance: {f.assurance})")
        print(f"           Reason: {f.plain_english_reason}")
        if f.limiting_devices:
            print(f"           Limiting: {', '.join(f.limiting_devices)}")
        if f.affected_downstream:
            print(f"           Downstream impact ({len(f.affected_downstream)}): {', '.join(f.affected_downstream)}")
        if f.manual_workaround:
            print(f"           Workaround: {f.manual_workaround}")
        if f.what_if_upgrade:
            print(f"           What-If Upgrade: {f.what_if_upgrade.action}")
            for u in f.what_if_upgrade.unlocks:
                print(f"             + Unlocks: {u}")
        print()
    return 0


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="netorch", description="network-orchestrator CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check-site", help="Validate SITE_DIR YAML schemas")
    p_check.add_argument("--site-dir", type=Path, default=Path("./examples/campus-site"))

    p_bn = sub.add_parser("bottlenecks", help="Run capability & bottleneck analysis against SITE_DIR")
    p_bn.add_argument("--site-dir", type=Path, default=Path("./examples/campus-site"))
    p_bn.add_argument("--data-dir", type=Path, default=Path("./data"))
    p_bn.add_argument("--env-file", type=Path, default=None)
    p_bn.add_argument("--json", action="store_true", dest="as_json")

    p_serve = sub.add_parser("serve", help="Run FastAPI server, dashboard, and background poller")
    p_serve.add_argument("--site-dir", type=Path, default=None)
    p_serve.add_argument("--data-dir", type=Path, default=None)
    p_serve.add_argument("--env-file", type=Path, default=None)
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8080)
    p_serve.add_argument(
        "--read-only",
        action="store_true",
        default=True,
        help="Strict shadow/read-only mode (default in v0.1)",
    )

    p_mcp = sub.add_parser("mcp", help="Run Read-Only Diagnostic MCP server (stdio or Tailscale)")
    p_mcp.add_argument("--site-dir", type=Path, default=Path("./examples/campus-site"))
    p_mcp.add_argument("--data-dir", type=Path, default=Path("./data"))
    p_mcp.add_argument("--bind-host", default="127.0.0.1")

    p_omada = sub.add_parser(
        "omada-probe",
        help="Test Omada Open API credentials, auto-discover siteId, and list live devices/clients",
    )
    p_omada.add_argument("--env-file", type=Path, default=None, help="Optional local .env file")
    p_omada.add_argument("--site-name", default="", help="Optional site name to match")
    p_omada.add_argument("--verify-tls", action="store_true", default=False)
    p_omada.add_argument(
        "--raw",
        action="store_true",
        default=False,
        help="Include secret-scrubbed raw sample payloads from /devices and /clients",
    )

    args = parser.parse_args(argv)

    if args.command == "check-site":
        raise SystemExit(_cmd_check_site(args.site_dir))

    if args.command == "bottlenecks":
        if args.env_file:
            load_dotenv(args.env_file, override=True)
        raise SystemExit(asyncio.run(_run_bottlenecks(args.site_dir, args.data_dir, args.as_json)))

    if args.command == "serve":
        if args.env_file:
            load_dotenv(args.env_file, override=True)
        overrides = {"read_only": args.read_only}
        if args.site_dir is not None:
            overrides["site_dir"] = args.site_dir
        if args.data_dir is not None:
            overrides["data_dir"] = args.data_dir
        settings = AppSettings(**overrides)
        app = create_app(settings)
        uvicorn.run(app, host=args.host, port=args.port)
        return

    if args.command == "mcp":
        settings = AppSettings(
            site_dir=args.site_dir,
            data_dir=args.data_dir,
            mcp_bind_host=args.bind_host,
            read_only=True,
        )
        mcp = build_mcp_server(settings)
        mcp.run()
        return

    if args.command == "omada-probe":
        if args.env_file:
            load_dotenv(args.env_file, override=True)
        else:
            load_dotenv()
        driver = OmadaOpenApiDriver()
        result = asyncio.run(
            driver.diagnose_connection(
                base_url=os.environ.get("OMADA_BASE_URL", ""),
                omadac_id=os.environ.get("OMADA_OMADAC_ID", ""),
                client_id=os.environ.get("OMADA_CLIENT_ID", ""),
                client_secret=os.environ.get("OMADA_CLIENT_SECRET", ""),
                api_key=os.environ.get("OMADA_API_KEY") or None,
                site_id=os.environ.get("OMADA_SITE_ID", ""),
                site_name=args.site_name or os.environ.get("OMADA_SITE_NAME", ""),
                verify_tls=args.verify_tls,
                include_raw=args.raw,
            )
        )
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
