"""Start one search engine in its own container with fixed limits, and read what it uses.

Each benchmark run gets a fresh container named `atlas-bench-<engine>` on its own port, so it
never touches the containers of a running stack, and removes it when the run ends. Both engines
get the same CPU and memory limits.
"""

import json
import re
import subprocess
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

OPENSEARCH_IMAGE = "opensearchproject/opensearch:3.5.0"
QDRANT_IMAGE = "qdrant/qdrant:v1.21.0"
PORTS = {"opensearch": (19200, 9200), "qdrant": (16333, 6333)}
DATA = {"opensearch": "/usr/share/opensearch/data", "qdrant": "/qdrant/storage"}


def docker(*args: str, check: bool = True) -> str:
    # The arguments are built in this file, never from input.
    done = subprocess.run(  # noqa: S603
        ["docker", *args],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    if check and done.returncode != 0:
        raise RuntimeError(f"docker {' '.join(args[:3])} failed: {done.stderr.strip()[:500]}")
    return done.stdout.strip()


UNITS: dict[str, float] = {
    "B": 1,
    "KiB": 1024,
    "MiB": 1024**2,
    "GiB": 1024**3,
    "TiB": 1024**4,
    "kB": 1e3,
    "KB": 1e3,
    "MB": 1e6,
    "GB": 1e9,
    "TB": 1e12,
}


def parse_size(text: str) -> float:
    """Bytes from the way `docker stats` writes them, such as 1.25GiB."""
    m = re.match(r"([\d.]+)\s*([KMGTk]?i?B)", text.strip())
    if not m:
        raise ValueError(f"not a size: {text!r}")
    return float(m.group(1)) * UNITS[m.group(2)]


@dataclass
class Engine:
    kind: str
    cpus: float = 8
    memory_gb: float = 14
    heap_gb: float = 4  # OpenSearch only; the rest of the limit is file cache
    version: str = ""
    startup_seconds: float = 0.0
    image_mb: float = 0.0
    samples: list[float] = field(default_factory=list)

    @property
    def container(self) -> str:
        return f"atlas-bench-{self.kind}"

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{PORTS[self.kind][0]}"

    def start(self) -> None:
        image = OPENSEARCH_IMAGE if self.kind == "opensearch" else QDRANT_IMAGE
        host, inner = PORTS[self.kind]
        args = ["run", "-d", "--name", self.container, "--cpus", str(self.cpus)]
        args += ["--memory", f"{self.memory_gb}g", "--memory-swap", f"{self.memory_gb}g"]
        args += ["-p", f"127.0.0.1:{host}:{inner}"]
        if self.kind == "opensearch":
            args += ["--ulimit", "memlock=-1:-1", "--ulimit", "nofile=65536:65536"]
            heap = int(self.heap_gb * 1024)
            for k, v in {
                "discovery.type": "single-node",
                "DISABLE_SECURITY_PLUGIN": "true",
                "DISABLE_INSTALL_DEMO_CONFIG": "true",
                "cluster.routing.allocation.disk.threshold_enabled": "false",
                "bootstrap.memory_lock": "true",
                "OPENSEARCH_JAVA_OPTS": f"-Xms{heap}m -Xmx{heap}m",
            }.items():
                args += ["-e", f"{k}={v}"]
        docker("rm", "-f", self.container, check=False)
        began = time.monotonic()
        docker(*args, image)
        path = "/_cluster/health" if self.kind == "opensearch" else "/readyz"
        while True:
            try:
                r = httpx.get(self.url + path, timeout=2)
                if r.status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if time.monotonic() - began > 300:
                raise RuntimeError(f"{self.kind} did not start in 5 minutes")
            time.sleep(0.25)
        self.startup_seconds = time.monotonic() - began
        root = httpx.get(self.url, timeout=5).json()
        version = root["version"]
        self.version = version["number"] if isinstance(version, dict) else str(version)
        size = docker("image", "inspect", image, "--format", "{{.Size}}")
        self.image_mb = int(size) / 1e6

    def stop(self) -> None:
        docker("rm", "-f", self.container, check=False)

    def memory_mb(self) -> float:
        line = docker("stats", "--no-stream", "--format", "{{.MemUsage}}", self.container)
        used = parse_size(line.split("/")[0]) / 1024**2
        self.samples.append(used)
        return used

    def anonymous_mb(self) -> float:
        """Memory the process itself holds, without the file cache the kernel can take back."""
        for path in ("/sys/fs/cgroup/memory.stat", "/sys/fs/cgroup/memory/memory.stat"):
            text = docker("exec", self.container, "cat", path, check=False)
            m = re.search(r"^(?:anon|total_rss) (\d+)", text, re.M)
            if m:
                return int(m.group(1)) / 1024**2
        return 0.0

    def disk_mb(self) -> float:
        out = docker("exec", self.container, "du", "-sk", DATA[self.kind], check=False)
        return float(out.split()[0]) / 1024 if out else 0.0

    def limits(self) -> dict[str, Any]:
        return {"cpus": self.cpus, "memory_gb": self.memory_gb, "heap_gb": self.heap_gb}


def settle(engine: Engine, name: str, chunks: int, *, timeout: float = 3600) -> dict[str, Any]:
    """Wait until the graph covers every chunk, so that nothing timed afterwards is a scan of
    data the engine has not indexed yet. Returns how long it took and what the engine reports."""
    began = time.monotonic()
    with httpx.Client(base_url=engine.url, timeout=timeout) as c:
        if engine.kind == "opensearch":
            c.post(f"/{name}/_refresh").raise_for_status()
            # One segment, so the measurement does not depend on how far background merging got.
            c.post(f"/{name}/_forcemerge", params={"max_num_segments": 1}).raise_for_status()
            c.post(f"/{name}/_refresh").raise_for_status()
            segments = c.get(f"/_cat/segments/{name}", params={"format": "json"}).json()
            info: dict[str, Any] = {
                "segments": len(segments),
                "docs": sum(int(s["docs.count"]) for s in segments),
            }
        else:
            # Done when the optimizers report green and the indexed count has stopped moving.
            # Qdrant leaves small segments without a graph, so the share covered is recorded,
            # and at benchmark sizes most of the data must be in the graph.
            quiet, last = 0, -1
            while quiet < 10:
                got = c.get(f"/collections/{name}").json()["result"]
                indexed = got["indexed_vectors_count"]
                quiet = quiet + 1 if got["status"] == "green" and indexed == last else 0
                last = indexed
                if time.monotonic() - began > timeout:
                    raise RuntimeError(f"Qdrant did not finish indexing: {json.dumps(got)[:400]}")
                time.sleep(1)
            share = got["indexed_vectors_count"] / max(got["points_count"], 1)
            if chunks >= 20_000 and share < 0.9:
                raise RuntimeError(f"only {share:.0%} of the points are in Qdrant's graph")
            info = {
                "segments": got["segments_count"],
                "docs": got["points_count"],
                "indexed_vectors": got["indexed_vectors_count"],
                "indexed_share": share,
                # Which payload fields also get graph links, as the server reports it.
                "payload_indexes": {
                    k: v.get("params") for k, v in got.get("payload_schema", {}).items()
                },
            }
    info["seconds"] = time.monotonic() - began
    return info
