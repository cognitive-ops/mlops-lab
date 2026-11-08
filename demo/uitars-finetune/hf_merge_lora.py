"""Merge a LoRA adapter from hf_train_sft.py into the base model (HF equivalent of
`llamafactory-cli export`).

    python hf_merge_lora.py --adapter outputs/uitars7b-hf-lora --out outputs/merged-hf
"""
import argparse

import torch
from peft import PeftModel
from transformers import AutoProcessor, Qwen2VLForConditionalGeneration


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="bytedance-research/UI-TARS-7B-SFT")
    ap.add_argument("--adapter", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    # Load in bf16 (not 4-bit) so merging is exact even if training used QLoRA.
    base = Qwen2VLForConditionalGeneration.from_pretrained(a.model, torch_dtype=torch.bfloat16)
    merged = PeftModel.from_pretrained(base, a.adapter).merge_and_unload()
    merged.save_pretrained(a.out, safe_serialization=True)
    AutoProcessor.from_pretrained(a.adapter).save_pretrained(a.out)
    print(f"merged model -> {a.out}")


if __name__ == "__main__":
    main()
