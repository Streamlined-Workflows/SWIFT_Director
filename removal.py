"""Asset Removal: split a picture into its subject and the background behind it.

Two things it can make from one picture. The picture it starts from is never changed; each result is a new picture.
  Subject             - the subject on its own, on a transparent background (a PNG with an alpha channel)
  Repaired Background - the background with the subject taken out and the hole painted in by an image model

Both start from the same mask. BiRefNet looks at the picture and marks what the subject is; that mask is either used as
the subject's transparency, or, for the background, hardened and grown a little past the subject's edge. The repair model
is an editing model: it is given the whole picture and told to remove the subject, and redraws the frame. Only the masked
area of its result is pasted back, through a softened copy of the mask, so every pixel away from the subject is exactly
what it was.

First tried on the render server on 2026-12-03 with the subject painted out in grey and the model told to fill the grey:
the model, faithful to its reference, kept a grey silhouette. Removal by instruction is how these models are meant to do it.

BiRefNet runs in ComfyUI's own nodes (LoadBackgroundRemovalModel, RemoveBackground; ComfyUI v0.21.0 and later). Its
weights are MIT licensed. FLUX 3 Image Klein needs ComfyUI v0.41.0 or later; its weights are under the FLUX Kommunity
License. FLUX.2 [dev], the image model the rest of SWIFT Director uses, is offered too; it is non-commercial.

Graphs built on 2026-12-03 from the node definitions in ComfyUI's source and the official templates
(utility_birefnet_remove_background, image_flux3_klein_distilled_image_edit). Not yet run on the render server.
"""
import math
import re

import workflows

BIREFNET = "birefnet.safetensors"
BIREFNET_SIZE = 1024             # the square size BiRefNet was trained at; RemoveBackground resizes to it and back
OUTPUTS = [
    {"id": "subject", "name": "Subject",
     "about": "Keeps the subject and makes everything around it transparent. The result is a PNG you can lay over any background."},
    {"id": "background", "name": "Repaired Background",
     "about": "Has an image model take the subject out and paint in what was behind it. Only the area the subject covered "
              "(plus the edge you set) is replaced; the rest of the picture is kept exactly."},
]
REPAIR_MODELS = [
    {"id": "flux3_klein", "name": "FLUX 3 Image Klein", "steps": 16,
     "files": {"diffusion_models": "flux3-image-klein-int8-convrot.safetensors", "text_encoders": "qwen3vl_4b_int8_convrot.safetensors",
               "vae": "flux2-vae.safetensors"},
     "licence": "FLUX Kommunity License: free commercial use while yearly revenue is under $5 million.",
     "needs_type": "flux3"},
    {"id": "flux2_dev", "name": "FLUX.2 [dev]", "steps": workflows.IMAGE_STEPS,
     "files": {"diffusion_models": workflows.MODELS["flux2"], "loras": workflows.MODELS["flux2_turbo"],
               "text_encoders": workflows.MODELS["flux2_text"], "vae": workflows.MODELS["flux2_vae"]},
     "licence": "FLUX Non-Commercial License: internal use only. Nothing it repairs can ship in a product.",
     "needs_type": "flux2"},
]
BY_MODEL = {m["id"]: m for m in REPAIR_MODELS}
DEFAULT_MODEL = "flux3_klein"
GROW = (0, 64, 16)               # how far past the subject's edge the repair reaches, in pixels: least, most, default
MAX_AREA = 4 * 1024 * 1024       # the repair works at the picture's own size up to about 4 megapixels, and scales larger ones down
EDGE = 0.3                       # where BiRefNet's soft edge counts as subject when the hole is cut: low, so hair and soft edges go too
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._()\-]{0,199}\.(png|jpe?g|webp)$", re.IGNORECASE)


def known_output(output):
    return any(o["id"] == output for o in OUTPUTS)


def final_size(width, height):
    """The size a repaired background comes back at: the picture's own size, or scaled down to MAX_AREA when it is larger."""
    width, height = int(width), int(height)
    if width <= 0 or height <= 0:
        raise ValueError("The picture's size is not known yet. Let it load first.")
    scale = min(1.0, math.sqrt(MAX_AREA / (width * height)))
    return max(64, round(width * scale)), max(64, round(height * scale))


def work_size(width, height):
    """The size the repair model paints at: the final size rounded to multiples of 16, which these models need."""
    return max(256, round(width / 16) * 16), max(256, round(height / 16) * 16)


