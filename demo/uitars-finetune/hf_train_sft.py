"""UI-TARS-7B-SFT (Qwen2-VL) LoRA / full SFT with plain Hugging Face Transformers.

Alternative to the LLaMA-Factory path (sft_lora.yaml). Uses ``transformers.Trainer``
+ ``peft``; no TRL, no LLaMA-Factory.

    python hf_train_sft.py                                   # LoRA, defaults
    python hf_train_sft.py --qlora                           # 4-bit, ~24GB GPU
    python hf_train_sft.py --full-ft                         # full FT (LLM only)
    torchrun --nproc_per_node=4 hf_train_sft.py --full-ft --deepspeed ds_zero3.json

Loss is computed on the assistant response only (prompt + screenshot masked).
"""
import argparse
import json
from dataclasses import dataclass
from pathlib import Path

import torch
from PIL import Image
from torch.utils.data import Dataset
from transformers import (
    AutoProcessor,
    Qwen2VLForConditionalGeneration,
    Trainer,
    TrainingArguments,
    set_seed,
)

# Keep equal to MAX_PIXELS / MIN_PIXELS in convert_data.py.
MAX_PIXELS = 28 * 28 * 1280
MIN_PIXELS = 56 * 56
LORA_TARGETS = ["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"]
# These names exist only in the language model; the vision tower uses qkv/proj/fc1/fc2,
# so LoRA below never touches it.


def load_jsonl(path):
    return [json.loads(l) for l in Path(path).read_text(encoding="utf-8").splitlines() if l.strip()]


class SFTDataset(Dataset):
    def __init__(self, path, processor, max_len):
        self.rows = load_jsonl(path)
        self.processor = processor
        self.max_len = max_len
        if not self.rows:
            raise ValueError(f"no rows in {path}")

    def __len__(self):
        return len(self.rows)

    def __getitem__(self, i):
        r = self.rows[i]
        image = Image.open(r["image"]).convert("RGB")
        user = [{"role": "user", "content": [
            {"type": "image"},
            {"type": "text", "text": r["prompt"]},
        ]}]
        tok = self.processor.tokenizer
        # Prompt part (ends with the assistant generation header) -> masked.
        prompt_text = self.processor.apply_chat_template(user, tokenize=False, add_generation_prompt=True)
        # Full conversation = prompt + response + <|im_end|>\n
        full_text = prompt_text + r["response"] + "<|im_end|>\n"

        # The processor expands <|image_pad|> to the real token count for this image.
        enc = self.processor(text=[full_text], images=[image], return_tensors="pt")
        prompt_len = self.processor(text=[prompt_text], images=[image], return_tensors="pt")["input_ids"].shape[1]

        input_ids = enc["input_ids"][0]
        if input_ids.numel() > self.max_len:
            raise ValueError(
                f"sample {i} is {input_ids.numel()} tokens > max_len {self.max_len}; "
                "lower MAX_PIXELS or raise --max-len (never truncate: it would cut image tokens)"
            )
        labels = input_ids.clone()
        labels[:prompt_len] = -100
        labels[input_ids == tok.pad_token_id] = -100
        return {
            "input_ids": input_ids,
            "labels": labels,
            "pixel_values": enc["pixel_values"],
            "image_grid_thw": enc["image_grid_thw"],
        }


@dataclass
class Collator:
    pad_id: int

    def __call__(self, feats):
        n = max(f["input_ids"].numel() for f in feats)
        ids, lab, att = [], [], []
        for f in feats:
            pad = n - f["input_ids"].numel()
            ids.append(torch.cat([f["input_ids"], f["input_ids"].new_full((pad,), self.pad_id)]))
            lab.append(torch.cat([f["labels"], f["labels"].new_full((pad,), -100)]))
            att.append(torch.cat([torch.ones(n - pad, dtype=torch.long), torch.zeros(pad, dtype=torch.long)]))
        return {
            "input_ids": torch.stack(ids),
            "labels": torch.stack(lab),
            "attention_mask": torch.stack(att),
            "pixel_values": torch.cat([f["pixel_values"] for f in feats]),
            "image_grid_thw": torch.cat([f["image_grid_thw"] for f in feats]),
        }


