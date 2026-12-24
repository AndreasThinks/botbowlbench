"""
An entrant's own model, e.g. a fine-tune, served inside their Kaggle notebook (bench/community.py).

The model is a public Hugging Face repository at one commit, ``hf:owner/name@<commit>``: a commit's files can't change,
so anyone can see later exactly which weights played. It runs on the notebook's GPU under vLLM, in a Python environment
of its own, and answers on this machine only. Nothing from the repository is executed: only safetensors weights are
loaded, and custom model code stays off.
"""
import os
import re
import subprocess
import sys
import time
from typing import Optional

from bench.kaggle import KaggleRunError

WEIGHTS_RE = re.compile(r"^hf:([A-Za-z0-9][\w.-]{0,95}/[\w.-]{1,96})@([0-9a-f]{40})$")
FILES = ["*.safetensors", "*.json", "*.txt", "*.model", "*.jinja"]
MAX_WEIGHTS_BYTES = 24 * 2 ** 30    # two T4s have 30 GB between them, and the context needs some
CONTEXT = 24_576
VLLM = "vllm==0.32.0"
ENV = "/tmp/own-model"              # outside the notebook's output folder
PORT = 8011
START_MINUTES = 25
# where Kaggle mounts the GPU driver; its benchmark image, unlike the ordinary notebooks' one, doesn't search there
DRIVER_BIN, DRIVER_LIB = "/opt/bin", "/usr/local/nvidia/lib64"


def parse(weights: str):
    m = WEIGHTS_RE.match(weights or "")
    if not m:
        raise ValueError("a model of your own is given as hf:owner/name@commit")
    return m.group(1), m.group(2)


def gpus(dev: str = "/dev") -> int:
    """How many GPUs the notebook has. Kaggle's benchmark image leaves nvidia-smi off the PATH, so count the devices."""
    return len([d for d in os.listdir(dev) if re.fullmatch(r"nvidia\d+", d)])


def _run(*cmd, **kw):
    out = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if out.returncode:
        raise KaggleRunError(f"{' '.join(cmd[:4])}... failed:\n{out.stdout[-1500:]}\n{out.stderr[-3000:]}")
    return out.stdout


def start(weights: str, log=print) -> dict:
    """Download and serve the model. Returns the seat settings that reach it (``provider: weights``)."""
    import requests

    repo, commit = parse(weights)
    n = gpus()
    if not n:
        raise KaggleRunError("this entry's model needs a GPU: turn on GPU T4 x2 in the notebook's settings and run it "
                             "again. No game was played and no salt was used.")
    t0, python = time.time(), f"{ENV}/bin/python"
    if not os.path.exists(python):
        _run(sys.executable, "-m", "pip", "install", "-q", "uv")
        _run(sys.executable, "-m", "uv", "venv", "-q", "--python", "3.12", ENV)
        _run(sys.executable, "-m", "uv", "pip", "install", "-q", "--python", python, VLLM)
    log(f"vLLM installed, {time.time() - t0:.0f}s")
    path = _run(python, "-c", "import sys; from huggingface_hub import snapshot_download as d; "
                              "print(d(sys.argv[1], revision=sys.argv[2], allow_patterns=sys.argv[3:]))",
                repo, commit, *FILES, env={**_clean_env(), "HF_HOME": f"{ENV}/hf"}).strip().splitlines()[-1]
    log(f"{repo} downloaded, {time.time() - t0:.0f}s")
    name, logfile = repo.split("/")[1], f"{ENV}/server.log"
    cmd = [python, "-m", "vllm.entrypoints.openai.api_server", "--model", path, "--served-model-name", name,
           "--host", "127.0.0.1", "--port", str(PORT), "--dtype", "half", "--load-format", "safetensors",
           "--max-model-len", str(_context(path)), "--max-num-seqs", "4", "--gpu-memory-utilization", "0.92",
           "--tensor-parallel-size", str(n)]
    with open(logfile, "w") as f:
        server = subprocess.Popen(cmd, stdout=f, stderr=subprocess.STDOUT, env={**_clean_env(), "HF_HUB_OFFLINE": "1"},
                                  start_new_session=True)
    while True:
        if server.poll() is not None or time.time() - t0 > START_MINUTES * 60:
            server.kill()
            with open(logfile) as f:
                raise KaggleRunError(f"{repo} couldn't be served:\n{f.read()[-4000:]}")
        try:
            if requests.get(f"http://127.0.0.1:{PORT}/health", timeout=5).ok:
                break
        except requests.RequestException:
            pass
        time.sleep(5)
    log(f"{repo} is up on {n} GPU(s), {time.time() - t0:.0f}s")
    return {"provider": "weights", "served_as": name, "base_url": f"http://127.0.0.1:{PORT}/v1",
            "max_tokens": 4096, "last_chance_max_tokens": 1024}


