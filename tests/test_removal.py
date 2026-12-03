"""Asset Removal: the subject on its own, or the background without it. No ComfyUI is needed; its replies are stood in for."""
import os
import tempfile
import unittest

_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault("DATA_DIR", _TMP.name)             # must be set before the app is imported

import app            # noqa: E402
import removal        # noqa: E402

ALL_FILES = {"background_removal": ["birefnet.safetensors"],
             "diffusion_models": ["flux3-image-klein-int8-convrot.safetensors", "flux2_dev_fp8mixed.safetensors"],
             "text_encoders": ["qwen3vl_4b_int8_convrot.safetensors", "mistral_3_small_flux2_bf16.safetensors"],
             "vae": ["flux2-vae.safetensors"], "loras": ["Flux2TurboComfyv2.safetensors"]}


def linked(graph):
    """Every link points at a node that exists."""
    return all(v[0] in graph for n in graph.values() for v in n["inputs"].values() if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str))


def by_kind(graph):
    out = {}
    for k, n in graph.items():
        out.setdefault(n["class_type"], []).append((k, n["inputs"]))
    return out


class Graphs(unittest.TestCase):
    def test_the_subject_is_the_picture_with_birefnets_mask_as_its_transparency(self):
        g = removal.build_subject("photo.png", prefix="storyboard/p/x")
        k = by_kind(g)
        self.assertTrue(linked(g))
        load, mask = k["LoadImage"][0][0], k["RemoveBackground"][0][0]
        self.assertEqual(k["LoadBackgroundRemovalModel"][0][1]["bg_removal_name"], "birefnet.safetensors")
        self.assertEqual(k["RemoveBackground"][0][1]["image"], [load, 0])
        self.assertEqual(k["InvertMask"][0][1]["mask"], [mask, 0])                  # JoinImageWithAlpha cuts away what its mask marks
        self.assertEqual(k["JoinImageWithAlpha"][0][1]["image"], [load, 0])
        self.assertNotIn("ImageScale", k)                                           # the cut-out keeps the picture's own size
        self.assertEqual(k["SaveImage"][0][1]["filename_prefix"], "storyboard/p/x")

    def settings(self, model):
        return removal.clean({"image": "photo.png", "output": "background", "model": model, "grow": 20, "text": "an empty seat",
                              "width": 1920, "height": 1080}, {"flux3_klein", "flux2_dev"})

    def check_repair(self, g, size):
        k = by_kind(g)
        self.assertTrue(linked(g))
        picture = k["LoadImage"][0][0]                                              # within the size limit: the picture as it is
        self.assertEqual(k["RemoveBackground"][0][1]["image"], [picture, 0])
        sizes = [(i["width"], i["height"]) for _, i in k["ImageScale"]]
        self.assertEqual(sizes, [size, (1920, 1080)])                                # painted at multiples of 16, pasted back at full size
        area = k["GrowMask"][0][0]
        self.assertEqual(k["GrowMask"][0][1]["expand"], 20)
        self.assertEqual(k["MaskToImage"][0][1]["mask"], [area, 0])                # the grown mask, softened for the paste
        paste = k["ImageCompositeMasked"][0][1]
        self.assertEqual((paste["destination"], paste["mask"]), ([picture, 0], [k["ImageToMask"][0][0], 0]))
        self.assertEqual(paste["source"], [k["ImageScale"][1][0], 0])              # the model's picture, sized back
        # the model is shown the whole picture and redraws the frame; nothing is painted out first
        self.assertEqual(k["ImageScale"][0][1]["image"], [picture, 0])
        self.assertEqual(k["VAEEncode"][0][1]["pixels"], [k["ImageScale"][0][0], 0])
        self.assertEqual(k["ReferenceLatent"][0][1]["latent"], [k["VAEEncode"][0][0], 0])
        self.assertEqual(k["EmptyFlux2LatentImage"][0][1]["width"], size[0])
        self.assertFalse({"SetLatentNoiseMask", "EmptyImage"} & set(k))
        self.assertIn("removed completely", k["CLIPTextEncode"][0][1]["text"])
        return k

    def test_klein_repairs_with_its_own_files_and_the_templates_sampler(self):
        k = self.check_repair(removal.build_background(self.settings("flux3_klein"), seed=7), (1920, 1088))
        self.assertEqual(k["UNETLoader"][0][1]["unet_name"], "flux3-image-klein-int8-convrot.safetensors")
        self.assertEqual((k["CLIPLoader"][0][1]["clip_name"], k["CLIPLoader"][0][1]["type"]), ("qwen3vl_4b_int8_convrot.safetensors", "flux3"))
        self.assertEqual(k["VAELoader"][0][1]["vae_name"], "flux2-vae.safetensors")
        ks = k["KSampler"][0][1]
        self.assertEqual((ks["steps"], ks["cfg"], ks["sampler_name"], ks["scheduler"], ks["seed"], ks["denoise"]), (16, 1.0, "euler", "simple", 7, 1.0))
        self.assertEqual(ks["latent_image"], [k["EmptyFlux2LatentImage"][0][0], 0])
        text = k["CLIPTextEncode"][0][1]["text"]
        self.assertIn("<ref_image_0>", text)
        self.assertIn("an empty seat", text)

    def test_flux2_dev_repairs_the_way_fix_an_area_does(self):
        k = self.check_repair(removal.build_background(self.settings("flux2_dev"), seed=7), (1920, 1088))
        self.assertEqual(k["UNETLoader"][0][1]["unet_name"], "flux2_dev_fp8mixed.safetensors")
        self.assertEqual(k["CLIPLoader"][0][1]["type"], "flux2")
        self.assertIn("SamplerCustomAdvanced", k)
        self.assertIn("image 1", k["CLIPTextEncode"][0][1]["text"])

    def test_large_pictures_are_repaired_at_about_four_megapixels_in_steps_of_16(self):
        W, H = removal.final_size(6000, 4000)
        self.assertLessEqual(W * H, removal.MAX_AREA * 1.001)
        self.assertAlmostEqual(W / H, 1.5, places=2)
        w, h = removal.work_size(W, H)
        self.assertEqual((w % 16, h % 16), (0, 0))
        self.assertEqual((removal.final_size(832, 480), removal.work_size(832, 480)), ((832, 480), (832, 480)))
        s = removal.clean({"image": "big.png", "output": "background", "model": "flux2_dev", "width": 6000, "height": 4000}, {"flux2_dev"})
        self.assertTrue(s["scaled"])
        k = by_kind(removal.build_background(s))
        self.assertEqual(k["RemoveBackground"][0][1]["image"], [k["ImageScale"][0][0], 0])     # scaled down first, then everything at that size


