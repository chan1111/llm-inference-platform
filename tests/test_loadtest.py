import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "loadtest"))

from loadtest import build_body, make_prompt, parse_args, sse_line_has_content


def test_prompts_are_unique_and_sized():
    prompts = {
        make_prompt(random.Random(1000 + i), 256) for i in range(50)
    }
    assert len(prompts) == 50  # no shared prompt for prefix cache to hit
    for prompt in prompts:
        assert len(prompt.split()) == 256


def test_prompt_deterministic_per_seed():
    assert make_prompt(random.Random(7), 64) == make_prompt(random.Random(7), 64)


def test_build_body_model_and_ignore_eos():
    body = build_body("Qwen/Qwen3-8B", "hello", 256)
    assert body["model"] == "Qwen/Qwen3-8B"
    assert body["max_tokens"] == 256
    assert body["ignore_eos"] is True
    assert "ignore_eos" not in build_body("m", "hi", 8, ignore_eos=False)


def _sse(obj) -> str:
    return "data: " + json.dumps(obj)


def test_ttft_ignores_role_only_chunk():
    role_only = _sse({"choices": [{"delta": {"role": "assistant"}}]})
    empty = _sse({"choices": [{"delta": {"content": ""}}]})
    content = _sse({"choices": [{"delta": {"content": "Hello"}}]})
    assert not sse_line_has_content(role_only)
    assert not sse_line_has_content(empty)
    assert sse_line_has_content(content)
    assert not sse_line_has_content("data: [DONE]")
    assert not sse_line_has_content("")


def test_per_class_output_lengths_default_to_max_tokens():
    args = parse_args(["--max-tokens", "64"])
    assert args.interactive_max_tokens == 64
    assert args.batch_max_tokens == 64

    args = parse_args(
        ["--interactive-max-tokens", "32", "--batch-max-tokens", "256",
         "--model", "Qwen/Qwen3-8B"]
    )
    assert args.interactive_max_tokens == 32
    assert args.batch_max_tokens == 256
    assert args.model == "Qwen/Qwen3-8B"
