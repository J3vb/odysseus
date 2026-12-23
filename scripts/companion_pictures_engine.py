"""Odysseus Companion: make pictures with FLUX.2 klein 4B on the graphics card.

companion_pictures.py starts this for one request and it ends after that, so all memory is
free again. The big parts of the model are loaded one after the other and straight into the
memory of the graphics card, because Windows cannot give enough memory for all at once.
"""

import argparse
import gc
import json
import secrets
from pathlib import Path

STEPS = 4


def tensors(folder, torch):
    """Read the weights one by one. The normal way needs the memory twice."""
    kinds = {"BF16": torch.bfloat16, "F16": torch.float16, "F32": torch.float32}
    for path in sorted(folder.glob("*.safetensors")):
        with path.open("rb") as file:
            size = int.from_bytes(file.read(8), "little")
            head = json.loads(file.read(size))
            head.pop("__metadata__", None)
            for name, about in sorted(head.items(), key=lambda item: item[1]["data_offsets"][0]):
                start, end = about["data_offsets"]
                content = bytearray(end - start)
                file.seek(8 + size + start)
                if file.readinto(content) != end - start:
                    raise ValueError(f"{path.name} is not complete")
                yield name, torch.frombuffer(content, dtype=kinds[about["dtype"]]).reshape(about["shape"])


def fill(model, folder, torch, prefix=""):
    from accelerate.utils import set_module_tensor_to_device

    wanted = {name for name, _ in model.named_parameters()}
    for name, tensor in tensors(folder, torch):
        name = name.removeprefix(prefix)
        if name in wanted:
            set_module_tensor_to_device(model, name, "cuda", value=tensor, dtype=torch.bfloat16)
            wanted.remove(name)
    if wanted:
        raise ValueError(f"The model misses {len(wanted)} parts, such as {min(wanted)}")
    return model.to("cuda").eval()


def make(model, job, work):
    import torch
    from accelerate import init_empty_weights
    from diffusers import (
        AutoencoderKLFlux2,
        FlowMatchEulerDiscreteScheduler,
        Flux2KleinPipeline,
        Flux2Transformer2DModel,
    )
    from transformers import AutoConfig, AutoTokenizer, Qwen3Model

    def clear():
        gc.collect()
        torch.cuda.empty_cache()

    with torch.inference_mode():
        with init_empty_weights(include_buffers=False):
            config = AutoConfig.from_pretrained(model / "text_encoder", local_files_only=True)
            reader = Qwen3Model._from_config(config, dtype=torch.bfloat16)
        reader = fill(reader, model / "text_encoder", torch, "model.")
        tokenizer = AutoTokenizer.from_pretrained(model / "tokenizer", local_files_only=True)
        meaning = Flux2KleinPipeline._get_qwen3_prompt_embeds(reader, tokenizer, job["prompt"], device="cuda")
        del reader
        clear()

        with init_empty_weights(include_buffers=False):
            painter = Flux2Transformer2DModel.from_config(
                Flux2Transformer2DModel.load_config(model / "transformer", local_files_only=True)
            )
        painter = fill(painter, model / "transformer", torch)
        decoder = AutoencoderKLFlux2.from_pretrained(
            model / "vae", torch_dtype=torch.bfloat16, local_files_only=True
        ).to("cuda")
        scheduler = FlowMatchEulerDiscreteScheduler.from_pretrained(model / "scheduler", local_files_only=True)
        pipe = Flux2KleinPipeline(
            scheduler=scheduler,
            vae=decoder,
            text_encoder=None,
            tokenizer=None,
            transformer=painter,
            is_distilled=True,
        )
        pipe.set_progress_bar_config(disable=True)
        rough = [
            pipe(
                prompt_embeds=meaning,
                height=job["height"],
                width=job["width"],
                num_inference_steps=STEPS,
                guidance_scale=1.0,
                generator=torch.Generator("cpu").manual_seed(secrets.randbelow(2**32)),
                output_type="latent",
            ).images
            for _ in range(job["count"])
        ]
        pipe.transformer = None
        del painter
        clear()
        for number, latent in enumerate(rough, 1):
            decoded = decoder.decode(latent.to(torch.bfloat16), return_dict=False)[0]
            pipe.image_processor.postprocess(decoded, output_type="pil")[0].save(work / f"{number}.png")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    args = parser.parse_args()
    make(args.model, json.loads((args.work / "job.json").read_text(encoding="utf-8")), args.work)


if __name__ == "__main__":
    main()
