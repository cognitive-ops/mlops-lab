"""Convert raw GUI trajectories to plain JSONL for the HF Transformers SFT trainer.

Same input and same prompt / action grammar / smart_resize coordinate space as
``convert_data.py`` (LLaMA-Factory path, untouched) -- only the output differs.

Input  (jsonl, one step per line): see README.md "Raw step format".

Output: <out>/hf_train.jsonl and <out>/hf_val.jsonl, one sample per line:
  {"image": "/abs/path.png", "prompt": "...", "response": "Thought: ...\\nAction: ..."}
The trainer applies the chat template and masks loss to ``response`` only.
"""
import argparse
import json
import random
from pathlib import Path

from PIL import Image

from convert_data import PROMPT, fmt_action, smart_resize


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", required=True)
    ap.add_argument("--img-root", default=".")
    ap.add_argument("--out", default="data")
    ap.add_argument("--val-ratio", type=float, default=0.05)
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args()

    rows = []
    for line in Path(a.raw).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        s = json.loads(line)
        img = Path(a.img_root) / s["image"]
        w, h = Image.open(img).size
        rh, rw = smart_resize(h, w)
        rows.append({
            "image": str(img.resolve()),
            "prompt": PROMPT.format(task=s["task"]),
            "response": f"Thought: {s.get('thought', '')}\nAction: {fmt_action(s, rh, rw)}",
        })

    random.Random(a.seed).shuffle(rows)
    n_val = int(len(rows) * a.val_ratio)
    val, train = rows[:n_val], rows[n_val:]

    out = Path(a.out)
    out.mkdir(exist_ok=True)
    for name, part in (("hf_train.jsonl", train), ("hf_val.jsonl", val)):
        with open(out / name, "w", encoding="utf-8") as f:
            for r in part:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"wrote {len(train)} train / {len(val)} val samples -> {out}")


if __name__ == "__main__":
    main()
