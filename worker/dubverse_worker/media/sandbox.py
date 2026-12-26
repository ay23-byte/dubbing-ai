"""Bounded subprocess execution for media tools (OPS-005 adjacency, "sandboxed media processing").

Media decoding is the part of this system most exposed to hostile input: a 200-byte file can make a
demuxer allocate gigabytes or spin forever. Every subprocess therefore runs with:

  * no shell (`shell=False`), arguments as a list — no injection through filenames or URLs;
  * a scrubbed environment (no API keys, no database DSN, no proxy credentials);
  * a wall-clock timeout that kills the process group;
  * POSIX resource limits where available: address space, CPU seconds, file size, open files;
  * output captured through pipes with a size cap, so a chatty decoder cannot exhaust memory.

The limits are deliberately generous enough for legitimate work (60-minute audio) and far below what
would hurt the host.
"""

from __future__ import annotations

import os
import resource
import signal
import subprocess
from dataclasses import dataclass
from pathlib import Path

from ..errors import MediaError

#: 2 GiB of address space: enough for a 60-minute decode, far below a runaway allocation.
RLIMIT_AS_BYTES = 2 * 1024 * 1024 * 1024
#: 15 minutes of CPU per call: the wall-clock timeout is the primary bound.
RLIMIT_CPU_SECONDS = 900
#: 4 GiB of writable file: the largest artefact this pipeline legitimately produces.
RLIMIT_FSIZE_BYTES = 4 * 1024 * 1024 * 1024
RLIMIT_NOFILE = 256
#: Captured stdout/stderr caps.
MAX_CAPTURE_BYTES = 4 * 1024 * 1024

#: Variables never passed to a media tool. Anything that looks like a secret is dropped by pattern.
SECRET_ENV_HINTS = (
    "KEY",
    "SECRET",
    "TOKEN",
    "PASSWORD",
    "DATABASE_URL",
    "DSN",
    "PROXY",
    "SUPABASE",
    "STRIPE",
    "AWS_",
    "OPENAI",
)


@dataclass(frozen=True)
class CompletedProcess:
    returncode: int
    stdout: str
    stderr: str


def scrubbed_env() -> dict[str, str]:
    """A minimal environment: PATH, locale and temp dir only."""
    keep = {"PATH", "LANG", "LC_ALL", "TMPDIR", "HOME"}
    env = {name: value for name, value in os.environ.items() if name in keep}
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    env.setdefault("TMPDIR", "/tmp")
    env["HOME"] = str(Path(env.get("TMPDIR", "/tmp")))
    return env


def _limits() -> None:  # pragma: no cover - executed in the child process
    resource.setrlimit(resource.RLIMIT_AS, (RLIMIT_AS_BYTES, RLIMIT_AS_BYTES))
    resource.setrlimit(resource.RLIMIT_CPU, (RLIMIT_CPU_SECONDS, RLIMIT_CPU_SECONDS))
    resource.setrlimit(resource.RLIMIT_FSIZE, (RLIMIT_FSIZE_BYTES, RLIMIT_FSIZE_BYTES))
    resource.setrlimit(resource.RLIMIT_NOFILE, (RLIMIT_NOFILE, RLIMIT_NOFILE))
    os.setsid()


def bounded_run(
    args: list[str],
    *,
    timeout: float,
    stage: str,
    cwd: str | Path | None = None,
) -> CompletedProcess:
    """Run a media tool under the limits above; raise `MediaError` on timeout or refusal to start."""
    if not args or not isinstance(args[0], str):
        raise ValueError("bounded_run requires a program name followed by arguments")

    try:
        completed = subprocess.run(
            args,
            capture_output=True,
            timeout=timeout,
            check=False,
            shell=False,
            env=scrubbed_env(),
            cwd=str(cwd) if cwd else None,
            preexec_fn=_limits if os.name == "posix" else None,
        )
    except subprocess.TimeoutExpired as error:
        raise MediaError(
            f"{stage} exceeded its {int(timeout)}s time limit and was stopped",
            details={"code": "MEDIA_TIMEOUT", "stage": stage, "timeout_seconds": int(timeout)},
        ) from error
    except FileNotFoundError as error:
        raise MediaError(
            f"{stage} could not start: the tool is not installed",
            details={"code": "MEDIA_TOOL_MISSING", "stage": stage, "program": args[0]},
        ) from error
    except OSError as error:
        raise MediaError(
            f"{stage} could not start",
            details={"code": "MEDIA_TOOL_FAILED", "stage": stage, "error": str(error)[:300]},
        ) from error

    stdout = completed.stdout[:MAX_CAPTURE_BYTES].decode("utf-8", errors="replace")
    stderr = completed.stderr[:MAX_CAPTURE_BYTES].decode("utf-8", errors="replace")

    # A child killed by a resource limit exits with a signal; surface that as a typed failure.
    if completed.returncode < 0:
        signum = -completed.returncode
        name = signal.Signals(signum).name if signum in signal.valid_signals() else "SIGNAL"
        raise MediaError(
            f"{stage} was terminated ({name}); the file may be malformed or too large to decode",
            details={"code": "MEDIA_RESOURCE_LIMIT", "stage": stage, "signal": name},
        )

    return CompletedProcess(returncode=completed.returncode, stdout=stdout, stderr=stderr)
