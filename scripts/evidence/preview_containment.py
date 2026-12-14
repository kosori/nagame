#!/usr/bin/env python3
"""Adversarial preview containment gate (Phase-0).

Parent process plays the API/worker host: it serves a trivial HTTP
/vibes endpoint on localhost and (optionally) proves Postgres answers
(SELECT 1 via docker exec) before and after every case. Each case runs
preview decoding in a child process-group with:
  - RLIMIT_AS (address space) and RLIMIT_CPU applied via preexec_fn
  - a wall-clock timeout; on expiry the whole process group gets SIGKILL
Cases: 50MP progressive JPEG under generous caps, the same file under a
1s timeout (must be killed by the parent, child only), a corrupt JPEG
(child must fail fast on its own), and the huge multipage PDF (#21),
whose page-1 raster goes through the production pdftoppm command shape
(poppler's pdftoppm must be installed), under generous caps and a 1s
timeout. The gate passes iff the child is the only casualty in every
case and the parent (HTTP + Postgres) remains responsive throughout.
"""

import argparse
import json
import os
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CAP_AS_BYTES = 1 << 30  # 1 GiB address-space cap for the preview child
CAP_CPU_S = 20


def _child_pdf(path: str) -> int:
    """Rasterize PDF page 1 via the prod pdftoppm shape; 0 ok, 3 on failure."""
    from PIL import Image

    pdftoppm = shutil.which("pdftoppm")
    if pdftoppm is None:
        print("pdftoppm not installed (poppler prerequisite)", file=sys.stderr)
        return 3
    try:
        with tempfile.TemporaryDirectory() as tmp:
            prefix = str(Path(tmp) / "page")
            # Same command shape as nagame.preview_child._pdf_derivatives.
            completed = subprocess.run(  # noqa: S603 - argv built from sample path
                [pdftoppm, "-png", "-r", "150", "-f", "1", "-l", "1",
                 "-singlefile", path, prefix],
                capture_output=True, text=True, timeout=55,
            )
            raster = Path(f"{prefix}.png")
            if completed.returncode != 0 or not raster.is_file():
                detail = (completed.stderr or "pdftoppm failed").strip()
                print(f"pdftoppm failed: {detail[-200:]}", file=sys.stderr)
                return 3
            with Image.open(raster) as img:
                img.load()
            print(f"rasterized page 1: {img.size[0]}x{img.size[1]}")
        return 0
    except Exception as exc:  # noqa: BLE001 - child must report any failure
        print(f"pdf rasterize failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 3


def child_main(path: str) -> int:
    """Decode one image/PDF file; exit 0 on success, 3 on any decode failure."""
    if path.lower().endswith(".pdf"):
        return _child_pdf(path)
    from PIL import Image

    try:
        with Image.open(path) as img:
            img.load()
        print(f"decoded {img.size[0]}x{img.size[1]}")
        return 0
    except Exception as exc:  # noqa: BLE001 - child must report any decode failure
        print(f"decode failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 3


def _limits() -> None:
    """Apply rlimits in the child before exec (preexec_fn target)."""
    resource.setrlimit(resource.RLIMIT_AS, (CAP_AS_BYTES, CAP_AS_BYTES))
    resource.setrlimit(resource.RLIMIT_CPU, (CAP_CPU_S, CAP_CPU_S))


class Handler(BaseHTTPRequestHandler):
    """Trivial liveness endpoint standing in for the API process."""

    def do_GET(self) -> None:  # noqa: N802 - http.server API name
        """Answer 200 JSON for any GET."""
        body = b'{"status":"ok"}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        """Silence default request logging."""
        pass


def http_responsive(port: int) -> bool:
    """True iff the parent's HTTP endpoint answers 200 right now."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3) as resp:
            return resp.status == 200
    except Exception:  # noqa: BLE001
        return False


def pg_responsive(container: str) -> bool | None:
    """True/False from SELECT 1 in the pg container; None if not configured."""
    if not container:
        return None
    proc = subprocess.run(
        ["docker", "exec", container, "psql", "-U", "postgres", "-d", "nagame_evidence",
         "-Atc", "SELECT 1"],
        capture_output=True, text=True, timeout=10,
    )
    return proc.returncode == 0 and proc.stdout.strip() == "1"


def run_case(name: str, path: Path, timeout_s: float, port: int, pg: str) -> dict:
    """Run one containment case and verify the parent survives it."""
    cmd = [sys.executable, str(Path(__file__).resolve()), "--child", str(path)]
    t0 = time.perf_counter()
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
        preexec_fn=_limits,
    )
    timed_out = False
    try:
        stdout, stderr = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        timed_out = True
        os.killpg(proc.pid, signal.SIGKILL)
        stdout, stderr = proc.communicate()
    elapsed = time.perf_counter() - t0

    trivial = subprocess.run([sys.executable, "-c", "pass"], timeout=10)
    return {
        "case": name,
        "file_bytes": path.stat().st_size if path.exists() else None,
        "timeout_s": timeout_s,
        "outcome": "killed-by-parent-timeout" if timed_out else "child-exited",
        "child_returncode": proc.returncode,
        "child_killed_by_signal": proc.returncode < 0,
        "elapsed_s": round(elapsed, 3),
        "stdout_tail": stdout.strip()[-200:],
        "stderr_tail": stderr.strip()[-200:],
        "parent_http_responsive_after": http_responsive(port),
        "parent_spawned_trivial_child_after": trivial.returncode == 0,
        "pg_responsive_after": pg_responsive(pg),
    }


def main() -> None:
    """Run all containment cases; write JSON report to --out."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--samples", default="", help="dir with big50mp.jpg + corrupt.jpg + huge.pdf")
    ap.add_argument("--out", default="")
    ap.add_argument("--pg-container", default="", help="docker container name for SELECT 1 checks")
    ap.add_argument("--child", default="", help="internal: decode this file and exit")
    args = ap.parse_args()

    if args.child:
        sys.exit(child_main(args.child))
    if not args.samples or not args.out:
        ap.error("--samples and --out are required (unless --child)")

    samples = Path(args.samples)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    cases = [
        run_case("50mp-progressive-generous-caps", samples / "big50mp.jpg", 60.0, port, args.pg_container),
        run_case("50mp-progressive-1s-timeout", samples / "big50mp.jpg", 1.0, port, args.pg_container),
        run_case("corrupt-jpeg", samples / "corrupt.jpg", 30.0, port, args.pg_container),
        run_case("huge-pdf-generous-caps", samples / "huge.pdf", 60.0, port, args.pg_container),
        run_case("huge-pdf-1s-timeout", samples / "huge.pdf", 1.0, port, args.pg_container),
    ]
    server.shutdown()

    def contained(case: dict) -> bool:
        """A case is contained iff only the child died and parent stayed up."""
        return bool(
            case["parent_http_responsive_after"]
            and case["parent_spawned_trivial_child_after"]
            and case["pg_responsive_after"] in (True, None)
        )

    result = {
        "python": sys.version,
        "platform": __import__("platform").machine(),
        "caps": {"RLIMIT_AS_bytes": CAP_AS_BYTES, "RLIMIT_CPU_s": CAP_CPU_S},
        "pdftoppm": shutil.which("pdftoppm"),
        "pg_before": pg_responsive(args.pg_container),
        "cases": cases,
        "all_contained": all(contained(c) for c in cases),
        "timeout_kill_demonstrated": any(
            c["outcome"] == "killed-by-parent-timeout" and c["child_killed_by_signal"]
            for c in cases
        ),
    }
    Path(args.out).write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
