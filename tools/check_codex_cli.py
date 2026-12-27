"""No-account interoperability check with the actual pinned Codex CLI inside Docker."""

import hashlib
import json
import sys
from pathlib import Path

from mandor.codex_runtime import container_review
from mandor.codex_source import git_blob


def fixture_response(native, model, deadline):
    assert "def sample" in json.dumps(native["input"])
    assert isinstance(native["input"], list) and len(native["input"]) > 0
    # Native 0.180.0 can place instructions in developer input and omit the optional root key.
    assert isinstance(native.get("instructions", ""), str) and native["model"] == model
    assert native["tools"] == [] and native["store"] is False
    assert model == "gpt-5.4" and deadline > 0
    answer = "The sample returns x plus one."
    msg = {
        "type": "message", "id": "msg_mandor", "role": "assistant", "status": "completed",
        "content": [{"type": "output_text", "text": answer, "annotations": []}],
    }
    response = {
        "id": "resp_mandor", "object": "response", "created_at": 1, "model": model,
        "status": "completed", "output": [msg], "usage": {
            "input_tokens": 20, "output_tokens": 8, "total_tokens": 28,
        },
    }
    frames = [
        {"type": "response.created", "response": {**response, "status": "in_progress", "output": []}},
        {"type": "response.output_item.added", "output_index": 0,
         "item": {**msg, "status": "in_progress", "content": []}},
        {"type": "response.content_part.added", "item_id": msg["id"], "output_index": 0,
         "content_index": 0, "part": {**msg["content"][0], "text": ""}},
        {"type": "response.output_text.delta", "item_id": msg["id"], "output_index": 0,
         "content_index": 0, "delta": answer},
        {"type": "response.output_text.done", "item_id": msg["id"], "output_index": 0,
         "content_index": 0, "text": answer},
        {"type": "response.content_part.done", "item_id": msg["id"], "output_index": 0,
         "content_index": 0, "part": msg["content"][0]},
        {"type": "response.output_item.done", "output_index": 0, "item": msg},
        {"type": "response.completed", "response": response},
    ]
    return b"".join(
        f"event: {f['type']}\ndata: {json.dumps({**f, 'sequence_number': i})}\n\n".encode()
        for i, f in enumerate(frames)
    )


if __name__ == "__main__":
    repo, revision, archive = Path.cwd(), sys.argv[1], Path(sys.argv[2])
    file = "examples/codex/sample.py"
    pin = hashlib.sha256((repo / file).read_bytes()).hexdigest()
    blob = git_blob(repo, revision, file, pin)
    result = container_review(archive, "Review this source:\n" + blob.decode(), "gpt-5.4", fixture_response)
    assert result == "The sample returns x plus one."
    print("Official Codex 0.180.0 exec and isolated Responses protocol succeeded; controlled/not live.")
