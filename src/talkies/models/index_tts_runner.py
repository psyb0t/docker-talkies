from __future__ import annotations

import json
import sys
from pathlib import Path

_INDEX_CONFIG = "config.yaml"


def main() -> None:
    from indextts.infer_v2_5 import IndexTTS2

    model_path, output, device = sys.argv[1:]
    request = json.load(sys.stdin)
    instructions = request["instructions"]
    model = IndexTTS2(
        cfg_path=str(Path(model_path) / _INDEX_CONFIG),
        model_dir=model_path,
        device=device,
        use_bf16=True,
        use_cuda_kernel=False,
        use_qwen_emo=bool(instructions),
    )
    settings = dict(request["sampling"])
    if request["emotion_strength"] is not None:
        settings["emo_alpha"] = request["emotion_strength"]
    if request["max_text_tokens_per_segment"] is not None:
        settings["max_text_tokens_per_segment"] = request["max_text_tokens_per_segment"]
    model.infer(
        spk_audio_prompt=request["reference"],
        text=request["text"],
        output_path=output,
        lang=request["language"],
        emo_audio_prompt=request["emotion"],
        emo_text=instructions,
        use_emo_text=bool(instructions),
        duration_factor=1.0 / request["speed"],
        **settings,
    )


if __name__ == "__main__":
    main()
