"""Image Editor: tools that make a new picture from one the project already has. The picture started from is never changed.

The Image Editor tab holds four tools. Asset Removal lives in removal.py; the other three are here:
  Remaster - paint over part of the picture, then either
               change it: describe what goes there, or what to remove (the background is continued behind it); only the
                          painted area is replaced
               keep it:   everything else is redrawn as the prompt describes; the painted area comes back exactly
  Upscale  - make a larger copy, with an upscaling model or as a plain resize
  Effects  - layers drawn over the picture in the browser (a frame, light glare, a vignette...). The page flattens them and
             sends the finished PNG, which is checked here and filed like any other result

Remaster uses the same repair models as Asset Removal, the same way: the model is an editing model, given the whole picture
as its reference and told what the new picture is; nothing is painted out first.

Graphs built on 2026-12-03 from the node definitions in ComfyUI's source. Not yet run on the render server.
"""
import json
import math

import removal

TOOLS = [
    {"id": "removal", "name": "Asset Removal"},
    {"id": "remaster", "name": "Remaster"},
    {"id": "upscale", "name": "Upscale"},
    {"id": "effects", "name": "Effects"},
]
KINDS = ("removal", "remaster", "upscale", "effects")        # what each tool's results are filed as
FACTORS = (1.5, 2, 3, 4)
LONGEST = 8192                     # no side of an upscaled picture longer than this
FEATHER = (0, 32, 8)               # how soft the edge of a kept area is, in pixels: least, most, default
PNG = b"\x89PNG\r\n\x1a\n"
MAX_BYTES = 60 * 1024 * 1024


def png_size(data):
    """(width, height) of PNG bytes, or None when they are not a PNG."""
    if data[:8] != PNG or len(data) < 24:
        return None
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


def check_png(data, what, size=None):
    """PNG bytes the page sent: a real PNG, not too large, and `size` when one is given. -> (width, height)"""
    got = png_size(data)
    if not got or len(data) > MAX_BYTES:
        raise ValueError(f"The {what} did not arrive properly. Reload the page and try again.")
    if not (1 <= got[0] <= LONGEST and 1 <= got[1] <= LONGEST):
        raise ValueError(f"The {what} is larger than {LONGEST} pixels on a side.")
    if size and got != tuple(size):
        raise ValueError(f"The {what} is {got[0]} x {got[1]}, but the picture is {size[0]} x {size[1]}. Reload the page and try again.")
    return got


# ---------- Remaster ----------

PAINTS = ("change", "keep")         # what the painted area is: the part to change, or the part to keep
INTENTS = ("describe", "remove")    # in change: the prompt says what goes there, or what to take out


def clean_box(box):
    """The painted area's bounding box from the page: [ymin, xmin, ymax, xmax] on a 0-1000 grid, as FLUX 3 Image Klein reads it."""
    try:
        y0, x0, y1, x1 = (max(0, min(1000, int(round(float(v))))) for v in box)
    except (TypeError, ValueError):
        raise ValueError("The painted area did not arrive properly. Paint again and retry.")
    if y1 <= y0 or x1 <= x0:
        raise ValueError("The painted area is empty. Paint over what to change.")
    return [y0, x0, y1, x1]


def clean_remaster(payload, ready_models):
    """-> {image, model, paint, intent, box, subject, painted, feather, prompt, keep, width, height, given, scaled}.
    `painted` says whether a mask is sent."""
    image = str(payload.get("image") or "")
    if not removal.NAME.match(image) or ".." in image:
        raise ValueError("Choose a picture first: upload one, or apply one from the library.")
    model = str(payload.get("model") or "")
    if model not in removal.BY_MODEL:
        raise ValueError("Choose which model redraws the picture.")
    if model not in ready_models:
        raise ValueError(f"{removal.BY_MODEL[model]['name']} is not ready on the server. System status lists what it still needs.")
    paint = payload.get("paint") or "keep"
    intent = payload.get("intent") or "describe"
    if paint not in PAINTS or intent not in INTENTS:
        raise ValueError("Choose what the painted area is for, and what the prompt says.")
    prompt = str(payload.get("prompt") or "").strip()[:1200]
    subject, painted = bool(payload.get("subject")), bool(payload.get("painted"))
    box = None
    if paint == "change":
        if not prompt:
            raise ValueError("Say what to take out of the painted area." if intent == "remove" else "Describe what goes in the painted area.")
        if not painted:
            raise ValueError("Paint over what to change first.")
        box, subject = clean_box(payload.get("box")), False
    else:
        if not prompt:
            raise ValueError("Describe the new picture: what everything you did not mark should become.")
        if not subject and not painted:
            raise ValueError("Mark what to keep: paint over it, or tick Keep the subject.")
    try:
        feather = int(payload.get("feather", FEATHER[2]))
        given = (int(payload.get("width")), int(payload.get("height")))
        width, height = removal.final_size(*given)
    except (TypeError, ValueError) as e:
        raise ValueError(str(e) if "size" in str(e) else "The edge softness and the picture's size must be whole numbers.")
    if not FEATHER[0] <= feather <= FEATHER[1]:
        raise ValueError(f"The edge softness must be between {FEATHER[0]} and {FEATHER[1]} pixels.")
    return {"image": image, "model": model, "paint": paint, "intent": intent, "box": box,
            "subject": subject, "painted": painted, "feather": feather, "prompt": prompt,
            "keep": str(payload.get("keep") or "").strip()[:300], "width": width, "height": height, "given": given,
            "scaled": (width, height) != given}


