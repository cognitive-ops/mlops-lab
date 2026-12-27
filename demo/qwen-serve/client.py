"""Query the Qwen OpenAI-compatible endpoint served by serve_qwen.py.

python client.py "Explain KV cache in 3 sentences"
python client.py "Write a haiku" --stream
python client.py --tools          # tool-calling demo
"""
import argparse
import json

from openai import OpenAI

ap = argparse.ArgumentParser()
ap.add_argument("prompt", nargs="?", default="Give me one fun fact about Ray Serve.")
ap.add_argument("--url", default="http://localhost:8000/v1")
ap.add_argument("--stream", action="store_true")
ap.add_argument("--tools", action="store_true")
a = ap.parse_args()

client = OpenAI(base_url=a.url, api_key="none")

if a.tools:
    tools = [{
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Get current weather for a city",
            "parameters": {"type": "object", "properties": {"city": {"type": "string"}},
                           "required": ["city"]},
        },
    }]
    r = client.chat.completions.create(
        model="qwen", tools=tools, tool_choice="auto",
        messages=[{"role": "user", "content": "What's the weather in Hanoi?"}],
    )
    msg = r.choices[0].message
    for tc in msg.tool_calls or []:
        print("tool call:", tc.function.name, json.loads(tc.function.arguments))
    if not msg.tool_calls:
        print(msg.content)
    raise SystemExit

messages = [
    {"role": "system", "content": "You are a helpful assistant."},
    {"role": "user", "content": a.prompt},
]

if a.stream:
    for chunk in client.chat.completions.create(model="qwen", messages=messages,
                                                temperature=0.7, max_tokens=512, stream=True):
        if chunk.choices and chunk.choices[0].delta.content:
            print(chunk.choices[0].delta.content, end="", flush=True)
    print()
else:
    r = client.chat.completions.create(model="qwen", messages=messages, temperature=0.7, max_tokens=512)
    print(r.choices[0].message.content)
    print(f"\n[usage] {r.usage}")
