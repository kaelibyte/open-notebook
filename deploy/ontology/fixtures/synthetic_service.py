#!/usr/bin/env python3
"""Small standard-library HTTP fixture for protected deployment tests."""

import argparse
import json
import struct
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HITS = []
HITS_LOCK = threading.Lock()
ROLE = "unknown"
ARTIFACT_DIR = Path("/tmp/ontology-fixture-hits")


def _record(request, body=b""):
    with HITS_LOCK:
        HITS.append(
            {"method": request.command, "path": request.path, "body_bytes": len(body)}
        )
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    with (ARTIFACT_DIR / "hits.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(HITS[-1]) + "\n")


def _chat_response(payload):
    content = "Synthetic local answer"
    request_text = json.dumps(payload).lower()
    if "formulate your search queries" in request_text:
        content = json.dumps(
            {
                "reasoning": "A single synthetic local search is sufficient.",
                "searches": [
                    {
                        "term": "synthetic",
                        "instructions": "Find the synthetic requirement.",
                    }
                ],
            }
        )
    elif (
        "outline" in request_text
        or "transcript" in request_text
        or "podcast" in request_text
    ):
        content = json.dumps(
            {
                "title": "Synthetic podcast",
                "description": "A local synthetic episode",
                "segments": [
                    {"speaker": "Host", "text": "This is a synthetic local podcast."}
                ],
            }
        )
    return {
        "id": "chatcmpl-ontology-synthetic",
        "object": "chat.completion",
        "created": 0,
        "model": payload.get("model", "synthetic"),
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }


def _embedding_response(payload):
    inputs = payload.get("input", [])
    if isinstance(inputs, str):
        inputs = [inputs]
    data = []
    vector = [0.25] * 16
    for index, _value in enumerate(inputs):
        data.append(
            {
                "object": "embedding",
                "index": index,
                "embedding": vector,
            }
        )
    return {
        "object": "list",
        "data": data,
        "model": payload.get("model", "synthetic-embedding"),
        "usage": {"prompt_tokens": 1, "total_tokens": 1},
    }


def _wav_bytes():
    sample_rate = 8000
    sample_count = 800
    frames = b"".join(
        struct.pack("<h", 1200 if (index // 20) % 2 else -1200)
        for index in range(sample_count)
    )
    path = ARTIFACT_DIR / "speech.wav"
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(sample_rate)
        output.writeframes(frames)
    return path.read_bytes()


class Handler(BaseHTTPRequestHandler):
    server_version = "OntologySynthetic/1.0"

    def log_message(self, format, *args):
        print(f"{ROLE} {format % args}", flush=True)

    def _send(self, status, payload, content_type="application/json"):
        if isinstance(payload, bytes):
            body = payload
        else:
            body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in {"/__hits"}:
            with HITS_LOCK:
                self._send(200, HITS)
            return
        _record(self)
        if self.path in {"/health", "/healthz", "/status", "/api/version"}:
            self._send(200, {"status": "ok", "role": ROLE, "version": "synthetic"})
        elif self.path in {"/v1/models", "/api/tags"}:
            self._send(
                200,
                {
                    "object": "list",
                    "data": [{"id": "synthetic", "object": "model"}],
                    "models": [{"name": "synthetic"}],
                },
            )
        else:
            self._send(200, {"status": "ok", "role": ROLE})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        _record(self, body)
        if self.path == "/v1/chat/completions":
            self._send(200, _chat_response(json.loads(body or b"{}")))
        elif self.path == "/v1/embeddings":
            self._send(200, _embedding_response(json.loads(body or b"{}")))
        elif self.path == "/v1/audio/speech":
            self._send(200, _wav_bytes(), "audio/wav")
        elif self.path == "/v1/audio/transcriptions":
            self._send(200, {"text": "Synthetic local transcription"})
        else:
            self._send(200, {"status": "ok", "role": ROLE, "result": "synthetic"})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--role", required=True)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    ROLE = args.role
    ARTIFACT_DIR = ARTIFACT_DIR / ROLE
    server = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    print(f"synthetic {ROLE} listening on {args.port}", flush=True)
    server.serve_forever()
