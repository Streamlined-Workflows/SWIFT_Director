"""Stage Lab (prototype): build a place once, as a 360° panorama, and cut every shot in it from that one room.

The test it exists for (2026-12-03): key frames made from text re-imagine the room every time, so a music video set in one
ship cockpit shows a slightly different cockpit in every shot. The idea under test:
  1. Hero frame  - one picture of the place, empty, from FLUX 3 Image Klein (or a picture you already have).
  2. Panorama    - the hero frame placed on a 2:1 equirectangular canvas (the page does the projection) with the rest painted
                   green, and FLUX.2 Klein base 9B with nomadoor's 360° outpainting LoRA filling the green into a full 360° room.
  3. Views       - the page cuts flat camera views out of the panorama (which way the camera faces, how far it tilts, how
                   wide the lens is). Two views facing different ways are the begin and end of a pan.
  4. Shots       - FLUX 3 Image Klein redraws a whole view with the cast in it. The view and the actor's pictures are its
                   references; nothing is pasted, so the character sits in the seat and is lit by the room's own lights.

The panorama graph follows the LoRA author's ComfyUI workflow (workflow/flux-2-klein-9B-360-erp-outpaint.json on Hugging Face,
read 2026-12-03): base 9B, LoRA at 0.9, Qwen3 8B text encoder (type flux2), the control picture as a reference latent on both
the positive and negative prompts and as the starting latent, 20 steps, cfg 5, euler / simple, denoise 1, 2048 x 1024. The
author's own sticker node is not used: the page projects the hero frame itself.

FLUX 3 Image Klein numbers its references <ref_image_0>, <ref_image_1>, ... in the order the ReferenceLatent nodes add them.
Only <ref_image_0> has been seen working here so far (Remaster); the shot prompt also names each reference in words.
"""
import re

import removal

HERO_SIZE = (1344, 768)               # 16:9-ish, multiples of 16
PANO_SIZE = (2048, 1024)              # the LoRA's recommended 2K equirectangular size
FOV = (40, 110, 80)                   # how wide the hero frame's lens is, across, in degrees: least, most, default
MAX_CAST = 3                          # actor pictures a shot can copy from (the room's view is the first reference)
NAME = removal.NAME
KLEIN3 = removal.BY_MODEL["flux3_klein"]["files"]
KLEIN3_STEPS = removal.BY_MODEL["flux3_klein"]["steps"]
KLEIN9 = {"diffusion_models": "flux-2-klein-base-9b-fp8.safetensors", "text_encoders": "qwen_3_8b_fp8mixed.safetensors",
          "vae": "flux2-vae.safetensors", "loras": "flux-2-klein-9B-360-erp-outpaint-lora_V1.safetensors"}
PANO = {"steps": 20, "cfg": 5.0, "lora": 0.9}
PANO_TRIGGER = ("Fill the green spaces according to the image. Outpaint as a seamless 360 equirectangular panorama (2:1). "
                "Keep the horizon level. Match left and right edges.")
PANO_NEGATIVE = "text, worst quality, blurry, ugly"
DEFAULT_PLACE = ("The cockpit of a damaged starship, seen from the doorway at the back: two pilot seats facing a wide front window "
                 "with cracks across the glass, space and drifting rocks outside, control consoles with glowing screens and rows "
                 "of switches, red emergency lights, loose cables hanging from an opened ceiling panel, scorch marks and small "
                 "pieces of debris floating in the air")
DEFAULT_STYLE = "Stylised 3D animated film look, soft cinematic lighting, rich saturated colour."


def _text(value, limit, what=None):
    text = re.sub(r"\s+", " ", str(value or "")).strip()[:limit]
    if what and not text:
        raise ValueError(what)
    return text


def _picture(value, what):
    name = str(value or "")
    if not NAME.match(name) or ".." in name:
        raise ValueError(what)
    return name


# ---------- 1. hero frame ----------

def clean_hero(payload):
    return {"place": _text(payload.get("place"), 900, "Describe the place first."), "style": _text(payload.get("style"), 300)}


def hero_prompt(place, style):
    return (f"{place.rstrip('.')}. {style} A wide establishing shot with a level horizon and the camera at standing height. "
            "Nobody is in the picture: no people, no characters, no text.").replace("  ", " ")