class Checking(unittest.TestCase):
    def test_only_sensible_requests_are_taken(self):
        ok = removal.clean({"image": "photo.png", "output": "subject", "model": "nonsense"}, set())
        self.assertEqual((ok["output"], ok["model"]), ("subject", ""))               # the cut-out needs no repair model
        bad = [{"image": "../x.png", "output": "subject"}, {"image": "a/b.png", "output": "subject"}, {"image": "x.exe", "output": "subject"},
               {"image": "photo.png", "output": "explode"},
               {"image": "photo.png", "output": "background", "model": "flux3_klein", "grow": 20, "width": 800, "height": 600},   # not ready
               {"image": "photo.png", "output": "background", "model": "flux2_dev", "grow": 99, "width": 800, "height": 600},
               {"image": "photo.png", "output": "background", "model": "flux2_dev", "grow": 8}]                                   # no size
        for b in bad:
            with self.assertRaises(ValueError, msg=b):
                removal.clean(b, {"flux2_dev"})

    def test_what_is_ready_follows_the_files_and_the_comfyui_version(self):
        r = removal.readiness(ALL_FILES, ["flux2", "flux3"], True)
        self.assertTrue(r["birefnet"]["ready"])
        self.assertEqual([m["ready"] for m in r["models"]], [True, True])
        old = removal.readiness(ALL_FILES, ["flux2"], True)                       # a ComfyUI from before FLUX 3
        self.assertEqual([m["ready"] for m in old["models"]], [False, True])
        self.assertIn("v0.41.0", old["models"][0]["why"])
        none = removal.readiness({}, ["flux2", "flux3"], True)
        self.assertFalse(none["birefnet"]["ready"])
        self.assertIn("qwen3vl_4b_int8_convrot.safetensors", none["models"][0]["why"])
        self.assertFalse(removal.readiness(ALL_FILES, ["flux2", "flux3"], False)["birefnet"]["ready"])


class Starting(unittest.TestCase):
    def setUp(self):
        self.real = (app.comfy_json, app.assist.unload)
        self.sent = []
        app.assist.unload = lambda: None

        def comfy(path, payload=None, timeout=30):
            if path.startswith("/models/"):
                return ALL_FILES.get(path.split("/")[-1], [])
            if path == "/object_info/CLIPLoader":
                return {"CLIPLoader": {"input": {"required": {"type": [["flux2", "flux3"]]}}}}
            if path == "/object_info/RemoveBackground":
                return {"RemoveBackground": {}}
            self.sent.append(payload)
            return {"prompt_id": "job1"}
        app.comfy_json = comfy
        self.pid = app.save_project(app.normalize(app.empty_project("Removal")))["id"]

    def tearDown(self):
        app.comfy_json, app.assist.unload = self.real

    def test_the_tab_is_told_what_it_can_offer(self):
        info = app.removal_info()
        self.assertEqual([o["id"] for o in info["outputs"]], ["subject", "background"])
        self.assertEqual(info["default_model"], "flux3_klein")
        self.assertTrue(all(m["ready"] for m in info["models"]))

    def test_a_job_is_recorded_on_the_project_and_its_settings_kept(self):
        job = app.removal_start(self.pid, {"image": "photo.png", "label": "Cockpit", "output": "background", "model": "flux3_klein",
                                           "grow": 12, "width": 1248, "height": 720})["job"]
        self.assertEqual((job["kind"], job["source"], job["steps"], job["status"]), ("removal", "photo.png", 16, "queued"))
        self.assertEqual(job["label"], "Repaired background · Cockpit")
        self.assertEqual(job["removal"]["model"], "flux3_klein")
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(app.load_project(self.pid)["image_jobs"][-1]["id"], job["id"])

    def test_nothing_is_sent_when_the_request_is_refused(self):
        with self.assertRaises(ValueError):
            app.removal_start(self.pid, {"image": "photo.png", "output": "background", "model": "nope", "width": 800, "height": 600})
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()
