"""ComfyUI workflow builders for the storyboard app.

Two engines, both verified on the render server on 2026-11-21:
  story   - Wan 2.1 image-to-video (16 fps), chained from the last frame for long segments
  singing - Wan 2.1 InfiniteTalk (25 fps), audio-driven, chained with motion-frame overlap

A third, chosen per segment, added on 2026-12-02:
  MiniMax H3 - picture and sound in one pass (24 fps), up to about 15 s a pass. Story clips from a begin shot ran on the
               render server on 2026-12-03, at 20 steps and at 8. Singing clips, which anchor the song as an audio guide,
               have not been run there yet.
"""
import math
import re

MODELS = {
    "unet_i2v": "Wan2_1-I2V-14B-480p_fp8_e4m3fn_scaled_KJ.safetensors",
    "lora_i2v": "lightx2v_I2V_14B_480p_cfg_step_distill_rank64_bf16.safetensors",
    "text_encoder": "umt5_xxl_fp8_e4m3fn_scaled.safetensors",
    "vae": "Wan2_1_VAE_bf16.safetensors",
    "clip_vision": "clip_vision_h.safetensors",
    "talk_patch": "wan2.1_infiniteTalk_single_fp16.safetensors",
    "audio_encoder": "wav2vec2-chinese-base_fp16.safetensors",
    # Wan 2.2 pair, used when a story segment has an end shot (first-and-last-frame video)
    "unet_22_high": "wan2.2_i2v_high_noise_14B_fp8_scaled.safetensors",
    "unet_22_low": "wan2.2_i2v_low_noise_14B_fp8_scaled.safetensors",
    "lora_22_high": "wan2.2_i2v_lightx2v_4steps_lora_v1_high_noise.safetensors",
    "lora_22_low": "wan2.2_i2v_lightx2v_4steps_lora_v1_low_noise.safetensors",
    "vae_22": "wan_2.1_vae.safetensors",
    # FLUX.2 [dev], used to generate stills (actor views, shots)
    "flux2": "flux2_dev_fp8mixed.safetensors",
    "flux2_turbo": "Flux2TurboComfyv2.safetensors",
    "flux2_text": "mistral_3_small_flux2_bf16.safetensors",
    "flux2_vae": "flux2-vae.safetensors",
    # MiniMax H3, an optional engine for Story segments that makes sound with the picture
    "h3_unet": "minimax_h3_fl2va_pruned_int8_convrot.safetensors",          # 21 GB, 8-bit: used when the one below is absent
    "h3_unet_full": "minimax_h3_fl2va_pruned_bf16.safetensors",             # 40 GB, not compressed: used when it is on the server
    "h3_text": "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
    "h3_video_vae": "minimax_h3_video_vae_fp16.safetensors",
    "h3_audio_vae": "minimax_h3_audio_vae_fp32.safetensors",
    "h3_turbo": "minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors",
}
IMAGE_STEPS = 8

STORY_FPS = 16
STORY_PASS = 81          # frames per pass (5 s)
SING_FPS = 25
SING_PASS = 81           # frames per pass (3.24 s)
SING_MOTION = 9          # frames of overlap fed back into each extension pass
STORY_STEPS = 4
SING_STEPS = 6
H3_FPS = 24
H3_PASS = 362            # frames per pass (15 s), the longest the model is described as making
H3_STEPS = 20            # ComfyUI's template value
H3_FAST_STEPS = 8        # with the 8-step turbo LoRA
VIDEO_MODELS = ("", "h3", "h3_fast", "h3_premium")     # a segment's choice; "" is Wan
H3_NATIVE = 1344 * 768   # the picture area H3 was trained at; Premium renders there, the others at the project's size
NEGATIVE = "blurry, distorted, low quality, static, watermark, text"
# How much prompt each kind of model reads. Both count tokens (word pieces), not characters; English runs at about four
# characters a token, so the character figure is an estimate and the page says so.
#   image  FLUX.2 [dev]: its makers' pipeline takes at most 512 tokens.
#   video  Wan 2.1 and 2.2, and the singing clips built on Wan 2.1: their UMT5-XXL text encoder was trained at 512 tokens.
#          ComfyUI does not cut a longer prompt off for Wan; it passes the rest to a model that never saw prompts that long.
PROMPT_LIMITS = {"image": {"model": "FLUX.2 [dev]", "tokens": 512, "characters": 2000},
                 "video": {"model": "Wan 2.1 / 2.2", "tokens": 512, "characters": 2000}}


