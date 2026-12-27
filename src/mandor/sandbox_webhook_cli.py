"""Operator-facing, scoped GitHub webhook listen/capture/reconcile commands."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from mandor.sandbox_config import _pairs, read_json, validate_config, write_new_json
from mandor.sandbox_webhook import MAX_BODY, binding, existing, private_bytes, receive, verifier
from mandor.sandbox_webhook_http import listen


def add_parser(choices: argparse._SubParsersAction) -> None:
    for name in ("webhook-listen", "webhook-capture", "webhook-reconcile"):
        command = choices.add_parser(name, allow_abbrev=False)
        command.add_argument("--config", required=True, type=Path)
        command.add_argument("--run-id", required=True, type=int)
        command.add_argument("--attempt", required=True, type=int)
        command.add_argument("--store-dir", required=True, type=Path)
        command.add_argument("--evidence", required=True, type=Path)
        if name == "webhook-capture":
            command.add_argument("--body", required=True, type=Path)
            command.add_argument("--headers", required=True, type=Path)
        if name == "webhook-listen":
            command.add_argument("--port", type=int, default=8765)
            command.add_argument("--timeout", type=int, default=60)
            command.add_argument("--allow-loopback", action="store_true", required=True)
        if name == "webhook-reconcile":
            command.add_argument("--allow-network", action="store_true", required=True)


def run(args: argparse.Namespace) -> int:
    config = validate_config(read_json(args.config))
    binding(config, args.run_id, args.attempt)
    if os.path.lexists(args.evidence):
        raise FileExistsError()
    if args.sandbox_action == "webhook-reconcile":
        from mandor.sandbox_cli import _observe

        received = existing(config, args.run_id, args.attempt, args.store_dir)
        observed = _observe(config, args.run_id, args.attempt)
        result = {"schema": "mandor.sandbox.webhook-reconcile.v1", "receipt": received,
                  "result_source": "independent_github_get", "observation": observed,
                  "publish_authorized": False, "release_authorized": False}
    else:
        signer = verifier()
        capture = args.sandbox_action == "webhook-capture"

        def accept(headers: dict, body: bytes) -> dict:
            return receive(config, args.run_id, args.attempt, args.store_dir,
                           "operator_capture" if capture else "loopback_received",
                           body, headers, signer)

        if capture:
            headers = json.loads(private_bytes(args.headers, 2048).decode(), object_pairs_hook=_pairs)
            result = accept(headers, private_bytes(args.body, MAX_BODY))
        else:
            def ready(port: int) -> None:
                print(json.dumps({"listening": "127.0.0.1", "port": port}), flush=True)

            result = listen(args.port, args.timeout, accept, ready)
    write_new_json(args.evidence, result)
    print(json.dumps(result, sort_keys=True))
    if args.sandbox_action == "webhook-reconcile":
        return {"succeeded": 0, "failed": 1}.get(observed["state"], 3)
    return 0
