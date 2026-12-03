"""Image Editor: Remaster, Upscale and Effects. No ComfyUI is needed; its replies are stood in for."""
import base64
import os
import struct
import tempfile
import unittest
import zlib

_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault("DATA_DIR", _TMP.name)             # must be set before the app is imported

import app            # noqa: E402
import imageedit      # noqa: E402
from tests.test_removal import ALL_FILES, by_kind, linked      # noqa: E402


def png(width, height):
    """A real, tiny PNG of the given size (one grey pixel row repeated)."""
    raw = b"".join(b"\x00" + b"\x80" * width for _ in range(height))
    chunk = lambda kind, data: struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    return imageedit.PNG + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def data_url(data):
    return "data:image/png;base64," + base64.b64encode(data).decode()


class Remaster(unittest.TestCase):
    def settings(self, **more):
        ask = {"image": "photo.png", "model": "flux3_klein", "painted": True, "subject": False, "feather": 8,
               "prompt": "a rainy landing pad at night", "keep": "the pilot", "width": 1248, "height": 720, **more}
        return imageedit.clean_remaster(ask, {"flux3_klein", "flux2_dev"})

    def test_the_kept_areas_are_pasted_back_from_the_original_over_the_new_picture(self):
        g = imageedit.build_remaster(self.settings(), "keep.png", seed=4)
        k = by_kind(g)
        self.assertTrue(linked(g))
        loads = [i["image"] for _, i in k["LoadImage"]]
        self.assertEqual(loads, ["photo.png", "keep.png"])
        picture = k["LoadImage"][0][0]
        paste = k["ImageCompositeMasked"][0][1]
        self.assertEqual(paste["source"], [picture, 0])                              # the original goes on top, through the keep mask
        self.assertEqual(paste["mask"], [k["ImageToMask"][-1][0], 0])              # softened
        self.assertEqual(k["ReferenceLatent"][0][1]["latent"], [k["VAEEncode"][0][0], 0])
        self.assertEqual(k["KSampler"][0][1]["latent_image"], [k["EmptyFlux2LatentImage"][0][0], 0])
        text = k["CLIPTextEncode"][0][1]["text"]
        self.assertIn("a rainy landing pad at night", text)
        self.assertIn("the pilot stays exactly", text)
        self.assertNotIn("RemoveBackground", k)

    def test_the_subject_can_be_kept_too_and_both_masks_are_joined(self):
        k = by_kind(imageedit.build_remaster(self.settings(subject=True), "keep.png"))
        self.assertEqual(k["MaskComposite"][0][1]["operation"], "or")
        self.assertIn("RemoveBackground", k)
        only = by_kind(imageedit.build_remaster(self.settings(subject=True, painted=False)))
        self.assertNotIn("MaskComposite", only)
        self.assertEqual([i["image"] for _, i in only["LoadImage"]], ["photo.png"])

    def test_no_softening_means_a_hard_cut(self):
        k = by_kind(imageedit.build_remaster(self.settings(feather=0), "keep.png"))
        self.assertNotIn("ImageBlur", k)

    def test_only_sensible_requests_are_taken(self):
        for bad in ({"painted": False}, {"prompt": " "}, {"model": "nope"}, {"feather": 99}, {"image": "../x.png"}, {"width": None}):
            with self.assertRaises(ValueError, msg=bad):
                self.settings(**bad)
        with self.assertRaises(ValueError):
            imageedit.clean_remaster({"image": "photo.png", "model": "flux3_klein", "painted": True, "prompt": "x", "width": 10, "height": 10}, set())