def clean(payload, ready_models):
    """Check what the page asked for. `ready_models` is the ids of the repair models that can run now.
    -> {image, output, model, grow, text, width, height}"""
    image = str(payload.get("image") or "")
    if not NAME.match(image) or ".." in image:
        raise ValueError("Choose a picture first: upload one, or apply one from the library.")
    output = payload.get("output")
    if not known_output(output):
        raise ValueError("Choose what to produce: Subject or Repaired Background.")
    out = {"image": image, "output": output, "model": "", "grow": 0, "text": "", "width": 0, "height": 0}
    if output == "subject":
        return out
    model = str(payload.get("model") or "")
    if model not in BY_MODEL:
        raise ValueError("Choose which model repairs the background.")
    if model not in ready_models:
        raise ValueError(f"{BY_MODEL[model]['name']} is not ready on the server. System status lists what it still needs.")
    try:
        grow = int(payload.get("grow", GROW[2]))
        given = (int(payload.get("width")), int(payload.get("height")))
        width, height = final_size(*given)
    except (TypeError, ValueError) as e:
        raise ValueError(str(e) if "size" in str(e) else "The mask edge and the picture's size must be whole numbers.")
    if not GROW[0] <= grow <= GROW[1]:
        raise ValueError(f"The mask edge must be between {GROW[0]} and {GROW[1]} pixels.")
    out.update(model=model, grow=grow, text=str(payload.get("text") or "").strip()[:600], width=width, height=height,
               scaled=(width, height) != given)
    return out


def repair_prompt(model, text):
    """What the repair model is asked for: the finished picture, described (as these editing models are prompted), not the
    change. FLUX 3 Image Klein names its reference <ref_image_0>; FLUX.2 says image 1."""
    ref = "<ref_image_0>" if model == "flux3_klein" else "image 1"
    said = f" Where the subject stood: {text.rstrip('.')}." if text else ""
    return (f"The same scene as {ref}, with its main subject removed completely. Where the subject stood, the background that was "
            f"behind it continues: the same surfaces, lighting, perspective, texture and art style as the rest of {ref}.{said} "
            "Nothing of the subject is left: no outline, no silhouette, no shadow, no reflection. Everything else in the picture "
            "is exactly as it was, in the same place.")


def label(settings, source_label):
    what = "Subject" if settings["output"] == "subject" else "Repaired background"
    return f"{what} · {str(source_label or 'Picture')[:60]}"


def _graph():
    nodes = {}

    def add(kind, **inputs):
        nodes[str(len(nodes) + 1)] = {"class_type": kind, "inputs": inputs}
        return [str(len(nodes)), 0]
    return nodes, add


def build_subject(image, prefix="storyboard/removal"):
    """The subject on a transparent background, at the picture's own size."""
    nodes, add = _graph()
    picture = add("LoadImage", image=image)
    bg = add("LoadBackgroundRemovalModel", bg_removal_name=BIREFNET)
    mask = add("RemoveBackground", bg_removal_model=bg, image=picture, resolution=BIREFNET_SIZE)
    # JoinImageWithAlpha treats its mask as "what to cut away", as LoadImage's mask is, so the subject mask is inverted first
    cut = add("JoinImageWithAlpha", image=picture, alpha=add("InvertMask", mask=mask))
    add("SaveImage", images=cut, filename_prefix=prefix)
    return nodes