class Graph:
    """Tiny helper that hands out node ids and returns [id, output] links."""

    def __init__(self):
        self.nodes = {}
        self._n = 0

    def add(self, class_type, **inputs):
        self._n += 1
        nid = str(self._n)
        self.nodes[nid] = {"class_type": class_type, "inputs": inputs}
        return nid

    def out(self, nid, index=0):
        return [nid, index]


def safe_name(text):
    return re.sub(r"[^A-Za-z0-9_-]+", "_", text or "segment").strip("_")[:40] or "segment"


def story_plan(duration):
    """Return (total_frames, passes) for a story segment of `duration` seconds."""
    total = max(17, int(round(duration * STORY_FPS)))
    if total - STORY_PASS < 8:                       # not worth a whole extra pass for a few frames
        total = min(total, STORY_PASS)
    if total <= STORY_PASS:
        total = min(STORY_PASS, math.ceil((total - 1) / 4) * 4 + 1)   # Wan needs 4n+1 frames
        return total, 1
    passes = 1 + math.ceil((total - STORY_PASS) / (STORY_PASS - 1))
    return total, passes


def singing_plan(duration):
    """Return (total_frames, passes) for a singing segment of `duration` seconds."""
    total = max(25, int(round(duration * SING_FPS)))
    if total - SING_PASS < 8:
        total = min(total, SING_PASS)
    if total <= SING_PASS:
        return total, 1
    passes = 1 + math.ceil((total - SING_PASS) / (SING_PASS - SING_MOTION))
    return total, passes


def _segment_audio(g, song, start, duration):
    if not song:
        return None
    load = g.add("LoadAudio", audio=song)
    trim = g.add("TrimAudioDuration", audio=g.out(load), start_index=float(start), duration=float(duration))
    return g.out(trim)


def _save(g, frames_link, total, fps, audio_link, prefix):
    cut = g.add("ImageFromBatch", image=frames_link, batch_index=0, length=total)
    video_inputs = {"images": g.out(cut), "fps": fps, "bit_depth": 8}
    if audio_link:
        video_inputs["audio"] = audio_link
    video = g.add("CreateVideo", **video_inputs)
    g.add("SaveVideo", video=g.out(video), filename_prefix=prefix, format="auto", codec="auto")
    # Also keep the final frame as a picture, so the next segment can pick up exactly where this clip ends.
    last = g.add("ImageFromBatch", image=frames_link, batch_index=total - 1, length=1)
    g.add("SaveImage", images=g.out(last), filename_prefix=prefix + "_last")


def build_story(seg, song, seed, width=832, height=480, prefix="storyboard/clip"):
    duration = float(seg["end"]) - float(seg["start"])
    total, passes = story_plan(duration)
    g = Graph()
    unet = g.add("UNETLoader", unet_name=MODELS["unet_i2v"], weight_dtype="default")
    lora = g.add("LoraLoaderModelOnly", lora_name=MODELS["lora_i2v"], strength_model=1.0, model=g.out(unet))
    model = g.add("ModelSamplingSD3", shift=8, model=g.out(lora))
    clip = g.add("CLIPLoader", clip_name=MODELS["text_encoder"], type="wan", device="default")
    pos = g.add("CLIPTextEncode", clip=g.out(clip), text=seg.get("prompt") or "")
    neg = g.add("CLIPTextEncode", clip=g.out(clip), text=NEGATIVE)
    vae = g.add("VAELoader", vae_name=MODELS["vae"])
    cv = g.add("CLIPVisionLoader", clip_name=MODELS["clip_vision"])
    begin = g.add("LoadImage", image=seg["begin_image"])

    start_link, acc = g.out(begin), None
    for i in range(passes):
        length = total if passes == 1 else STORY_PASS
        cve = g.add("CLIPVisionEncode", clip_vision=g.out(cv), image=start_link, crop="none")
        i2v = g.add("WanImageToVideo", positive=g.out(pos), negative=g.out(neg), vae=g.out(vae),
                    width=width, height=height, length=length, batch_size=1,
                    clip_vision_output=g.out(cve), start_image=start_link)
        ks = g.add("KSampler", seed=seed + i, steps=STORY_STEPS, cfg=1, sampler_name="euler", scheduler="simple",
                   denoise=1.0, model=g.out(model), positive=g.out(i2v, 0), negative=g.out(i2v, 1),
                   latent_image=g.out(i2v, 2))
        dec = g.add("VAEDecode", samples=g.out(ks), vae=g.out(vae))
        if acc is None:
            acc = g.out(dec)
        else:
            fresh = g.add("ImageFromBatch", image=g.out(dec), batch_index=1, length=length - 1)
            acc = g.out(g.add("ImageBatch", image1=acc, image2=g.out(fresh)))
        if i < passes - 1:
            last = g.add("ImageFromBatch", image=g.out(dec), batch_index=length - 1, length=1)
            start_link = g.out(last)

    _save(g, acc, total, STORY_FPS, _segment_audio(g, song, seg["start"], duration), prefix)
    return g.nodes


