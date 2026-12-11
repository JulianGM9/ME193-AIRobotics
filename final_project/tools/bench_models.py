"""Stage 2/3 model benchmark. Runs ON THE BOARD (host Python, standard library only).

    python3 bench_models.py prompts.json out_dir model.gguf [model2.gguf ...] [--grammar schema.json]

For each model it starts Arduino's llama-server image (llamacpp-runner:0.12.1) with the
settings we'd deploy (3 threads, 1 slot, reasoning off), then records:
  load_s          container start -> /health ok (includes llama-server's warmup run)
  rss_mb          resident memory after load; peak_mb = VmHWM at the end
  cold            the example command with nothing cached (whole prompt processed)
  per command     wall time, llama-server timings, raw output (scored later on the laptop)
  warm            the example command again at the end (system prompt + examples cached)
  llama_bench     standard pp128 / tg32 tok/s at 3 threads (server stopped first)
"""

import json
import os
import subprocess
import sys
import time
import urllib.request

IMAGE = "ghcr.io/arduino/app-bricks/llamacpp-runner:0.12.1"
MODELS_DIR = "/home/arduino/llm/models"
NAME = "llmbench"
PORT = 9999
THREADS = 3


def sh(cmd, check=True):
    return subprocess.run(cmd, shell=True, check=check, capture_output=True, text=True).stdout.strip()


def http(path, body=None, timeout=300):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}",
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def mem(pid):
    out = {}
    for line in open(f"/proc/{pid}/status"):
        if line.startswith(("VmRSS", "VmHWM")):
            k, v = line.split(":")
            out[k] = round(int(v.split()[0]) / 1024, 1)
    return out


def ask(messages, grammar):
    body = {"messages": messages, "max_tokens": 160, "temperature": 0, "cache_prompt": True}
    if grammar is not None:
        body["response_format"] = {"type": "json_schema", "json_schema": {"name": "plan", "schema": grammar}}
    t0 = time.perf_counter()
    r = http("/v1/chat/completions", body)
    wall = time.perf_counter() - t0
    t = r.get("timings", {})
    return {"wall_s": round(wall, 2), "text": r["choices"][0]["message"].get("content") or "",
            "prompt_n": t.get("prompt_n"), "prompt_ms": round(t.get("prompt_ms", 0)),
            "pp_tok_s": round(t.get("prompt_per_second", 0), 1),
            "gen_n": t.get("predicted_n"), "gen_ms": round(t.get("predicted_ms", 0)),
            "tg_tok_s": round(t.get("predicted_per_second", 0), 1),
            "cached_n": t.get("cache_n")}


def bench_model(model, prompts, grammar):
    sh(f"docker rm -f {NAME}", check=False)
    t0 = time.perf_counter()
    sh(f"docker run -d --name {NAME} -p 127.0.0.1:{PORT}:{PORT} -v {MODELS_DIR}:/models:ro "
       f"-e LD_LIBRARY_PATH=/opt/pkg-cpu/lib --entrypoint /opt/pkg-cpu/bin/llama-server {IMAGE} "
       f"-m /models/{model} --host 0.0.0.0 --port {PORT} -t {THREADS} -c 4096 -np 1 "
       f"--reasoning off --device none")
    while True:
        try:
            if http("/health", timeout=2).get("status") == "ok":
                break
        except Exception:
            pass
        if time.perf_counter() - t0 > 300:
            raise RuntimeError("server did not start")
        time.sleep(0.2)
    load_s = time.perf_counter() - t0
    pid = sh(f"docker inspect -f '{{{{.State.Pid}}}}' {NAME}")
    res = {"model": model, "grammar": grammar is not None, "threads": THREADS,
           "load_s": round(load_s, 2), "rss_mb": mem(pid)["VmRSS"],
           "file_mb": round(os.path.getsize(f"{MODELS_DIR}/{model}") / 2**20)}
    example = prompts[0]
    res["cold"] = ask(example["messages"], grammar)
    print(f"  load {res['load_s']} s, rss {res['rss_mb']} MB, cold example {res['cold']['wall_s']} s "
          f"({res['cold']['prompt_n']} prompt tokens at {res['cold']['pp_tok_s']} tok/s)", flush=True)
    res["commands"] = []
    for p in prompts:
        r = ask(p["messages"], grammar)
        r["id"] = p["id"]
        res["commands"].append(r)
        print(f"  #{p['id']:2d} {r['wall_s']:5.1f} s  {r['text'][:90]!r}", flush=True)
    res["warm"] = ask(example["messages"], grammar)       # cache now holds #21: only the command differs
    res["peak_mb"] = mem(pid)["VmHWM"]
    sh(f"docker rm -f {NAME}")
    out = sh(f"docker run --rm -v {MODELS_DIR}:/models:ro -e LD_LIBRARY_PATH=/opt/pkg-cpu/lib "
             f"--entrypoint /opt/pkg-cpu/bin/llama-bench {IMAGE} -m /models/{model} -t {THREADS} "
             f"-p 128 -n 32 -r 2 -o json", check=False)
    try:
        lb = json.loads(out)
        res["llama_bench"] = {("pp128" if x["n_prompt"] else "tg32"): round(x["avg_ts"], 2) for x in lb}
    except ValueError:
        res["llama_bench"] = {"error": out[-300:]}
    print(f"  warm example {res['warm']['wall_s']} s, peak {res['peak_mb']} MB, llama-bench {res['llama_bench']}",
          flush=True)
    return res


def main():
    args = sys.argv[1:]
    grammar = None
    if "--grammar" in args:
        i = args.index("--grammar")
        grammar = json.load(open(args[i + 1]))
        del args[i:i + 2]
    prompts_path, out_dir, models = args[0], args[1], args[2:]
    prompts = json.load(open(prompts_path))
    os.makedirs(out_dir, exist_ok=True)
    for m in models:
        print(f"== {m}{' (grammar)' if grammar else ''}", flush=True)
        try:
            res = bench_model(m, prompts, grammar)
        except Exception as e:
            sh(f"docker rm -f {NAME}", check=False)
            res = {"model": m, "error": repr(e)}
            print("  ERROR", e, flush=True)
        tag = "grammar" if grammar else "free"
        with open(f"{out_dir}/{m.rsplit('.', 1)[0]}.{tag}.json", "w") as f:
            json.dump(res, f, indent=1)
    print("BENCH DONE", flush=True)


if __name__ == "__main__":
    main()