def remaster_prompt(model, prompt, keep):
    ref = "<ref_image_0>" if model == "flux3_klein" else "image 1"
    kept = keep.rstrip(".") if keep else "the main subject"
    return (f"{prompt.rstrip('.')}. Made from {ref}: {kept} stays exactly as it is in {ref}, in the same place, at the same size, "
            "in the same pose, with the same look. Everything else in the picture is new, as described, and fits around it naturally "
            "in lighting, perspective and style.")


def change_prompt(model, intent, text, box):
    """The prompt for changing only the painted area. FLUX 3 Image Klein is told where it is with a bounding box, written as
    ComfyUI's Flux3LayoutPrompt writes it: the prompt, then a layout table citing <obj_1>. FLUX.2 [dev] is not; its graph
    limits the change to the painted area instead."""
    text = text.rstrip(".")
    if model == "flux3_klein":
        if intent == "remove":
            prompt = (f"<ref_image_0> with {text} in <obj_1> removed completely. Where it was, the background behind it continues "
                      "naturally: the same surfaces, lighting, perspective, texture and art style as the rest of the picture. Nothing "
                      "of it is left: no outline, no silhouette, no shadow, no reflection. Everything outside <obj_1> stays exactly as it is.")
            desc = f"where {text} was: only background now"
        else:
            prompt = (f"<ref_image_0> with the area <obj_1> showing {text}. It fits naturally into the rest of the picture in lighting, "
                      "perspective, scale and style. Everything outside <obj_1> stays exactly as it is.")
            desc = text
        return f"{prompt} {json.dumps([{'id': 'obj_1', 'bbox': box, 'desc': desc}], ensure_ascii=False)}"
    if intent == "remove":
        return (f"The same picture as image 1 with {text} removed from the repainted area. The background behind it continues there "
                "naturally, matching the surfaces, lighting, perspective, texture and art style around it. Nothing of it is left.")
    return f"The same picture as image 1, with the repainted area showing {text}, matching the lighting, perspective, scale and style around it."


def build_remaster(settings, mask_file=None, seed=1, prefix="storyboard/remaster"):
    """Keep: everything except the kept areas redrawn, the kept areas pasted back from the original.
    Change: only the painted area replaced, with what the prompt describes or with the background continued.
    `mask_file` is the painted mask in ComfyUI's input folder (white where painted), when one was painted."""
    if settings.get("paint") == "change":
        return _build_change(settings, mask_file, seed, prefix)
    model, W, H = removal.BY_MODEL[settings["model"]], settings["width"], settings["height"]
    w, h = removal.work_size(W, H)
    nodes, add = removal._graph()
    picture = add("LoadImage", image=settings["image"])
    if settings.get("scaled"):
        picture = add("ImageScale", image=picture, upscale_method="lanczos", width=W, height=H, crop="disabled")
    keep = None
    if settings.get("painted"):
        painted = add("ImageScale", image=add("LoadImage", image=mask_file), upscale_method="bilinear", width=W, height=H, crop="disabled")
        keep = add("ImageToMask", image=painted, channel="red")
    if settings.get("subject"):
        bg = add("LoadBackgroundRemovalModel", bg_removal_name=removal.BIREFNET)
        subject = add("ThresholdMask", mask=add("RemoveBackground", bg_removal_model=bg, image=picture, resolution=removal.BIREFNET_SIZE), value=0.5)
        keep = subject if keep is None else add("MaskComposite", destination=keep, source=subject, x=0, y=0, operation="or")
    if settings["feather"]:
        radius = max(1, min(31, settings["feather"]))
        keep = add("ImageToMask", image=add("ImageBlur", image=add("MaskToImage", mask=keep), blur_radius=radius, sigma=min(10.0, max(0.1, radius / 2))),
                   channel="red")
    vae = add("VAELoader", vae_name=model["files"]["vae"])
    encoded = add("VAEEncode", pixels=add("ImageScale", image=picture, upscale_method="lanczos", width=w, height=h, crop="disabled"), vae=vae)
    latent = add("EmptyFlux2LatentImage", width=w, height=h, batch_size=1)
    made = removal.sample(add, settings["model"], remaster_prompt(settings["model"], settings["prompt"], settings["keep"]), encoded, latent, vae, seed, w, h)
    made = add("ImageScale", image=made, upscale_method="lanczos", width=W, height=H, crop="disabled")
    add("SaveImage", images=add("ImageCompositeMasked", destination=made, source=picture, x=0, y=0, resize_source=False, mask=keep),
        filename_prefix=prefix)
    return nodes