def build_story_to_end(seg, song, seed, width=832, height=480, prefix="storyboard/clip"):
    """Story segment that lands on its end shot, using Wan 2.2 first-and-last-frame video.

    Wiring follows ComfyUI's video_wan2_2_14B_flf2v template (4-step LoRA variant): a high-noise
    model does steps 0-2, a low-noise model finishes. Long segments chain passes; only the final
    pass is given the end shot.
    """
    duration = float(seg["end"]) - float(seg["start"])
    total, passes = story_plan(duration)
    g = Graph()
    models = []
    for unet_key, lora_key in (("unet_22_high", "lora_22_high"), ("unet_22_low", "lora_22_low")):
        unet = g.add("UNETLoader", unet_name=MODELS[unet_key], weight_dtype="default")
        lora = g.add("LoraLoaderModelOnly", lora_name=MODELS[lora_key], strength_model=1.0, model=g.out(unet))
        models.append(g.out(g.add("ModelSamplingSD3", shift=5, model=g.out(lora))))
    clip = g.add("CLIPLoader", clip_name=MODELS["text_encoder"], type="wan", device="default")
    pos = g.add("CLIPTextEncode", clip=g.out(clip), text=seg.get("prompt") or "")
    neg = g.add("CLIPTextEncode", clip=g.out(clip), text=NEGATIVE)
    vae = g.add("VAELoader", vae_name=MODELS["vae_22"])
    begin = g.add("LoadImage", image=seg["begin_image"])
    end = g.add("LoadImage", image=seg["end_image"])

    start_link, acc = g.out(begin), None
    for i in range(passes):
        length = total if passes == 1 else STORY_PASS
        inputs = dict(positive=g.out(pos), negative=g.out(neg), vae=g.out(vae), width=width, height=height,
                      length=length, batch_size=1, start_image=start_link)
        if i == passes - 1:
            inputs["end_image"] = g.out(end)
        flf = g.add("WanFirstLastFrameToVideo", **inputs)
        common = dict(steps=4, cfg=1, sampler_name="euler", scheduler="simple",
                      positive=g.out(flf, 0), negative=g.out(flf, 1))
        first = g.add("KSamplerAdvanced", add_noise="enable", noise_seed=seed + i, start_at_step=0, end_at_step=2,
                      return_with_leftover_noise="enable", model=models[0], latent_image=g.out(flf, 2), **common)
        second = g.add("KSamplerAdvanced", add_noise="disable", noise_seed=0, start_at_step=2, end_at_step=10000,
                       return_with_leftover_noise="disable", model=models[1], latent_image=g.out(first), **common)
        dec = g.add("VAEDecode", samples=g.out(second), vae=g.out(vae))
        if acc is None:
            acc = g.out(dec)
        else:
            fresh = g.add("ImageFromBatch", image=g.out(dec), batch_index=1, length=length - 1)
            acc = g.out(g.add("ImageBatch", image1=acc, image2=g.out(fresh)))
        if i < passes - 1:
            last = g.add("ImageFromBatch", image=g.out(dec), batch_index=length - 1, length=1)
            start_link = g.out(last)

    _save(g, acc, total, STORY_FPS, _segment_audio(g, song, seg["start"], duration), prefix)
    return g.nodes