class Change(unittest.TestCase):
    """Remaster with the painted area as the part to change: describe what goes there, or say what to remove."""
    def settings(self, **more):
        ask = {"image": "photo.png", "model": "flux3_klein", "paint": "change", "intent": "remove", "painted": True, "subject": True,
               "box": [100, 600, 900, 800], "feather": 8, "prompt": "the background actor", "width": 1248, "height": 720, **more}
        return imageedit.clean_remaster(ask, {"flux3_klein", "flux2_dev"})

    def test_klein_is_told_where_with_a_bounding_box_and_only_the_painting_is_replaced(self):
        s = self.settings()
        self.assertFalse(s["subject"])                                              # keeping the subject does not apply here
        g = imageedit.build_remaster(s, "paint.png", seed=4)
        k = by_kind(g)
        self.assertTrue(linked(g))
        picture = k["LoadImage"][0][0]
        paste = k["ImageCompositeMasked"][0][1]
        self.assertEqual(paste["destination"], [picture, 0])                        # the original underneath ...
        self.assertEqual(paste["source"], [k["ImageScale"][-1][0], 0])              # ... the model's picture on top, only where painted
        self.assertEqual(k["GrowMask"][0][1]["mask"], [k["ImageToMask"][0][0], 0])
        self.assertNotIn("RemoveBackground", k)
        text = k["CLIPTextEncode"][0][1]["text"]
        self.assertIn("the background actor in <obj_1> removed completely", text)
        self.assertTrue(text.endswith('[{"id": "obj_1", "bbox": [100, 600, 900, 800], "desc": "where the background actor was: only background now"}]'))
        self.assertEqual(k["KSampler"][0][1]["latent_image"], [k["EmptyFlux2LatentImage"][0][0], 0])

    def test_describing_what_goes_there(self):
        text = by_kind(imageedit.build_remaster(self.settings(intent="describe", prompt="a stack of cargo crates"), "paint.png"))["CLIPTextEncode"][0][1]["text"]
        self.assertIn("<obj_1> showing a stack of cargo crates", text)
        self.assertIn('"desc": "a stack of cargo crates"', text)

    def test_flux2_repaints_only_inside_the_painting(self):
        k = by_kind(imageedit.build_remaster(self.settings(model="flux2_dev"), "paint.png"))
        self.assertIn("SetLatentNoiseMask", k)
        self.assertNotIn("obj_1", k["CLIPTextEncode"][0][1]["text"])

    def test_a_hard_cut_uses_the_painting_as_it_is(self):
        k = by_kind(imageedit.build_remaster(self.settings(feather=0), "paint.png"))
        self.assertNotIn("ImageBlur", k)
        self.assertEqual(k["ImageCompositeMasked"][0][1]["mask"], [k["ImageToMask"][0][0], 0])

    def test_change_needs_a_painting_a_box_and_words(self):
        for bad in ({"painted": False}, {"box": None}, {"box": [500, 500, 500, 600]}, {"prompt": ""}, {"intent": "explode"}, {"paint": "melt"}):
            with self.assertRaises(ValueError, msg=bad):
                self.settings(**bad)
        self.assertEqual(self.settings(box=[-5, 0, 2000, 1000.4])["box"], [0, 0, 1000, 1000])
        self.assertTrue(imageedit.label("remaster", self.settings(), "Pic").startswith("Removed the background actor"))


class Upscale(unittest.TestCase):
    def test_a_model_redraws_and_the_result_is_sized_exactly(self):
        s = imageedit.clean_upscale({"image": "photo.png", "factor": 2, "model": "RealESRGAN_x4plus.safetensors", "width": 1248, "height": 720},
                                    ["RealESRGAN_x4plus.safetensors"])
        self.assertEqual((s["width"], s["height"]), (2496, 1440))
        k = by_kind(imageedit.build_upscale(s))
        self.assertEqual(k["UpscaleModelLoader"][0][1]["model_name"], "RealESRGAN_x4plus.safetensors")
        self.assertEqual(k["ImageScale"][0][1]["image"], [k["ImageUpscaleWithModel"][0][0], 0])
        self.assertEqual((k["ImageScale"][0][1]["width"], k["ImageScale"][0][1]["height"]), (2496, 1440))

    def test_without_a_model_it_is_a_plain_resize(self):
        s = imageedit.clean_upscale({"image": "photo.png", "factor": 1.5, "model": "", "width": 1000, "height": 600}, [])
        k = by_kind(imageedit.build_upscale(s))
        self.assertNotIn("UpscaleModelLoader", k)
        self.assertEqual((s["width"], s["height"]), (1500, 900))
        self.assertIn("(resize)", imageedit.label("upscale", s, "Pic"))

    def test_too_large_unknown_sizes_and_unknown_models_are_refused(self):
        for bad in ({"factor": 4, "width": 4000, "height": 2000}, {"factor": 5}, {"model": "other.pth"}, {"width": None}):
            ask = {"image": "photo.png", "factor": 2, "model": "", "width": 1000, "height": 600, **bad}
            with self.assertRaises(ValueError, msg=bad):
                imageedit.clean_upscale(ask, [])


