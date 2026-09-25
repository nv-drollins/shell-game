"""Provision and sync the starter NemoClaw sandboxes.

CLI twin of the ``POST /sandboxes`` provisioning path — both call
``create_nemoclaw_sandbox`` so the onboarding recipe has one home. The
launcher (``./reef up``) runs this before starting the backend; it is also
safe to run standalone to repair a host:

    backend/.venv/bin/python -m nemoclaw_reef.sandbox_onboard

Configuration comes from the same ``NEMOCLAW_REEF_*`` environment the backend
reads (model, endpoint URL, credentials). Running this while someone creates
a sandbox from the UI could interleave two ``nemoclaw onboard`` processes;
both paths are idempotent, so the worst case is a redundant no-op.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from nemoclaw_reef.claw_config import SANDBOX_WORKSPACES
from nemoclaw_reef.config import settings
from nemoclaw_reef.integrations.nemoclaw_cli import (
    create_nemoclaw_sandbox,
    destroy_nemoclaw_sandbox,
    ensure_compatible_endpoint_provider,
    get_nemoclaw_status,
    set_gateway_inference,
)

STARTER_SANDBOXES = tuple(workspace.name for workspace in SANDBOX_WORKSPACES)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m nemoclaw_reef.sandbox_onboard",
        description="Create missing starter sandboxes and sync their inference route.",
    )
    parser.add_argument(
        "--sandboxes",
        nargs="*",
        default=list(STARTER_SANDBOXES),
        help=f"Sandbox names to ensure (default: {' '.join(STARTER_SANDBOXES)})",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the actions without executing them.",
    )
    return parser.parse_args(argv)


async def _main(args: argparse.Namespace) -> int:
    model = (settings.nemoclaw_model or settings.llm_model).strip()
    endpoint_url = (settings.nemoclaw_endpoint_url or settings.llm_base_url).strip()

    print(f"model:    {model}")
    print(f"endpoint: {endpoint_url}")

    if args.dry_run:
        for name in args.sandboxes:
            print(f"[dry-run] would ensure sandbox: {name}")
        print("[dry-run] would sync compatible-endpoint provider and inference routes")
        return 0

    status = await get_nemoclaw_status()
    if not status.get("available"):
        print(f"error: {status.get('error') or 'nemoclaw/openshell CLI not available'}", file=sys.stderr)
        return 2
    live = {
        sandbox.get("name"): sandbox
        for sandbox in status.get("sandboxes") or []
        if isinstance(sandbox, dict)
    }

    provider = await ensure_compatible_endpoint_provider(endpoint_url)
    if not provider.get("ok"):
        print(f"[warn] compatible-endpoint provider update failed: {provider.get('error')}")

    failures: list[str] = []
    for name in args.sandboxes:
        existing = live.get(name)
        if existing is not None and existing.get("agent") not in (None, "hermes"):
            # Same name, wrong runtime (e.g. an OpenClaw sandbox left behind by
            # Claw & Order on this host). Every Shell Game sandbox runs Hermes.
            print(f"replacing: {name} (runs {existing.get('agent')}, Shell Game needs hermes)")
            destroyed = await destroy_nemoclaw_sandbox(name)
            if not destroyed.get("ok"):
                failures.append(name)
                print(f"[fail] {name}: could not destroy: {destroyed.get('error')}", file=sys.stderr)
                continue
            existing = None
        if existing is not None:
            print(f"exists: {name} (hermes)")
        else:
            print(f"onboarding: {name} (first run pulls sandbox images; this can take minutes)")
            result = await create_nemoclaw_sandbox(name)
            output = str(result.get("output") or "").strip()
            if output:
                print(output)
            if not result.get("ok"):
                failures.append(name)
                print(f"[fail] {name}: {result.get('error')}", file=sys.stderr)
                continue
            print(f"created: {name}")

    # One shared gateway route serves every sandbox; a model change on the
    # host propagates with a single gateway-level set.
    inference = await set_gateway_inference(model)
    if inference.get("ok"):
        print(f"inference route: compatible-endpoint / {model}")
    else:
        print(f"[warn] inference route sync failed: {inference.get('error')}")

    if failures:
        print(f"error: failed to onboard: {', '.join(failures)}", file=sys.stderr)
        return 1
    print(f"ok: {len(args.sandboxes)} sandbox(es) ready")
    return 0


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(_main(_parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