def build_image(prompt, refs=(), seed=1, width=1248, height=720, prefix="storyboard/still"):
    """One still from FLUX.2 [dev] with the 8-step turbo LoRA. `refs` are input images of the same subject.

    Wiring follows ComfyUI's image_flux2 template: each reference is encoded and chained through
    ReferenceLatent so the model keeps the subject's identity.
    """
    g = Graph()
    unet = g.add("UNETLoader", unet_name=MODELS["flux2"], weight_dtype="default")
    model = g.add("LoraLoaderModelOnly", lora_name=MODELS["flux2_turbo"], strength_model=1.0, model=g.out(unet))
    clip = g.add("CLIPLoader", clip_name=MODELS["flux2_text"], type="flux2", device="default")
    vae = g.add("VAELoader", vae_name=MODELS["flux2_vae"])
    text = g.add("CLIPTextEncode", clip=g.out(clip), text=prompt)
    cond = g.out(g.add("FluxGuidance", conditioning=g.out(text), guidance=4.0))
    for ref in list(refs)[:4]:
        img = g.add("LoadImage", image=ref)
        scaled = g.add("ImageScaleToTotalPixels", image=g.out(img), upscale_method="lanczos", megapixels=1.0, resolution_steps=1)
        enc = g.add("VAEEncode", pixels=g.out(scaled), vae=g.out(vae))
        cond = g.out(g.add("ReferenceLatent", conditioning=cond, latent=g.out(enc)))
    latent = g.add("EmptyFlux2LatentImage", width=width, height=height, batch_size=1)
    sigmas = g.add("Flux2Scheduler", steps=IMAGE_STEPS, width=width, height=height)
    sampler = g.add("KSamplerSelect", sampler_name="euler")
    noise = g.add("RandomNoise", noise_seed=seed)
    guider = g.add("BasicGuider", model=g.out(model), conditioning=cond)
    samp = g.add("SamplerCustomAdvanced", noise=g.out(noise), guider=g.out(guider), sampler=g.out(sampler),
                 sigmas=g.out(sigmas), latent_image=g.out(latent))
    dec = g.add("VAEDecode", samples=g.out(samp), vae=g.out(vae))
    g.add("SaveImage", images=g.out(dec), filename_prefix=prefix)
    return g.nodes


