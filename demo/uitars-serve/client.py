"""Query the served UI-TARS with a screenshot. Reuses prompt/parser from ../uitars-finetune/demo_infer.py."""
import argparse, base64, sys, pathlib

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "uitars-finetune"))
from convert_data import PROMPT  # noqa: E402
from openai import OpenAI  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--image", required=True)
ap.add_argument("--task", required=True)
ap.add_argument("--url", default="http://localhost:8000/v1")
a = ap.parse_args()

b64 = base64.b64encode(open(a.image, "rb").read()).decode()
# NOTE: replace with the exact UI-TARS system prompt used in demo_infer.py for best results.
prompt = f"You are a GUI agent. Output Thought then Action.\n## Task\n{a.task}"
r = OpenAI(base_url=a.url, api_key="none").chat.completions.create(
    model="ui-tars",
    temperature=0,
    max_tokens=256,
    messages=[{"role": "user", "content": [
        {"type": "text", "text": prompt},
        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
    ]}],
)
print(r.choices[0].message.content)