def build_model(args):
    kwargs = {"torch_dtype": torch.bfloat16}
    if args.attn:
        kwargs["attn_implementation"] = args.attn
    if args.qlora:
        from transformers import BitsAndBytesConfig
        kwargs["quantization_config"] = BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_quant_type="nf4",
            bnb_4bit_compute_dtype=torch.bfloat16,
            bnb_4bit_use_double_quant=True,
        )
    model = Qwen2VLForConditionalGeneration.from_pretrained(args.model, **kwargs)
    model.config.use_cache = False

    if args.full_ft:
        # Freeze vision tower (+ merger); train the language model only.
        for n, p in model.named_parameters():
            if "visual" in n:
                p.requires_grad = False
        if args.grad_ckpt:
            model.gradient_checkpointing_enable()
            model.enable_input_require_grads()
        return model

    from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training

    if args.qlora:
        model = prepare_model_for_kbit_training(model, use_gradient_checkpointing=args.grad_ckpt)
    elif args.grad_ckpt:
        model.gradient_checkpointing_enable()
        model.enable_input_require_grads()  # needed so checkpointed LoRA gets grads
    model = get_peft_model(model, LoraConfig(
        r=args.lora_r,
        lora_alpha=args.lora_alpha,
        lora_dropout=0.05,
        target_modules=LORA_TARGETS,
        bias="none",
        task_type="CAUSAL_LM",
    ))
    model.print_trainable_parameters()
    return model


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="bytedance-research/UI-TARS-7B-SFT")
    ap.add_argument("--train", default="data/hf_train.jsonl")
    ap.add_argument("--val", default="data/hf_val.jsonl")
    ap.add_argument("--out", default="outputs/uitars7b-hf-lora")
    ap.add_argument("--max-len", type=int, default=4096)
    ap.add_argument("--epochs", type=float, default=2.0)
    ap.add_argument("--lr", type=float, default=None, help="default 1e-4 LoRA / 1e-5 full FT")
    ap.add_argument("--bs", type=int, default=1)
    ap.add_argument("--grad-accum", type=int, default=16)
    ap.add_argument("--lora-r", type=int, default=32)
    ap.add_argument("--lora-alpha", type=int, default=64)
    ap.add_argument("--qlora", action="store_true", help="4-bit base + LoRA (~24GB)")
    ap.add_argument("--full-ft", action="store_true", help="full fine-tune LLM, vision frozen")
    ap.add_argument("--no-grad-ckpt", dest="grad_ckpt", action="store_false")
    ap.add_argument("--attn", default=None, help='e.g. "flash_attention_2"')
    ap.add_argument("--deepspeed", default=None)
    ap.add_argument("--eval-steps", type=int, default=200)
    ap.add_argument("--save-steps", type=int, default=200)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()
    if args.qlora and args.full_ft:
        ap.error("--qlora and --full-ft are mutually exclusive")
    lr = args.lr if args.lr is not None else (1e-5 if args.full_ft else 1e-4)

    set_seed(args.seed)
    processor = AutoProcessor.from_pretrained(args.model, min_pixels=MIN_PIXELS, max_pixels=MAX_PIXELS)
    model = build_model(args)

    train_ds = SFTDataset(args.train, processor, args.max_len)
    has_val = Path(args.val).exists() and bool(load_jsonl(args.val))
    val_ds = SFTDataset(args.val, processor, args.max_len) if has_val else None

    targs = TrainingArguments(
        output_dir=args.out,
        num_train_epochs=args.epochs,
        per_device_train_batch_size=args.bs,
        per_device_eval_batch_size=args.bs,
        gradient_accumulation_steps=args.grad_accum,
        learning_rate=lr,
        lr_scheduler_type="cosine",
        warmup_ratio=0.05,
        weight_decay=0.01,
        bf16=True,
        logging_steps=10,
        eval_strategy="steps" if has_val else "no",
        eval_steps=args.eval_steps,
        save_strategy="steps",
        save_steps=args.save_steps,
        save_total_limit=2,
        load_best_model_at_end=has_val,
        metric_for_best_model="eval_loss" if has_val else None,
        greater_is_better=False if has_val else None,
        remove_unused_columns=False,  # collator needs pixel_values / image_grid_thw
        gradient_checkpointing=False,  # enabled on the model in build_model()
        dataloader_num_workers=2,
        deepspeed=args.deepspeed,
        report_to="none",
        seed=args.seed,
        ddp_find_unused_parameters=False,
    )
    trainer = Trainer(
        model=model,
        args=targs,
        train_dataset=train_ds,
        eval_dataset=val_ds,
        data_collator=Collator(pad_id=processor.tokenizer.pad_token_id),
    )
    trainer.train()
    trainer.save_state()
    trainer.save_model(args.out)          # LoRA: adapter only; full FT: whole model
    processor.save_pretrained(args.out)
    print(f"saved -> {args.out}")


if __name__ == "__main__":
    main()