def _build_change(settings, mask_file, seed, prefix):
    """Only the painted area replaced. FLUX 3 Image Klein edits the whole frame by instruction, told where by the bounding box;
    FLUX.2 [dev] repaints only inside the mask, as Fix an area does. Either way the result is pasted back through the painted
    mask, softened, so every pixel away from it is exactly the original."""
    model, W, H = removal.BY_MODEL[settings["model"]], settings["width"], settings["height"]
    w, h = removal.work_size(W, H)
    nodes, add = removal._graph()
    picture = add("LoadImage", image=settings["image"])
    if settings.get("scaled"):
        picture = add("ImageScale", image=picture, upscale_method="lanczos", width=W, height=H, crop="disabled")
    painted = add("ImageScale", image=add("LoadImage", image=mask_file), upscale_method="bilinear", width=W, height=H, crop="disabled")
    area = add("ImageToMask", image=painted, channel="red")
    seam = area
    if settings["feather"]:
        radius = max(1, min(31, settings["feather"]))
        # grown by half the softness first, so the soft edge reaches past the painting rather than eating into it
        grown = add("GrowMask", mask=area, expand=radius // 2, tapered_corners=True)
        seam = add("ImageToMask", image=add("ImageBlur", image=add("MaskToImage", mask=grown), blur_radius=radius, sigma=min(10.0, max(0.1, radius / 2))),
                   channel="red")
    vae = add("VAELoader", vae_name=model["files"]["vae"])
    encoded = add("VAEEncode", pixels=add("ImageScale", image=picture, upscale_method="lanczos", width=w, height=h, crop="disabled"), vae=vae)
    prompt = change_prompt(settings["model"], settings["intent"], settings["prompt"], settings["box"])
    if settings["model"] == "flux3_klein":
        latent = add("EmptyFlux2LatentImage", width=w, height=h, batch_size=1)
    else:
        latent = add("SetLatentNoiseMask", samples=encoded, mask=seam)
    made = removal.sample(add, settings["model"], prompt, encoded, latent, vae, seed, w, h)
    made = add("ImageScale", image=made, upscale_method="lanczos", width=W, height=H, crop="disabled")
    add("SaveImage", images=add("ImageCompositeMasked", destination=picture, source=made, x=0, y=0, resize_source=False, mask=seam),
        filename_prefix=prefix)
    return nodes


# ---------- Upscale ----------

def upscale_size(width, height, factor):
    return round(int(width) * float(factor)), round(int(height) * float(factor))


def clean_upscale(payload, models):
    """-> {image, factor, model, width, height}. `models` is the file names in ComfyUI's upscale_models folder."""
    image = str(payload.get("image") or "")
    if not removal.NAME.match(image) or ".." in image:
        raise ValueError("Choose a picture first: upload one, or apply one from the library.")
    try:
        factor = float(payload.get("factor"))
        width, height = upscale_size(payload.get("width"), payload.get("height"), factor)
    except (TypeError, ValueError):
        raise ValueError("Choose how much larger to make it, and let the picture load first.")
    if factor not in FACTORS:
        raise ValueError("Choose one of the sizes offered.")
    if max(width, height) > LONGEST or min(width, height) < 2:
        raise ValueError(f"That would be {width} x {height}; no side may be longer than {LONGEST} pixels. Choose a smaller size.")
    model = str(payload.get("model") or "")
    if model and model not in models:
        raise ValueError("That upscaling model is not in ComfyUI's upscale_models folder.")
    return {"image": image, "factor": factor, "model": model, "width": width, "height": height}


def build_upscale(settings, prefix="storyboard/upscale"):
    """A larger copy: redrawn by an upscaling model (which works at its own scale) and then sized exactly, or a plain resize."""
    nodes, add = removal._graph()
    picture = add("LoadImage", image=settings["image"])
    if settings.get("model"):
        picture = add("ImageUpscaleWithModel", upscale_model=add("UpscaleModelLoader", model_name=settings["model"]), image=picture)
    sized = add("ImageScale", image=picture, upscale_method="lanczos", width=settings["width"], height=settings["height"], crop="disabled")
    add("SaveImage", images=sized, filename_prefix=prefix)
    return nodes


def label(tool, settings, source_label):
    src = str(source_label or "Picture")[:60]
    if tool == "remaster":
        if settings.get("paint") == "change":
            return ("Removed " if settings.get("intent") == "remove" else "Changed ") + f"{settings['prompt'][:40]} · {src}"
        return f"Remastered · {src}"
    if tool == "upscale":
        return f"Upscaled to {settings['width']} x {settings['height']}" + ("" if settings.get("model") else " (resize)") + f" · {src}"
    return f"Effects · {src}"


def megapixels(width, height):
    return round(width * height / 1e6, 1)


def memory_hint(width, height):
    """Roughly what an upscale holds while it works, in GB: the frame as 32-bit numbers, several copies."""
    return math.ceil(width * height * 12 * 4 / 1e9 * 10) / 10