def build_fix(image, mask, prompt, seed=1, width=1248, height=720, prefix="storyboard/fix", refs=(), refs_first=False):
    """Repaint only the masked part of a picture with FLUX.2 (inpainting).

    `mask` is an input image, white where the picture should change. The original is encoded and sampled with a noise
    mask so only that area is regenerated; the whole original is also given as a reference so the new part matches the
    character and style. The result is pasted back over the original through the same mask, so every pixel outside
    the painted area is exactly what it was.
    """
    width, height = max(256, width // 16 * 16), max(256, height // 16 * 16)
    g = Graph()
    unet = g.add("UNETLoader", unet_name=MODELS["flux2"], weight_dtype="default")
    model = g.add("LoraLoaderModelOnly", lora_name=MODELS["flux2_turbo"], strength_model=1.0, model=g.out(unet))
    clip = g.add("CLIPLoader", clip_name=MODELS["flux2_text"], type="flux2", device="default")
    vae = g.add("VAELoader", vae_name=MODELS["flux2_vae"])
    picture = g.add("ImageScale", image=g.out(g.add("LoadImage", image=image)), upscale_method="lanczos", width=width, height=height, crop="center")
    painted = g.add("ImageScale", image=g.out(g.add("LoadImage", image=mask)), upscale_method="bilinear", width=width, height=height, crop="center")
    area = g.add("ImageToMask", image=g.out(painted), channel="red")
    original = g.add("VAEEncode", pixels=g.out(picture), vae=g.out(vae))
    text = g.add("CLIPTextEncode", clip=g.out(clip), text=prompt)
    cond = g.out(g.add("FluxGuidance", conditioning=g.out(text), guidance=4.0))
    # The model numbers reference pictures in the order they are attached. Normally the picture being repainted is image 1.
    # With refs_first the extra pictures are images 1, 2, 3 and the picture itself comes last, so a prompt can keep calling them by those numbers.
    if not refs_first:
        cond = g.out(g.add("ReferenceLatent", conditioning=cond, latent=g.out(original)))
    for ref in list(refs)[:3]:                  # pictures of a prop or asset to paint into the masked area
        img = g.add("LoadImage", image=ref)
        scaled = g.add("ImageScaleToTotalPixels", image=g.out(img), upscale_method="lanczos", megapixels=1.0, resolution_steps=1)
        cond = g.out(g.add("ReferenceLatent", conditioning=cond, latent=g.out(g.add("VAEEncode", pixels=g.out(scaled), vae=g.out(vae)))))
    if refs_first:
        cond = g.out(g.add("ReferenceLatent", conditioning=cond, latent=g.out(original)))
    latent = g.add("SetLatentNoiseMask", samples=g.out(original), mask=g.out(area))
    sigmas = g.add("Flux2Scheduler", steps=IMAGE_STEPS, width=width, height=height)
    sampler = g.add("KSamplerSelect", sampler_name="euler")
    noise = g.add("RandomNoise", noise_seed=seed)
    guider = g.add("BasicGuider", model=g.out(model), conditioning=cond)
    samp = g.add("SamplerCustomAdvanced", noise=g.out(noise), guider=g.out(guider), sampler=g.out(sampler),
                 sigmas=g.out(sigmas), latent_image=g.out(latent))
    dec = g.add("VAEDecode", samples=g.out(samp), vae=g.out(vae))
    merged = g.add("ImageCompositeMasked", destination=g.out(picture), source=g.out(dec), x=0, y=0, resize_source=False, mask=g.out(area))
    g.add("SaveImage", images=g.out(merged), filename_prefix=prefix)
    return g.nodes


def uses_h3(seg):
    return str(seg.get("video_model") or "").startswith("h3")


def takes_end_shot(seg):
    """InfiniteTalk singing only takes a start picture. Everything else, H3 singing included, can land on an end shot."""
    return seg.get("type") != "singing" or uses_h3(seg)


def h3_snap(frames):
    """H3 makes 17 frames a block plus 5: round a frame count up to the next length it accepts."""
    frames = max(5, int(frames))
    return frames + (5 - frames % 17) % 17


def h3_plan(duration):
    """Return (total_frames, passes) for an H3 segment of `duration` seconds."""
    total = max(5, int(round(duration * H3_FPS)))
    if total <= H3_PASS:
        return total, 1
    return total, 1 + math.ceil((total - H3_PASS) / (H3_PASS - 1))


def keeps_made_sound(seg):
    """Whether the clip carries the sound H3 made, in place of the song. Only a single pass has one unbroken sound track."""
    return uses_h3(seg) and seg.get("type") != "singing" and seg.get("sound") == "made" and h3_plan(float(seg["end"]) - float(seg["start"]))[1] == 1


def build_h3(seg, song, seed, width=832, height=480, prefix="storyboard/clip"):
    """Story segment on MiniMax H3. The wiring is ComfyUI's video_minimax_h3_t2v template as exported from the render
    server on 2026-12-02, with the begin shot connected as first_frame and an end shot, when there is one, as last_frame.

    A Singing segment also anchors its part of the song at frame 0 of every pass with MiniMaxH3AddGuide, so the picture is
    made to that sound, and it lands on an end shot like a Story segment does. The voice alone (seg["drive_audio"], when the song has been separated) is what it follows; the clip
    itself carries the full song. Following ComfyUI's guide for the node; not yet confirmed to hold a mouth to sung words."""
    duration = float(seg["end"]) - float(seg["start"])
    total, passes = h3_plan(duration)
    if seg.get("video_model") == "h3_premium":           # same shape as the project's pictures, at the size H3 was trained on
        grow = math.sqrt(H3_NATIVE / (width * height))
        width, height = width * grow, height * grow
    width, height = max(256, round(width / 32) * 32), max(256, round(height / 32) * 32)
    fast = seg.get("video_model") == "h3_fast"
    singing = seg.get("type") == "singing"
    if singing and not song:
        raise ValueError("A singing segment needs a song loaded.")
    g = Graph()
    model = g.out(g.add("UNETLoader", unet_name=seg.get("h3_model") or MODELS["h3_unet"], weight_dtype="default"))
    if fast:
        model = g.out(g.add("LoraLoaderModelOnly", lora_name=MODELS["h3_turbo"], strength_model=1.0, model=model))
    clip = g.add("CLIPLoader", clip_name=MODELS["h3_text"], type="minimax", device="default")
    vae = g.add("VAELoader", vae_name=MODELS["h3_video_vae"])
    sampler = g.add("KSamplerSelect", sampler_name="res_multistep")
    sigmas = g.add("BasicScheduler", scheduler="simple", steps=H3_FAST_STEPS if fast else H3_STEPS, denoise=1, model=model)
    fit = lambda link: g.out(g.add("ImageScale", image=link, upscale_method="lanczos", width=width, height=height, crop="center"))
    start_link = fit(g.out(g.add("LoadImage", image=seg["begin_image"])))
    end_link = fit(g.out(g.add("LoadImage", image=seg["end_image"]))) if seg.get("end_image") else None
    audio_vae = g.out(g.add("VAELoader", vae_name=MODELS["h3_audio_vae"])) if singing or keeps_made_sound(seg) else None
    heard = g.out(g.add("LoadAudio", audio=seg.get("drive_audio") or song)) if singing else None

    acc, left, made = None, total, None
    for i in range(passes):
        length = h3_snap(min(left if i == 0 else left + 1, H3_PASS))      # a later pass spends its first frame on the join
        inputs = dict(prompt=seg.get("prompt") or "", width=width, height=height, length=length, clip=g.out(clip), vae=g.out(vae),
                      first_frame=start_link)
        if end_link and i == passes - 1:
            inputs["last_frame"] = end_link
        i2v = g.add("MiniMaxH3ImageToVideo", **inputs)
        positive = g.out(i2v, 0)
        if singing:                                      # this pass's stretch of the song, starting on its first frame
            begins = float(seg["start"]) + max(0, total - left - (1 if i else 0)) / H3_FPS
            part = g.add("TrimAudioDuration", audio=heard, start_index=begins, duration=length / H3_FPS)
            positive = g.out(g.add("MiniMaxH3AddGuide", positive=positive, latent=g.out(i2v, 1), frame_idx=0,
                                   audio_vae=audio_vae, audio=g.out(part)))
        guider = g.add("BasicGuider", model=model, conditioning=positive)
        noise = g.add("RandomNoise", noise_seed=seed + i)
        samp = g.add("SamplerCustomAdvanced", noise=g.out(noise), guider=g.out(guider), sampler=g.out(sampler),
                     sigmas=g.out(sigmas), latent_image=g.out(i2v, 1))
        dec = g.add("VAEDecode", samples=g.out(samp), vae=g.out(vae))
        if acc is None:
            acc, made = g.out(dec), g.out(samp)
        else:                                            # a later pass opens on the frame the one before it ended on
            fresh = g.add("ImageFromBatch", image=g.out(dec), batch_index=1, length=length - 1)
            acc = g.out(g.add("ImageBatch", image1=acc, image2=g.out(fresh)))
        left -= min(left, length if i == 0 else length - 1)
        if i < passes - 1:
            start_link = g.out(g.add("ImageFromBatch", image=g.out(dec), batch_index=length - 1, length=1))

    if keeps_made_sound(seg):
        own = g.add("VAEDecodeAudio", samples=made, vae=audio_vae)
        audio = g.out(g.add("TrimAudioDuration", audio=g.out(own), start_index=0.0, duration=total / H3_FPS))
    else:
        audio = _segment_audio(g, song, seg["start"], duration)
    _save(g, acc, total, H3_FPS, audio, prefix)
    return g.nodes


def engine(seg):
    """Which engine renders this segment."""
    if uses_h3(seg):
        kind = (" singing" if seg.get("type") == "singing" else "") + (" to end shot" if seg.get("end_image") else "")
        return "MiniMax H3" + {"h3_fast": " fast", "h3_premium": " premium"}.get(seg.get("video_model"), "") + kind
    if seg.get("type") == "singing":
        return "singing"
    return "story to end shot" if seg.get("end_image") else "story"       # singing clips never have an end shot


def build_singing(seg, song, seed, width=832, height=480, prefix="storyboard/clip"):
    if not song:
        raise ValueError("A singing segment needs a song loaded.")
    duration = float(seg["end"]) - float(seg["start"])
    total, passes = singing_plan(duration)
    g = Graph()
    unet = g.add("UNETLoader", unet_name=MODELS["unet_i2v"], weight_dtype="default")
    model = g.add("LoraLoaderModelOnly", lora_name=MODELS["lora_i2v"], strength_model=1.0, model=g.out(unet))
    patch = g.add("ModelPatchLoader", name=MODELS["talk_patch"])
    clip = g.add("CLIPLoader", clip_name=MODELS["text_encoder"], type="wan", device="default")
    pos = g.add("CLIPTextEncode", clip=g.out(clip), text=seg.get("prompt") or "")
    neg = g.add("ConditioningZeroOut", conditioning=g.out(pos))
    vae = g.add("VAELoader", vae_name=MODELS["vae"])
    begin = g.add("LoadImage", image=seg["begin_image"])
    audio = _segment_audio(g, song, seg["start"], duration)
    enc_loader = g.add("AudioEncoderLoader", audio_encoder_name=MODELS["audio_encoder"])
    enc = g.add("AudioEncoderEncode", audio_encoder=g.out(enc_loader), audio=audio)
    sampler = g.add("KSamplerSelect", sampler_name="euler")

    acc = None
    for i in range(passes):
        inputs = dict(mode="single_speaker", width=width, height=height, length=SING_PASS,
                      motion_frame_count=SING_MOTION, audio_scale=1, model=g.out(model),
                      model_patch=g.out(patch), positive=g.out(pos), negative=g.out(neg), vae=g.out(vae),
                      audio_encoder_output_1=g.out(enc), start_image=g.out(begin))
        if acc is not None:
            inputs["previous_frames"] = acc
        talk = g.add("WanInfiniteTalkToVideo", **inputs)
        guider = g.add("CFGGuider", cfg=1, model=g.out(talk, 0), positive=g.out(talk, 1), negative=g.out(talk, 2))
        sigmas = g.add("BasicScheduler", scheduler="normal", steps=SING_STEPS, denoise=1, model=g.out(talk, 0))
        noise = g.add("RandomNoise", noise_seed=seed + i)
        samp = g.add("SamplerCustomAdvanced", noise=g.out(noise), guider=g.out(guider), sampler=g.out(sampler),
                     sigmas=g.out(sigmas), latent_image=g.out(talk, 3))
        dec = g.add("VAEDecode", samples=g.out(samp), vae=g.out(vae))
        if acc is None:
            acc = g.out(dec)
        else:
            # An extension pass regenerates the motion frames first; drop them so audio stays in step.
            fresh = g.add("ImageFromBatch", image=g.out(dec), batch_index=SING_MOTION, length=SING_PASS - SING_MOTION)
            acc = g.out(g.add("ImageBatch", image1=acc, image2=g.out(fresh)))

    _save(g, acc, total, SING_FPS, audio, prefix)
    return g.nodes


def plan(seg):
    """How much work a segment is: passes and sampler steps per pass (used for progress bars)."""
    duration = float(seg["end"]) - float(seg["start"])
    if uses_h3(seg):
        return {"passes": h3_plan(duration)[1], "steps": H3_FAST_STEPS if seg.get("video_model") == "h3_fast" else H3_STEPS}
    if seg.get("type") == "singing":
        return {"passes": singing_plan(duration)[1], "steps": SING_STEPS}
    if seg.get("end_image"):                      # two 2-step samplers per pass
        return {"passes": story_plan(duration)[1] * 2, "steps": 2}
    return {"passes": story_plan(duration)[1], "steps": STORY_STEPS}


def build(seg, song, seed, **kw):
    if not seg.get("begin_image"):
        raise ValueError("This segment has no begin shot yet.")
    if float(seg["end"]) <= float(seg["start"]):
        raise ValueError("Segment end must be after its start.")
    kind = engine(seg)
    if uses_h3(seg):
        return build_h3(seg, song, seed, **kw)
    if kind == "singing":
        return build_singing(dict(seg, end_image=None), song, seed, **kw)
    if kind == "story to end shot":
        return build_story_to_end(seg, song, seed, **kw)
    return build_story(seg, song, seed, **kw)
