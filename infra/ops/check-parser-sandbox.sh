#!/usr/bin/env bash
# Checks, against the running Compose stack, that the parser service is walled in.
# Used by the e2e CI job and runnable by hand:  infra/ops/check-parser-sandbox.sh
set -euo pipefail

echo "parser: no route to the internet, no other services, no secrets, nothing writable"
docker compose exec -T parser python - <<'PY'
import os, socket, sys

def refuses(host, port):
    s = socket.socket(); s.settimeout(3)
    try:
        s.connect((host, port))
    except OSError:
        return True
    finally:
        s.close()
    return False

failures = []
if not refuses("1.1.1.1", 443):
    failures.append("reached the internet at 1.1.1.1")
for name in ("postgres", "redis", "qdrant", "opensearch", "seaweedfs", "keycloak", "api"):
    try:
        socket.getaddrinfo(name, None)
        failures.append(f"resolved {name}")
    except socket.gaierror:
        pass
# Every setting the other services use starts with ATLAS_. Only the parser's own may be present.
leaked = [k for k in os.environ if k.startswith("ATLAS_") and not k.startswith("ATLAS_PARSER_")]
leaked += [k for k in os.environ if any(w in k for w in ("PASSWORD", "SECRET", "TOKEN"))]
if leaked:
    failures.append(f"environment holds {leaked}")
for path in ("/app/x", "/etc/x", "/usr/x"):
    try:
        open(path, "w")
        failures.append(f"could write {path}")
    except OSError:
        pass
if os.getuid() == 0:
    failures.append("runs as root")
caps = [l for l in open("/proc/self/status") if l.startswith("CapEff")][0].split()[1]
if int(caps, 16) != 0:
    failures.append(f"has capabilities {caps}")
if failures:
    print("FAIL:", *failures, sep="\n  ")
    sys.exit(1)
print("ok")
PY

echo "parser: reads a dense five-page scan offline, and how long and how much memory that takes"
docker compose exec -T parser python - <<'PY'
import io, json, sys, time, urllib.request
from PIL import Image, ImageDraw, ImageFont

font = ImageFont.load_default(size=22)
pages = []
for n in range(5):
    im = Image.new("RGB", (1240, 1754), "white")  # A4 at 150 dpi
    draw = ImageDraw.Draw(im)
    for row in range(40):
        draw.text((80, 80 + row * 40), f"Page {n + 1} line {row + 1}: the quarterly figure for site {row * 7 + n} was {4400 + row} units and code 4417.", fill="black", font=font)
    pages.append(im)
buf = io.BytesIO()
pages[0].save(buf, "PDF", save_all=True, append_images=pages[1:], resolution=150.0)
pdf = buf.getvalue()

def call(path, headers):
    req = urllib.request.Request("http://127.0.0.1:8090" + path, data=pdf, headers={"X-Atlas-Mime": "application/pdf", **headers})
    return json.load(urllib.request.urlopen(req, timeout=180))

first = call("/parse", {})
if first["ocr_pages"] != [1, 2, 3, 4, 5]:
    print("FAIL: expected five scanned pages, got", first["ocr_pages"]); sys.exit(1)
began = time.monotonic()
body = call("/ocr", {"X-Atlas-Pages": "1,2,3,4,5"})
seconds = time.monotonic() - began
text = " ".join(s["text"] for s in body["sections"])
peak = "unknown"
for path in ("/sys/fs/cgroup/memory.peak", "/sys/fs/cgroup/memory/memory.max_usage_in_bytes"):
    try:
        peak = f"{int(open(path).read()) / 2**20:.0f} MB"
        break
    except OSError:
        pass
print(f"MEASURED five dense pages: {seconds:.1f} s wall, container peak memory {peak}, {len(text)} characters read")
if text.count("4417") < 100:
    print("FAIL: recognition read too little of the pages"); sys.exit(1)
if seconds > 80:
    print("FAIL: a batch took more than 80 s, close to the 90 s limit"); sys.exit(1)
print("ok")
PY

echo "parser: finds a picture to describe, offline"
docker compose exec -T parser python - <<'PY'
import io, json, sys, urllib.request
from PIL import Image, ImageDraw

im = Image.new("RGB", (400, 300), "white")
ImageDraw.Draw(im).rectangle((50, 50, 300, 250), fill=(40, 90, 200))
buf = io.BytesIO(); im.save(buf, "PNG")
req = urllib.request.Request(
    "http://127.0.0.1:8090/pictures", data=buf.getvalue(), headers={"X-Atlas-Mime": "image/png"}
)
body = json.load(urllib.request.urlopen(req, timeout=60))
if len(body["pictures"]) != 1:
    print("FAIL: expected one picture, got", len(body["pictures"])); sys.exit(1)
print("ok")
PY

echo "worker: can reach the parser"
docker compose exec -T worker python -c \
  "import urllib.request; print(urllib.request.urlopen('http://parser:8090/health').read().decode())"

echo "api: cannot reach the parser"
if docker compose exec -T api python -c \
  "import urllib.request; urllib.request.urlopen('http://parser:8090/health', timeout=3)" 2>/dev/null; then
  echo "FAIL: api reached the parser"; exit 1
fi
echo "ok"
