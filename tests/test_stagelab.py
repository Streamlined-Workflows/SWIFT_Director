"""Stage Lab (prototype): hero frame, panorama and shot graphs, input checks, and what can run. No ComfyUI is needed."""
import os
import tempfile
import unittest

_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault("DATA_DIR", _TMP.name)             # must be set before the app is imported

import app            # noqa: E402
import models         # noqa: E402
import stagelab       # noqa: E402
from tests.test_removal import by_kind, linked      # noqa: E402
from tests.test_imageedit import data_url, png      # noqa: E402

FILES = {"diffusion_models": ["flux3-image-klein-int8-convrot.safetensors", "flux-2-klein-base-9b-fp8.safetensors"],
         "text_encoders": ["qwen3vl_4b_int8_convrot.safetensors", "qwen_3_8b_fp8mixed.safetensors"],
         "vae": ["flux2-vae.safetensors"], "loras": ["flux-2-klein-9B-360-erp-outpaint-lora_V1.safetensors"]}


class Graphs(unittest.TestCase):
    def test_the_hero_frame_is_klein_from_text_alone_at_the_hero_size(self):
        g = stagelab.build_hero(stagelab.clean_hero({"place": "A ship cockpit", "style": "Cartoon."}), seed=3)
        k = by_kind(g)
        self.assertTrue(linked(g))
        self.assertNotIn("ReferenceLatent", k)
        self.assertEqual(k["CLIPLoader"][0][1]["type"], "flux3")
        latent = k["EmptyFlux2LatentImage"][0][1]
        self.assertEqual((latent["width"], latent["height"]), stagelab.HERO_SIZE)
        prompt = k["CLIPTextEncode"][0][1]["text"]
        self.assertIn("A ship cockpit", prompt)
        self.assertIn("no people", prompt)

    def test_the_panorama_follows_the_lora_authors_workflow(self):
        settings = stagelab.clean_pano({"hero": "hero.png", "fov": 80, "place": "A ship cockpit"})
        g = stagelab.build_pano(settings, "control.png", seed=5)
        k = by_kind(g)
        self.assertTrue(linked(g))
        self.assertEqual(k["UNETLoader"][0][1]["unet_name"], "flux-2-klein-base-9b-fp8.safetensors")
        self.assertEqual(k["LoraLoaderModelOnly"][0][1]["strength_model"], 0.9)
        self.assertEqual(k["CLIPLoader"][0][1]["type"], "flux2")
        sampler = k["KSampler"][0][1]
        self.assertEqual((sampler["steps"], sampler["cfg"], sampler["sampler_name"], sampler["scheduler"], sampler["denoise"]),
                         (20, 5.0, "euler", "simple", 1.0))
        encoded = k["VAEEncode"][0][0]
        # the control picture is the starting latent and the reference on both prompts
        self.assertEqual(sampler["latent_image"][0], encoded)
        self.assertEqual(len(k["ReferenceLatent"]), 2)
        self.assertTrue(all(i["latent"][0] == encoded for _, i in k["ReferenceLatent"]))
        texts = [i["text"] for _, i in k["CLIPTextEncode"]]
        self.assertTrue(texts[0].startswith(stagelab.PANO_TRIGGER))
        self.assertEqual(texts[1], stagelab.PANO_NEGATIVE)
        scale = k["ImageScale"][0][1]
        self.assertEqual((scale["width"], scale["height"]), stagelab.PANO_SIZE)

    def test_a_shot_redraws_the_whole_view_with_the_room_first_and_the_cast_after(self):
        settings = stagelab.clean_shot({"view": "view.png", "cast": ["misty1.png", "misty2.png"], "width": 1344, "height": 768,
                                        "who": "Misty Craven", "action": "she sits in the left pilot seat"})
        g = stagelab.build_shot(settings, seed=2)
        k = by_kind(g)
        self.assertTrue(linked(g))
        self.assertEqual([i["image"] for _, i in k["LoadImage"]], ["view.png", "misty1.png", "misty2.png"])
        self.assertEqual(len(k["ReferenceLatent"]), 3)
        self.assertNotIn("ImageCompositeMasked", k)            # nothing is pasted back
        self.assertEqual(k["KSampler"][0][1]["latent_image"][0], k["EmptyFlux2LatentImage"][0][0])
        prompt = k["CLIPTextEncode"][0][1]["text"]
        for ref in ("<ref_image_0>", "<ref_image_1>", "<ref_image_2>"):
            self.assertIn(ref, prompt)
        self.assertNotIn("<ref_image_3>", prompt)
        self.assertIn("Misty Craven", prompt)


class Checks(unittest.TestCase):
    def test_bad_requests_are_refused_in_plain_words(self):
        with self.assertRaises(ValueError):
            stagelab.clean_hero({"place": "  "})
        with self.assertRaises(ValueError):
            stagelab.clean_pano({"hero": "hero.png", "fov": 200})
        with self.assertRaises(ValueError):
            stagelab.clean_pano({"hero": "../secret.png"})
        with self.assertRaises(ValueError):
            stagelab.clean_shot({"view": "v.png", "cast": [], "action": "x", "width": 1344, "height": 768})
        with self.assertRaises(ValueError):
            stagelab.clean_shot({"view": "v.png", "cast": ["a.png"] * 4, "action": "x", "width": 1344, "height": 768})
        with self.assertRaises(ValueError):
            stagelab.clean_view({"pano": "p.png", "yaw": 0, "pitch": 120, "fov": 70})

    def test_the_panorama_control_picture_must_be_the_panorama_size(self):
        with self.assertRaises(ValueError):
            app.data_png(data_url(png(1024, 512)), "panorama control picture", tuple(stagelab.PANO_SIZE))
        app.data_png(data_url(png(*stagelab.PANO_SIZE)), "panorama control picture", tuple(stagelab.PANO_SIZE))

    def test_readiness_names_what_is_missing(self):
        ready = stagelab.readiness(FILES, ["flux2", "flux3"])
        self.assertTrue(all(r["ready"] for r in ready.values()))
        less = {**FILES, "loras": []}
        ready = stagelab.readiness(less, ["flux2", "flux3"])
        self.assertFalse(ready["pano"]["ready"])
        self.assertIn("flux-2-klein-9B-360-erp-outpaint-lora_V1.safetensors", ready["pano"]["why"])
        self.assertTrue(ready["shot"]["ready"])
        self.assertFalse(stagelab.readiness(FILES, ["flux2"])["hero"]["ready"])

    def test_every_file_the_graphs_need_can_be_downloaded(self):
        listed = {m.get("file") for m in models.CATALOG}
        for name in list(stagelab.KLEIN9.values()) + list(stagelab.KLEIN3.values()):
            self.assertIn(name, listed)


if __name__ == "__main__":
    unittest.main()
