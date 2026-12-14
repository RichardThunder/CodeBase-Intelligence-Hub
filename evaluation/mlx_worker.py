"""Local-only JSON Lines worker. Run in a separate mlx-lm environment."""

import contextlib
import json
import sys
from importlib.metadata import version
from time import perf_counter


def main():
    output = sys.stdout
    with contextlib.redirect_stdout(sys.stderr):
        from mlx_lm import load, stream_generate
        from mlx_lm.sample_utils import make_sampler

        model, tokenizer = load(sys.argv[1])
        sampler = make_sampler(temp=0.0)
        for line in sys.stdin:
            try:
                request = json.loads(line)
                start = perf_counter()
                prompt = tokenizer.apply_chat_template(
                    request["messages"],
                    tokenize=False,
                    add_generation_prompt=True,
                    enable_thinking=False,
                )
                parts = []
                for token in stream_generate(
                    model,
                    tokenizer,
                    prompt=prompt,
                    max_tokens=request["max_tokens"],
                    sampler=sampler,
                ):
                    parts.append(token.text)
                result = {
                    "text": "".join(parts),
                    "prompt_tokens": token.prompt_tokens,
                    "generation_tokens": token.generation_tokens,
                    "finish_reason": token.finish_reason,
                    "model_ms": (perf_counter() - start) * 1000,
                    "mlx_lm": version("mlx-lm"),
                }
            except Exception as exc:  # noqa: BLE001 - retain every failed case
                result = {"error": f"{type(exc).__name__}: {exc}"}
            print(json.dumps(result), file=output, flush=True)


if __name__ == "__main__":
    main()