def build_background(settings, seed=1, prefix="storyboard/removal"):
    """The background with the subject taken out by the chosen editing model, pasted back only where the subject was.

    The mask is made and used at the final size, so every pixel away from the subject comes back untouched. Only the copy the
    model works on is resized, to multiples of 16, and its result is sized back before it is pasted in."""
    model, W, H = BY_MODEL[settings["model"]], settings["width"], settings["height"]
    w, h = work_size(W, H)
    nodes, add = _graph()
    picture = add("LoadImage", image=settings["image"])
    if settings.get("scaled"):
        picture = add("ImageScale", image=picture, upscale_method="lanczos", width=W, height=H, crop="disabled")
    bg = add("LoadBackgroundRemovalModel", bg_removal_name=BIREFNET)
    soft = add("RemoveBackground", bg_removal_model=bg, image=picture, resolution=BIREFNET_SIZE)
    area = add("GrowMask", mask=add("ThresholdMask", mask=soft, value=EDGE), expand=settings["grow"], tapered_corners=True)
    # The paste-back mask is softened so the repaired area fades into the original instead of meeting it at a hard line.
    radius = max(2, min(31, settings["grow"] // 2 or 4))
    seam = add("ImageToMask", image=add("ImageBlur", image=add("MaskToImage", mask=area), blur_radius=radius, sigma=min(10.0, radius / 2)),
               channel="red")
    vae = add("VAELoader", vae_name=model["files"]["vae"])
    encoded = add("VAEEncode", pixels=add("ImageScale", image=picture, upscale_method="lanczos", width=w, height=h, crop="disabled"), vae=vae)
    latent = add("EmptyFlux2LatentImage", width=w, height=h, batch_size=1)
    made = sample(add, settings["model"], repair_prompt(settings["model"], settings.get("text")), encoded, latent, vae, seed, w, h)
    made = add("ImageScale", image=made, upscale_method="lanczos", width=W, height=H, crop="disabled")
    add("SaveImage", images=add("ImageCompositeMasked", destination=picture, source=made, x=0, y=0, resize_source=False, mask=seam),
        filename_prefix=prefix)
    return nodes


def sample(add, mid, prompt, encoded, latent, vae, seed, w, h):
    """The repair model's part of a graph: the picture as its reference, the prompt, and a fresh frame of w x h.
    -> the decoded picture. Shared by Asset Removal and Remaster."""
    model = BY_MODEL[mid]
    unet = add("UNETLoader", unet_name=model["files"]["diffusion_models"], weight_dtype="default")
    if mid == "flux3_klein":
        # As Comfy's FLUX 3 Image Klein (distilled) editing template: 16 steps, cfg 1, euler / simple.
        clip = add("CLIPLoader", clip_name=model["files"]["text_encoders"], type="flux3", device="default")
        text = add("CLIPTextEncode", clip=clip, text=prompt)
        sampled = add("KSampler", model=unet, seed=seed, steps=model["steps"], cfg=1.0, sampler_name="euler", scheduler="simple",
                      positive=add("ReferenceLatent", conditioning=text, latent=encoded), negative=add("ConditioningZeroOut", conditioning=text),
                      latent_image=latent, denoise=1.0)
    else:
        # As workflows.build_fix, the FLUX.2 [dev] edit the rest of SWIFT Director uses.
        lora = add("LoraLoaderModelOnly", lora_name=model["files"]["loras"], strength_model=1.0, model=unet)
        clip = add("CLIPLoader", clip_name=model["files"]["text_encoders"], type="flux2", device="default")
        cond = add("ReferenceLatent", conditioning=add("FluxGuidance", conditioning=add("CLIPTextEncode", clip=clip, text=prompt), guidance=4.0),
                   latent=encoded)
        sampled = add("SamplerCustomAdvanced", noise=add("RandomNoise", noise_seed=seed), guider=add("BasicGuider", model=lora, conditioning=cond),
                      sampler=add("KSamplerSelect", sampler_name="euler"), sigmas=add("Flux2Scheduler", steps=model["steps"], width=w, height=h),
                      latent_image=latent)
    return add("VAEDecode", samples=sampled, vae=vae)


def readiness(files, clip_types, has_nodes):
    """What can run now. `files` is {folder: [file names]} from ComfyUI, `clip_types` the text encoder types this ComfyUI
    knows, `has_nodes` whether it has the background removal nodes. -> {birefnet: {ready, why}, models: [...]}"""
    def missing(folder, name):
        return name not in files.get(folder, [])
    if not has_nodes:
        bi = {"ready": False, "why": "This ComfyUI is too old for BiRefNet (it needs v0.21.0 or later). Update ComfyUI with ./comfy-update.sh."}
    elif missing("background_removal", BIREFNET):
        bi = {"ready": False, "why": "BiRefNet is not downloaded yet. Download it in System status, under AI models, Asset Removal."}
    else:
        bi = {"ready": True, "why": ""}
    out = []
    for m in REPAIR_MODELS:
        gone = [f for folder, f in m["files"].items() if missing(folder, f)]
        if m["needs_type"] not in clip_types:
            why = f"This ComfyUI cannot run {m['name']} yet (it needs v0.41.0 or later). Update ComfyUI with ./comfy-update.sh."
        elif gone:
            why = "Not downloaded yet: " + ", ".join(gone) + ". Download it in System status, under AI models."
        else:
            why = ""
        out.append({"id": m["id"], "name": m["name"], "licence": m["licence"], "steps": m["steps"], "ready": not why and bi["ready"],
                    "why": why or ("" if bi["ready"] else "BiRefNet has to be ready first.")})
    return {"birefnet": bi, "models": out}
