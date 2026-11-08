# UI-TARS SFT with plain Hugging Face Transformers

Alternative to the LLaMA-Factory flow in `README.md` (which is unchanged). Same raw data, same prompt, same coordinate convention.

| File | Role |
|---|---|
| `hf_convert_data.py` | raw steps -> `data/hf_train.jsonl` + `data/hf_val.jsonl` (reuses `PROMPT`, `smart_resize`, `fmt_action` from `convert_data.py`) |
| `hf_train_sft.py` | `transformers.Trainer` + `peft` LoRA / QLoRA / full FT |
| `hf_merge_lora.py` | merge adapter into base weights |
| `requirements-hf.txt` | deps |

## Run
```bash
pip install -r requirements-hf.txt
python hf_convert_data.py --raw raw_steps.jsonl --img-root . --out data --val-ratio 0.2
python hf_train_sft.py                 # LoRA r=32, bf16
python hf_train_sft.py --qlora         # ~24GB GPU
python hf_train_sft.py --full-ft       # LLM full FT, vision frozen (multi-GPU + --deepspeed)
python hf_merge_lora.py --adapter outputs/uitars7b-hf-lora --out outputs/merged-hf
```
`--val-ratio` defaults to 0.05; with the 7-step demo data that gives 0 val rows, so eval is skipped automatically.

## Data format (`hf_*.jsonl`)
```json
{"image": "/abs/shots/1.png", "prompt": "You are a GUI agent... ## Task\nOpen settings", "response": "Thought: ...\nAction: click(start_box='(528,140)')"}
```
Each row is one step (screenshot + task -> Thought/Action). Chat template is applied at train time; loss is on `response` + `<|im_end|>` only.

## Notes
- Model is Qwen2-VL, loaded with `Qwen2VLForConditionalGeneration`.
- LoRA targets only language-model linears (`q/k/v/o/gate/up/down_proj`); vision tower is untouched. Defaults mirror `sft_lora.yaml` (r=32, alpha=64, lr 1e-4, 2 epochs, bs1 x accum16).
- `MAX_PIXELS`/`MIN_PIXELS` in `hf_train_sft.py` must equal those in `convert_data.py`, else coordinates drift.
- Samples over `--max-len` raise an error instead of truncating (truncation would cut image tokens).
- For UI-TARS-1.5 (Qwen2.5-VL) swap the model class to `Qwen2_5_VLForConditionalGeneration` and use the `<point>x y</point>` grammar (see `services/learning-factory`).
