"""Video Editing: tools that work on a finished clip. No ComfyUI is needed; its replies are stood in for."""
import os
import tempfile
import unittest

_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault("DATA_DIR", _TMP.name)             # must be set before the app is imported

import app            # noqa: E402
import editing        # noqa: E402


def linked(graph):
    return all(v[0] in graph for n in graph.values() for v in n["inputs"].values() if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str))


class Upscale(unittest.TestCase):
    def test_the_graph_carries_sound_and_frame_rate_across(self):
        g = editing.build_upscale("clip.mp4", {"width": 1872, "height": 1080, "model": "RealESRGAN_x2plus.pth"}, prefix="storyboard/p/x_edit")
        self.assertTrue(linked(g))
        by = {n["class_type"]: n["inputs"] for n in g.values()}
        self.assertEqual(by["LoadVideo"]["file"], "clip.mp4")
        parts = next(k for k, n in g.items() if n["class_type"] == "GetVideoComponents")
        self.assertEqual((by["CreateVideo"]["audio"], by["CreateVideo"]["fps"]), ([parts, 1], [parts, 2]))
        self.assertEqual(by["ImageUpscaleWithModel"]["image"], [parts, 0])
        self.assertEqual((by["ImageScale"]["width"], by["ImageScale"]["height"], by["ImageScale"]["crop"]), (1872, 1080, "disabled"))
        self.assertEqual(by["SaveVideo"]["filename_prefix"], "storyboard/p/x_edit")

    def test_without_a_model_it_is_a_plain_resize(self):
        g = editing.build_upscale("clip.mp4", {"width": 1280, "height": 720, "model": ""})
        kinds = {n["class_type"] for n in g.values()}
        self.assertTrue(linked(g))
        self.assertFalse({"UpscaleModelLoader", "ImageUpscaleWithModel"} & kinds)
        self.assertIn("(resize)", editing.label({"width": 1280, "height": 720, "model": ""}))

    def test_sizes_keep_the_clips_shape_and_stay_even(self):
        self.assertEqual(editing.fit(832, 480, 1080), (1872, 1080))
        self.assertEqual(editing.fit(1344, 768, 1440), (2520, 1440))
        self.assertEqual(editing.fit(480, 832, 2160), (1246, 2160))
        with self.assertRaises(ValueError):
            editing.fit(0, 0, 1080)

    def test_only_sensible_requests_are_taken(self):
        ok = editing.clean_upscale({"width": 1872, "height": 1080, "model": "a.pth"}, ["a.pth"])
        self.assertEqual(ok, {"width": 1872, "height": 1080, "model": "a.pth"})
        for bad in ({"width": 1873, "height": 1080}, {"width": 99999, "height": 1080}, {"height": 1080}, {"width": 1872, "height": 1080, "model": "../x"}):
            with self.assertRaises(ValueError):
                editing.clean_upscale(bad, ["a.pth"])
        self.assertEqual(editing.memory_needed(124, 1920, 1080), 124 * 1920 * 1080 * 12)


class StartingAnEdit(unittest.TestCase):
    def setUp(self):
        self.real = (app.comfy_json, app.import_output)
        self.sent = []
        app.import_output = lambda file, name: name

        def comfy(path, payload=None, timeout=30):
            if path.startswith("/models/upscale_models"):
                return ["RealESRGAN_x2plus.pth"]
            self.sent.append(payload)
            return {"prompt_id": "job1"}
        app.comfy_json = comfy
        p = app.empty_project("Edit")
        p["segments"] = [{"id": "s1", "name": "Intro", "start": 0, "end": 6, "type": "story", "chosen": "r1", "results": [
            {"id": "r1", "status": "done", "engine": "MiniMax H3", "seed": 5, "last_image": "last.png",
             "files": [{"filename": "clip.mp4", "subfolder": "storyboard", "type": "output"}]},
            {"id": "r2", "status": "running", "engine": "story"}]}]
        self.pid = app.save_project(app.normalize(p))["id"]

    def tearDown(self):
        app.comfy_json, app.import_output = self.real

    def ask(self, **more):
        return app.edit_start(self.pid, {"tool": "upscale", "segment_id": "s1", "result_id": "r1", "width": 1872, "height": 1080,
                                         "model": "RealESRGAN_x2plus.pth", **more})

    def test_the_new_clip_is_filed_beside_its_source_and_the_source_is_untouched(self):
        seg = self.ask()["segments"][0]
        made = seg["results"][-1]
        self.assertEqual(len(seg["results"]), 3)
        self.assertEqual(seg["results"][0]["files"][0]["filename"], "clip.mp4")
        self.assertEqual(seg["chosen"], "r1")                                    # nothing is picked for the user
        self.assertEqual((made["status"], made["prompt_id"], made["edit"]["from"]), ("queued", "job1", "r1"))
        self.assertTrue(made["engine"].startswith("MiniMax H3"))                 # so it is still marked internal only
        self.assertIn("upscaled to 1872 x 1080", made["engine"])
        self.assertEqual(made["last_image"], "last.png")
        self.assertEqual(self.sent[0]["prompt"]["1"]["inputs"]["file"], f"edit_{self.pid}_r1.mp4")

    def test_an_unfinished_clip_an_unknown_tool_or_an_unknown_model_is_refused(self):
        for more in ({"result_id": "r2"}, {"result_id": "nope"}, {"tool": "explode"}, {"model": "other.pth"}):
            with self.assertRaises(ValueError):
                self.ask(**more)
        self.assertEqual(self.sent, [])

    def test_the_tab_is_told_what_it_can_offer(self):
        info = app.edit_info()
        self.assertEqual([t["id"] for t in info["tools"]], ["upscale"])
        self.assertEqual(info["upscale_models"], ["RealESRGAN_x2plus.pth"])
        self.assertEqual(tuple(info["heights"]), (720, 1080, 1440, 2160))


if __name__ == "__main__":
    unittest.main()
