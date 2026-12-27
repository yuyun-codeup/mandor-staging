"""Local notification command, explicitly separated from external delivery services."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def add_parser(choices: argparse._SubParsersAction) -> None:
    for name, help_text in (
        ("notify-init", "enroll a new private local Maildir for one observed project"),
        ("notify", "deliver or reconcile one committed review event to the enrolled Maildir"),
    ):
        cmd = choices.add_parser(name, help=help_text, allow_abbrev=False)
        cmd.add_argument("--config", type=Path, required=True)
        cmd.add_argument("--store-dir", type=Path, required=True)
        cmd.add_argument("--maildir", type=Path, required=True)
        if name == "notify":
            cmd.add_argument("--event-id", required=True)
        else:
            cmd.add_argument("--confirm-local-maildir", action="store_true")


def run(args: argparse.Namespace) -> int:
    from mandor.sandbox_config import read_json, validate_config
    from mandor.sandbox_maildir import check_store_binding, deliver, enroll
    from mandor.sandbox_review_store import open_store

    config = validate_config(read_json(args.config))
    project = config["project_id"]
    if not (args.store_dir / "mandor-review.sqlite").is_file():
        raise ValueError("review store required")
    with open_store(args.store_dir) as store:
        check_store_binding(store, config)
        if args.sandbox_action == "notify-init":
            if not args.confirm_local_maildir:
                raise ValueError("explicit local Maildir confirmation required")
            enroll(store, project, args.maildir)
            state = "enrolled"
        else:
            state = deliver(store, project, args.event_id, args.maildir)
    result = {"delivery": state, "channel": "local_maildir", "external_delivery": False,
              "publish_authorized": False}
    if args.sandbox_action == "notify":
        result["event_id"] = args.event_id
    print(json.dumps(result, sort_keys=True))
    return 0 if state in {"enrolled", "delivered", "already_delivered", "reconciled"} else 3