def build_hero(settings, seed=1, prefix="storyboard/stage"):
    """FLUX 3 Image Klein from text alone, as Comfy's distilled text-to-image template: 16 steps, cfg 1, euler / simple."""
    nodes, add = removal._graph()
    w, h = HERO_SIZE
    unet = add("UNETLoader", unet_name=KLEIN3["diffusion_models"], weight_dtype="default")
    clip = add("CLIPLoader", clip_name=KLEIN3["text_encoders"], type="flux3", device="default")
    text = add("CLIPTextEncode", clip=clip, text=hero_prompt(settings["place"], settings["style"]))
    vae = add("VAELoader", vae_name=KLEIN3["vae"])
    sampled = add("KSampler", model=unet, seed=seed, steps=KLEIN3_STEPS, cfg=1.0, sampler_name="euler", scheduler="simple",
                  positive=text, negative=add("ConditioningZeroOut", conditioning=text),
                  latent_image=add("EmptyFlux2LatentImage", width=w, height=h, batch_size=1), denoise=1.0)
    add("SaveImage", images=add("VAEDecode", samples=sampled, vae=vae), filename_prefix=prefix)
    return nodes


# ---------- 2. panorama ----------

def clean_pano(payload):
    try:
        fov = float(payload.get("fov", FOV[2]))
    except (TypeError, ValueError):
        fov = 0
    if not FOV[0] <= fov <= FOV[1]:
        raise ValueError(f"The hero frame's lens width must be between {FOV[0]} and {FOV[1]} degrees.")
    return {"hero": _picture(payload.get("hero"), "Choose a hero frame first."), "fov": round(fov, 1),
            "place": _text(payload.get("place"), 900), "style": _text(payload.get("style"), 300)}


def pano_prompt(place, style):
    said = " ".join(x for x in (f"{place.rstrip('.')}." if place else "", style) if x)
    return f"{PANO_TRIGGER} {said}".strip()


def build_pano(settings, control, seed=1, prefix="storyboard/stage"):
    """`control` is the 2:1 picture in ComfyUI's input folder: the hero frame projected onto it, green everywhere else."""
    nodes, add = removal._graph()
    unet = add("UNETLoader", unet_name=KLEIN9["diffusion_models"], weight_dtype="default")
    model = add("LoraLoaderModelOnly", model=unet, lora_name=KLEIN9["loras"], strength_model=PANO["lora"])
    clip = add("CLIPLoader", clip_name=KLEIN9["text_encoders"], type="flux2", device="default")
    vae = add("VAELoader", vae_name=KLEIN9["vae"])
    w, h = PANO_SIZE
    picture = add("ImageScale", image=add("LoadImage", image=control), upscale_method="nearest-exact", width=w, height=h, crop="disabled")
    encoded = add("VAEEncode", pixels=picture, vae=vae)
    positive = add("ReferenceLatent", conditioning=add("CLIPTextEncode", clip=clip, text=pano_prompt(settings["place"], settings["style"])),
                   latent=encoded)
    negative = add("ReferenceLatent", conditioning=add("CLIPTextEncode", clip=clip, text=PANO_NEGATIVE), latent=encoded)
    sampled = add("KSampler", model=model, seed=seed, steps=PANO["steps"], cfg=PANO["cfg"], sampler_name="euler", scheduler="simple",
                  positive=positive, negative=negative, latent_image=encoded, denoise=1.0)
    add("SaveImage", images=add("VAEDecode", samples=sampled, vae=vae), filename_prefix=prefix)
    return nodes


# ---------- 3. views (cut in the page) ----------

def clean_view(payload):
    try:
        yaw, pitch, fov = (round(float(payload.get(k)), 1) for k in ("yaw", "pitch", "fov"))
    except (TypeError, ValueError):
        raise ValueError("A view needs the direction the camera faces, its tilt and its lens width.")
    if not (-180 <= yaw <= 360 and -90 <= pitch <= 90 and 10 <= fov <= 150):
        raise ValueError("That camera direction is out of range.")
    return {"pano": _picture(payload.get("pano"), "Choose a panorama first."), "yaw": yaw, "pitch": pitch, "fov": fov}


# ---------- 4. shots ----------