def _context(path: str) -> int:
    """The context to serve: ours, or the model's own if that is shorter."""
    import json

    with open(os.path.join(path, "config.json")) as f:
        c = json.load(f)
    own = c.get("max_position_embeddings") or (c.get("text_config") or {}).get("max_position_embeddings")
    return min(CONTEXT, int(own)) if own else CONTEXT


def _clean_env() -> dict:
    """The environment for the server: no Kaggle tokens or Model Proxy keys, and the GPU driver found."""
    env = {k: v for k, v in os.environ.items()
           if k in ("PATH", "HOME", "LANG", "LD_LIBRARY_PATH", "HTTPS_PROXY", "SSL_CERT_FILE")
           or k.startswith(("NVIDIA_", "CUDA_"))}
    for key, folder in (("PATH", DRIVER_BIN), ("LD_LIBRARY_PATH", DRIVER_LIB)):
        env[key] = os.pathsep.join(filter(None, [env.get(key), folder]))
    return env


def look_up(repo: str, get=None) -> str:
    """Check a Hugging Face repository for the site at registration, and pin it: "owner/name" (or its address, or
    with @revision) -> ``hf:owner/name@commit``. Raises ValueError with the reason if it can't be used."""
    import requests

    m = re.match(r"^(?:https://huggingface\.co/|hf:)?([A-Za-z0-9][\w.-]{0,95}/[\w.-]{1,96}?)"
                 r"(?:/tree/([\w.-]+)|@([\w.-]+))?/?$", (repo or "").strip())
    if not m:
        raise ValueError("Give your model as its Hugging Face name, like your-name/my-bowl-model.")
    name, revision = m.group(1), m.group(2) or m.group(3) or "main"
    try:
        r = (get or requests.get)(f"https://huggingface.co/api/models/{name}/revision/{revision}",
                                  params={"blobs": "true"}, timeout=20)
    except requests.RequestException:
        raise ValueError("Hugging Face can't be reached right now; please try again.")
    if r.status_code in (401, 403, 404):
        raise ValueError(f"Hugging Face has no public model {name} at {revision}.")
    if not r.ok:
        raise ValueError(f"Hugging Face answered HTTP {r.status_code}; please try again.")
    info = r.json()
    if info.get("private") or info.get("gated"):
        raise ValueError("The model must be public, without an access request, so that anyone can check the entry.")
    files = {f["rfilename"]: f.get("size") or 0 for f in info.get("siblings") or []}
    if "adapter_config.json" in files and "config.json" not in files:
        raise ValueError("That is a LoRA adapter on its own. Merge it into its base model and upload the result.")
    size = sum(s for f, s in files.items() if f.endswith(".safetensors"))
    if "config.json" not in files or not size:
        raise ValueError("The model needs a config.json and its weights as .safetensors files.")
    if size > MAX_WEIGHTS_BYTES:
        raise ValueError(f"The weights are {size / 2**30:.0f} GB. Kaggle's GPUs fit about "
                         f"{MAX_WEIGHTS_BYTES // 2**30} GB: try a smaller or quantised model.")
    pinned = f"hf:{name}@{info['sha']}"
    parse(pinned)
    return pinned


def link(weights: str) -> Optional[str]:
    try:
        repo, commit = parse(weights)
    except ValueError:
        return None
    return f"https://huggingface.co/{repo}/tree/{commit}"
