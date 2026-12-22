"""Compare local vision models on YOUR machine: speed per step and where they click.

Usage (with LM Studio's server running and the models downloaded):
    python bench_local.py                       # every model the server lists
    python bench_local.py qwen3.5-35b-a3b offstage-macos-agent-9b --runs 3
    python bench_local.py --url http://localhost:11434/v1   # Ollama

It takes one screenshot, asks each model to point at a few things you'd typically ask for,
prints the latency, and saves bench_out/<model>.png with the points drawn so you can see
which model hits its targets.
"""
from __future__ import annotations

import argparse
import statistics
import sys
import time
from pathlib import Path

import httpx
from PIL import ImageDraw

sys.path.insert(0, str(Path(__file__).parent))
from opendive.brains.local_brain import extract_json  # noqa: E402
from opendive.screen import ScreenCapturer, to_jpeg_b64  # noqa: E402

TARGETS = {
    "darwin": ["the Apple menu", "the Wi-Fi or Control Center icon in the menu bar", "the clock"],
    "win32": ["the Start button", "the search box or search icon on the taskbar", "the clock"],
}

PROMPT = ("Find {t} in this screenshot. Reply with JSON only: "
          '{{"coordinate":[x,y]}} where x,y are {space}. If it is not visible reply {{"coordinate":null}}.')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs="*")
    ap.add_argument("--url", default="http://localhost:1234/v1")
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--coords", default="normalized_1000", choices=["normalized_1000", "pixels"])
    ap.add_argument("--edge", type=int, default=1280)
    a = ap.parse_args()

    http = httpx.Client(timeout=300)
    models = a.models or [m["id"] for m in http.get(a.url.rstrip("/") + "/models").json()["data"]]
    frame = ScreenCapturer(a.edge).capture()
    img_b64 = to_jpeg_b64(frame.image)
    targets = TARGETS.get(sys.platform, ["the clock", "a close button", "a search box"])
    space = ("normalized 0-1000 (0,0 is top-left, 1000,1000 bottom-right)" if a.coords == "normalized_1000"
             else f"pixels of this {frame.size[0]}x{frame.size[1]} image")
    out_dir = Path("bench_out")
    out_dir.mkdir(exist_ok=True)

    print(f"Screenshot {frame.size[0]}x{frame.size[1]}, {a.runs} runs per target\n")
    print(f"{'model':40s} {'median s':>9s} {'fastest s':>9s}  parsed")
    for model in models:
        times, points, ok = [], [], 0
        for t in targets:
            for r in range(a.runs):
                body = {"model": model, "temperature": 0, "max_tokens": 100,
                        "chat_template_kwargs": {"enable_thinking": False},
                        "messages": [{"role": "user", "content": [
                            {"type": "text", "text": PROMPT.format(t=t, space=space)},
                            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img_b64}"}}]}]}
                t0 = time.perf_counter()
                try:
                    resp = http.post(a.url.rstrip("/") + "/chat/completions", json=body)
                    resp.raise_for_status()
                    text = resp.json()["choices"][0]["message"].get("content") or ""
                except Exception as e:
                    print(f"{model:40s} error: {e}")
                    break
                times.append(time.perf_counter() - t0)
                if r == 0 and len(times) == 1:
                    times.pop()  # first call includes model load / warm-up
                try:
                    c = extract_json(text).get("coordinate")
                    if c:
                        x, y = float(c[0]), float(c[1])
                        if a.coords == "normalized_1000":
                            x, y = x / 1000 * frame.size[0], y / 1000 * frame.size[1]
                        points.append((t, x, y))
                    ok += 1
                except Exception:
                    pass
        if not times:
            continue
        img = frame.image.copy()
        d = ImageDraw.Draw(img)
        for t, x, y in points:
            d.ellipse([x - 8, y - 8, x + 8, y + 8], outline="red", width=3)
            d.text((x + 10, y - 6), t[:24], fill="red")
        safe = "".join(ch if ch.isalnum() or ch in "-._" else "_" for ch in model)
        img.save(out_dir / f"{safe}.png")
        print(f"{model:40s} {statistics.median(times):9.2f} {min(times):9.2f}  {ok}/{len(targets) * a.runs}")
    print(f"\nOpen {out_dir.resolve()} to see where each model pointed.")


if __name__ == "__main__":
    main()
