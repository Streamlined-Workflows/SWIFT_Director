"""Video Editing: work done to a clip after it has been rendered.

Each tool here takes a finished clip and makes a new one beside it; the clip it started from is never changed. A tool is
one entry in TOOLS plus a function that builds its ComfyUI graph, so adding another (effects, say) does not touch the
ones already here.

Upscale is the first tool. It uses ComfyUI's own nodes only:
  LoadVideo -> GetVideoComponents -> [UpscaleModelLoader + ImageUpscaleWithModel] -> ImageScale -> CreateVideo -> SaveVideo
The clip's sound and frame rate are carried across untouched. With no upscaling model chosen it is a plain resize, which
adds no detail but brings clips of different sizes to one size.

Built on 2026-12-03 from the node names in ComfyUI's source. Not yet run on the render server.
"""

TOOLS = [
    {"id": "upscale", "name": "Upscale",
     "about": "Makes a larger copy of a clip. With an upscaling model it redraws each frame with more detail; without one it is a "
              "clean resize. The sound and the timing are not touched."},
]
HEIGHTS = (720, 1080, 1440, 2160)        # the sizes offered, by picture height
LIMIT = 4320                             # no side longer than this
FRAME_BYTES = 12                         # one pixel of one frame, held as three 32-bit numbers


def known(tool):
    return any(t["id"] == tool for t in TOOLS)


def fit(width, height, target_height):
    """The size a clip of width x height becomes at `target_height`, same shape, both sides even."""
    width, height, target_height = int(width), int(height), int(target_height)
    if width <= 0 or height <= 0:
        raise ValueError("The clip's size is not known yet. Let the clip load in the player first.")
    return max(2, round(width * target_height / height / 2) * 2), max(2, target_height // 2 * 2)


def clean_upscale(payload, models):
    """Check what the page asked for. -> {width, height, model}"""
    try:
        width, height = int(payload.get("width")), int(payload.get("height"))
    except (TypeError, ValueError):
        raise ValueError("Choose a final size for the clip.")
    if not (64 <= width <= LIMIT and 64 <= height <= LIMIT):
        raise ValueError(f"The final size must be between 64 and {LIMIT} pixels on each side.")
    if width % 2 or height % 2:
        raise ValueError("The final width and height must be even numbers.")
    model = str(payload.get("model") or "")
    if model and model not in models:
        raise ValueError("That upscaling model is not in ComfyUI's upscale_models folder.")
    return {"width": width, "height": height, "model": model}


def memory_needed(frames, width, height):
    """Roughly what the finished frames occupy while they are being put back into a video, in bytes."""
    return int(frames) * int(width) * int(height) * FRAME_BYTES


def label(settings):
    return f"upscaled to {settings['width']} x {settings['height']}" + ("" if settings.get("model") else " (resize)")


def build_upscale(source, settings, prefix="storyboard/edit"):
    """ComfyUI graph that makes a larger copy of `source`, a video in ComfyUI's input folder."""
    nodes = {}

    def add(kind, **inputs):
        nodes[str(len(nodes) + 1)] = {"class_type": kind, "inputs": inputs}
        return str(len(nodes))

    video = add("LoadVideo", file=source)
    parts = add("GetVideoComponents", video=[video, 0])                 # images, audio, fps
    frames = [parts, 0]
    if settings.get("model"):
        loader = add("UpscaleModelLoader", model_name=settings["model"])
        frames = [add("ImageUpscaleWithModel", upscale_model=[loader, 0], image=frames), 0]
    sized = add("ImageScale", image=frames, upscale_method="lanczos", width=settings["width"], height=settings["height"], crop="disabled")
    made = add("CreateVideo", images=[sized, 0], fps=[parts, 2], audio=[parts, 1])
    add("SaveVideo", video=[made, 0], filename_prefix=prefix, format="auto", codec="auto")           # as every other clip is saved
    return nodes
