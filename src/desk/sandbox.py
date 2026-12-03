"""Python execution only inside a local, restricted Linux Docker container."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import uuid

IMAGE = "python:3.12-slim"


def command(docker, image, work, name, script):
    return [docker, "run", "--name", name, "--label", "desk.sandbox=true", "--rm", "--pull", "never",
            "--network", "none", "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--user", "65534:65534", "--memory", "256m", "--cpus", "1", "--pids-limit", "64",
            "--ulimit", "fsize=16777216:16777216", "--log-driver", "none",
            "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m", "--mount", f"type=bind,source={work},target=/work",
            "--workdir", "/work", image, "python", "-I", "-B", script]


def execute(code, work, timeout=30):
    docker = shutil.which("docker")
    if not docker:
        raise ValueError("SANDBOX_UNAVAILABLE: Install Docker Desktop with Linux containers; no host execution fallback")
    work = Path(work).resolve()
    work.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        work.chmod(0o777)  # Only this owned work directory is writable by the container UID.
    if any(c in str(work) for c in ",\r\n"):
        raise ValueError("Unsupported sandbox path")
    # Bind mounts must not expose host paths through links/junctions.
    for path in [work, *work.rglob("*")]:
        if path.is_symlink() or getattr(path.lstat(), "st_file_attributes", 0) & 0x400:
            raise ValueError("Links and Windows reparse points are not allowed in sandbox work")
    def inspect(*args):
        return subprocess.check_output([docker, *args], timeout=15, text=True, stderr=subprocess.STDOUT).strip()
    endpoint = json.loads(inspect("context", "inspect"))[0]["Endpoints"]["docker"]["Host"]
    if not endpoint.startswith(("npipe://", "unix://")) or os.getenv("DOCKER_HOST"):
        raise ValueError("Use a local Docker context without DOCKER_HOST")
    if inspect("info", "--format", "{{.OSType}}") != "linux":
        raise ValueError("Sandbox requires Linux containers")
    image = inspect("image", "inspect", IMAGE, "--format", "{{.Id}}")
    name = "desk-" + uuid.uuid4().hex
    script = "code_" + uuid.uuid4().hex + ".py"
    (work / script).write_text(code, encoding="utf-8")
    # A separate PID-1 supervisor keeps its timeout if the host is killed.
    # Generated code runs in a child, so it cannot cancel the supervisor's timer
    # by changing its own Python signal handlers.
    wrapper = "runner_" + uuid.uuid4().hex + ".py"
    (work / wrapper).write_text(
        "import subprocess, sys\n"
        f"child = subprocess.Popen([sys.executable, '-I', '-B', {script!r}])\n"
        "try:\n"
        f"    raise SystemExit(child.wait(timeout={timeout}))\n"
        "except subprocess.TimeoutExpired:\n"
        "    child.kill()\n    child.wait()\n    print('Sandbox timeout', flush=True)\n    raise SystemExit(124)\n", encoding="utf-8")
    process = None
    try:
        # Redirect to disk to avoid an unbounded in-memory capture; poll its size.
        with tempfile.TemporaryFile() as output:
            process = subprocess.Popen(command(docker, image, work, name, wrapper), stdout=output, stderr=subprocess.STDOUT)
            import time
            deadline = time.monotonic() + timeout + 10
            while process.poll() is None:
                if time.monotonic() >= deadline or os.fstat(output.fileno()).st_size > 65536:
                    raise ValueError("Sandbox timeout or output limit exceeded")
                time.sleep(0.05)
            output.seek(0)
            text = output.read(65537).decode("utf-8", errors="replace")
            if len(text.encode()) > 65536:
                raise ValueError("Sandbox output limit exceeded")
            return {"exit_code": process.returncode, "output": text, "network": "none", "image": image,
                    "working_directory": str(work), "script": script}
    finally:
        subprocess.run([docker, "rm", "-f", name], capture_output=True, timeout=15)
        if process and process.poll() is None:
            process.kill()
            process.wait()