def clean_shot(payload):
    view = _picture(payload.get("view"), "Choose a camera view first.")
    cast = payload.get("cast") or []
    if not isinstance(cast, list) or not 1 <= len(cast) <= MAX_CAST:
        raise ValueError(f"Choose an actor with at least one picture (up to {MAX_CAST} of their pictures are used).")
    cast = [_picture(c, "One of the actor's pictures is not a picture this server knows.") for c in cast]
    try:
        width, height = removal.work_size(int(payload.get("width")), int(payload.get("height")))
    except (TypeError, ValueError):
        raise ValueError("The view's size must be whole numbers.")
    return {"view": view, "cast": cast, "width": width, "height": height,
            "who": _text(payload.get("who"), 80) or "the character", "action": _text(payload.get("action"), 600, "Say what the character is doing."),
            "style": _text(payload.get("style"), 300)}


def shot_prompt(who, action, cast_count, style=""):
    refs = ", ".join(f"<ref_image_{i + 1}>" for i in range(cast_count))
    return (f"<ref_image_0> is a camera view of a room. Redraw this exact view with {who} in it: {action.rstrip('.')}. "
            f"The room, the camera's position, angle and lens, the furniture, the lighting and the colours are the same as in "
            f"<ref_image_0>. {who[0].upper() + who[1:]} looks exactly like the character in {refs}: the same face, hair, "
            f"body, outfit and colours. {who[0].upper() + who[1:]} is lit by the room's own lights, casts shadows into the room, "
            f"and touches the seats, floor and controls naturally where the action needs it. The art style matches <ref_image_0>. "
            f"{style}").strip()


def build_shot(settings, seed=1, prefix="storyboard/stage"):
    """The whole view redrawn with the cast in it: the view is the first reference, the actor's pictures the next ones."""
    nodes, add = removal._graph()
    w, h = settings["width"], settings["height"]
    vae = add("VAELoader", vae_name=KLEIN3["vae"])
    room = add("ImageScale", image=add("LoadImage", image=settings["view"]), upscale_method="lanczos", width=w, height=h, crop="disabled")
    unet = add("UNETLoader", unet_name=KLEIN3["diffusion_models"], weight_dtype="default")
    clip = add("CLIPLoader", clip_name=KLEIN3["text_encoders"], type="flux3", device="default")
    text = add("CLIPTextEncode", clip=clip, text=shot_prompt(settings["who"], settings["action"], len(settings["cast"]), settings["style"]))
    cond = add("ReferenceLatent", conditioning=text, latent=add("VAEEncode", pixels=room, vae=vae))
    for image in settings["cast"]:
        person = add("ImageScaleToTotalPixels", image=add("LoadImage", image=image), upscale_method="lanczos", megapixels=1.0, resolution_steps=16)
        cond = add("ReferenceLatent", conditioning=cond, latent=add("VAEEncode", pixels=person, vae=vae))
    sampled = add("KSampler", model=unet, seed=seed, steps=KLEIN3_STEPS, cfg=1.0, sampler_name="euler", scheduler="simple",
                  positive=cond, negative=add("ConditioningZeroOut", conditioning=text),
                  latent_image=add("EmptyFlux2LatentImage", width=w, height=h, batch_size=1), denoise=1.0)
    add("SaveImage", images=add("VAEDecode", samples=sampled, vae=vae), filename_prefix=prefix)
    return nodes


# ---------- what can run ----------

def readiness(files, clip_types):
    """`files` is {folder: [names]} from ComfyUI, `clip_types` the text encoder types it knows. -> {step: {ready, why}}"""
    def check(wanted, kind, name, version):
        if kind not in clip_types:
            return {"ready": False, "why": f"This ComfyUI cannot run {name} yet (it needs {version} or later). Update ComfyUI with ./comfy-update.sh."}
        gone = [f for folder, f in wanted.items() if f not in files.get(folder, [])]
        if gone:
            return {"ready": False, "why": f"{name} is missing: " + ", ".join(gone) + ". Download it in System status, under AI models."}
        return {"ready": True, "why": ""}
    klein3 = check(KLEIN3, "flux3", "FLUX 3 Image Klein", "v0.41.0")
    return {"hero": klein3, "pano": check(KLEIN9, "flux2", "FLUX.2 Klein base 9B with the panorama LoRA", "v0.9.2"), "shot": klein3}


def label(step, settings):
    if step == "hero":
        return "Stage hero frame · " + settings["place"][:50]
    if step == "pano":
        return "Stage panorama"
    if step == "view":
        return f"Stage view · facing {settings['yaw']:.0f}°, tilt {settings['pitch']:.0f}°, lens {settings['fov']:.0f}°"
    return f"Stage shot · {settings['who']} · {settings['action'][:50]}"