class Pngs(unittest.TestCase):
    def test_a_png_is_checked_for_what_it_is_and_its_size(self):
        self.assertEqual(imageedit.check_png(png(40, 30), "mask", (40, 30)), (40, 30))
        for bad, size in ((b"not a png", None), (png(40, 30), (41, 30)), (png(9000, 1), None)):
            with self.assertRaises(ValueError):
                imageedit.check_png(bad, "mask", size)


class Starting(unittest.TestCase):
    def setUp(self):
        self.real = (app.comfy_json, app.assist.unload, app.comfy_upload)
        self.sent, self.uploaded = [], []
        app.assist.unload = lambda: None
        app.comfy_upload = lambda name, data: self.uploaded.append((name, data)) or name

        def comfy(path, payload=None, timeout=30):
            if path.startswith("/models/upscale_models"):
                return ["RealESRGAN_x4plus.safetensors"]
            if path.startswith("/models/"):
                return ALL_FILES.get(path.split("/")[-1], [])
            if path == "/object_info/CLIPLoader":
                return {"CLIPLoader": {"input": {"required": {"type": [["flux2", "flux3"]]}}}}
            if path == "/object_info/RemoveBackground":
                return {"RemoveBackground": {}}
            self.sent.append(payload)
            return {"prompt_id": "job1"}
        app.comfy_json = comfy
        self.pid = app.save_project(app.normalize(app.empty_project("Image Editor")))["id"]

    def tearDown(self):
        app.comfy_json, app.assist.unload, app.comfy_upload = self.real

    def test_the_tab_is_told_its_tools_and_what_each_can_run(self):
        info = app.image_info()
        self.assertEqual([t["id"] for t in info["tools"]], ["removal", "remaster", "upscale", "effects"])
        self.assertEqual(info["upscale_models"], ["RealESRGAN_x4plus.safetensors"])
        self.assertTrue(info["removal"]["birefnet"]["ready"])

    def test_a_remaster_uploads_the_painted_mask_and_queues_one_job(self):
        job = app.image_remaster(self.pid, {"image": "photo.png", "label": "Pilot", "model": "flux3_klein", "painted": True,
                                            "mask": data_url(png(64, 48)), "prompt": "a new hangar", "width": 64, "height": 48})["job"]
        self.assertEqual((job["kind"], job["label"], job["steps"]), ("remaster", "Remastered · Pilot", 16))
        self.assertEqual(len(self.uploaded), 1)
        self.assertTrue(self.uploaded[0][0].endswith("_keep.png"))
        loads = [n["inputs"]["image"] for n in self.sent[0]["prompt"].values() if n["class_type"] == "LoadImage"]
        self.assertEqual(loads, ["photo.png", self.uploaded[0][0]])

    def test_a_mask_of_the_wrong_size_is_refused_before_anything_is_sent(self):
        with self.assertRaises(ValueError):
            app.image_remaster(self.pid, {"image": "photo.png", "model": "flux3_klein", "painted": True, "mask": data_url(png(10, 10)),
                                          "prompt": "x", "width": 64, "height": 48})
        self.assertEqual((self.sent, self.uploaded), ([], []))

    def test_an_upscale_is_queued_with_its_size(self):
        job = app.image_upscale(self.pid, {"image": "photo.png", "label": "Pilot", "factor": 2, "model": "RealESRGAN_x4plus.safetensors",
                                           "width": 640, "height": 360})["job"]
        self.assertEqual((job["kind"], job["upscale"]["width"], job["steps"]), ("upscale", 1280, None))

    def test_a_picture_with_effects_is_filed_as_a_result(self):
        out = app.image_save(self.pid, {"image": data_url(png(64, 48)), "label": "Pilot", "source": "photo.png", "layer": True,
                                        "names": ["Light glare", "Frame"]})
        entry = out["entry"]
        self.assertEqual((entry["kind"], entry["label"], entry["effects"]["layer"]), ("effects", "Effect layer · Pilot", True))
        self.assertTrue(self.uploaded[0][0].endswith("_layer.png"))
        self.assertEqual(app.load_project(self.pid)["generated"][-1]["id"], entry["id"])
        with self.assertRaises(ValueError):
            app.image_save(self.pid, {"image": "data:image/png;base64,bm90IGEgcG5n"})


if __name__ == "__main__":
    unittest.main()
