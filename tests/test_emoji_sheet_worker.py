"""Exercise the worker wire format without changing the test runner's limits."""
import importlib.util
from io import BytesIO
import json
import unittest
from unittest.mock import patch

from tgharness.operations import preview_worker


def request(parts, options, lengths=None):
    header = json.dumps([list(map(len, parts)) if lengths is None else lengths, options]).encode() + b"\n"
    source = BytesIO(header + b"".join(parts))
    output = BytesIO()
    result = preview_worker.process(source, output)
    return result, output.getvalue()


def still(color, fmt="WEBP"):
    from PIL import Image
    image = Image.new("RGBA", (32, 32))
    image.paste(color, (2, 2, 10, 6))
    out = BytesIO()
    if fmt == "JPEG":
        image = Image.new("RGB", (12, 12), color)
    image.save(out, fmt, lossless=True)
    return out.getvalue()


@unittest.skipUnless(importlib.util.find_spec("PIL"), "install preview extra")
class EmojiSheet(unittest.TestCase):
    def sheet(self, parts, codecs, expected, count=3):
        from PIL import Image
        result, data = request(parts, ["emoji", codecs, count])
        self.assertFalse(result, "worker rejected the request")
        header, jpeg = data.split(b"\n", 1)
        self.assertEqual(json.loads(header), expected)
        self.assertLessEqual(len(jpeg), 256 * 1024)
        if not jpeg:
            return None
        with Image.open(BytesIO(jpeg)) as image:
            self.assertEqual(image.format, "JPEG")
            return image.convert("RGB")

    def test_numbered_grid_enlarges_transparent_icons_without_stretching(self):
        parts = [still("white"), b"", still("black"), still("red", "JPEG")]
        image = self.sheet(parts, ["still", "missing", "still", "still"], [[], "NO_PREVIEW", [], []])
        self.assertEqual(image.size, (288, 320))
        for x, y in ((0, 0), (144, 0), (0, 160), (144, 160)):
            label = image.crop((x, y, x + 32, y + 24))
            self.assertGreater(label.convert("L").getextrema()[1], 205)
        for y, value in ((0, 255), (160, 0)):
            for x in (30, 72, 114):
                self.assertAlmostEqual(image.getpixel((x, y + 88))[0], value, delta=15)
            self.assertTrue(all(95 < c < 150 for c in image.getpixel((72, y + 40))))
        self.assertGreater(image.getpixel((216, 248))[0], 220)

    @unittest.skipUnless(importlib.util.find_spec("rlottie_python"), "install frames extra")
    def test_motion_row_preserves_relative_positions_alpha_times_and_item_order(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from e2e.test_frames import sticker
        with TemporaryDirectory() as root:
            sticker(Path(root))
            clip = (Path(root) / "clip").read_bytes()
        parts = [still("blue", "JPEG"), b"corrupt", clip]
        image = self.sheet(parts, ["still", "still", "tgs"], [[], "INVALID_IMAGE", [0, 67, 133]])
        self.assertEqual(image.size, (432, 480))
        self.assertGreater(image.getpixel((72, 88))[2], 220)
        for col, x in enumerate((28, 72, 116)):
            left = col * 144
            r, g, b = image.getpixel((left + x, 408))
            self.assertGreater(r, 215)
            self.assertLess(max(g, b), 40)
            bg = image.getpixel((left + (116 if col == 0 else 28), 408))
            self.assertTrue(all(95 < c < 150 for c in bg))
            label = image.crop((left + 35, 320, left + 140, 344))
            self.assertGreater(label.convert("L").getextrema()[1], 205)

    @unittest.skipUnless(importlib.util.find_spec("rlottie_python"), "install frames extra")
    def test_tgs_offset_is_not_duration(self):
        import gzip
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from e2e.test_frames import sticker
        with TemporaryDirectory() as root:
            sticker(Path(root), fr=60, ip=120, op=299)
            obj = json.loads(gzip.decompress((Path(root) / 'clip').read_bytes()))
        layer = obj['layers'][0]
        layer.update(ip=120, op=299)
        keys = layer['ks']['p']['k']
        keys[0]['t'], keys[1]['t'] = 120, 298

        def clip(end, start=120):
            return gzip.compress(json.dumps(dict(obj, ip=start, op=end)).encode())

        image = self.sheet([clip(299), clip(361), clip(65536, 65530)], ['tgs'] * 3,
                           [[0, 1483, 2967], 'FRAME_LIMIT', 'FRAME_LIMIT'])
        for col, x in enumerate((28, 72, 116)):
            r, g, b = image.getpixel((col * 144 + x, 88))
            self.assertGreater(r, 215)
            self.assertLess(max(g, b), 40)

    def webm(self, edge, frames):
        import av
        try:
            av.Codec("libvpx-vp9", "w")
            av.Codec("libvpx-vp9", "r")
        except av.codec.codec.UnknownCodecError:
            self.skipTest("requires libvpx-vp9")
        out = BytesIO()
        with av.open(out, "w", format="webm") as container:
            stream = container.add_stream("libvpx-vp9", rate=5)
            ctx = stream.codec_context
            ctx.width = ctx.height = edge
            ctx.pix_fmt = "yuva420p"
            ctx.thread_count = 1
            for pts, icon in frames:
                frame = av.VideoFrame(edge, edge, "rgba")
                frame.planes[0].update(icon.tobytes())
                frame.pts = pts
                container.mux(stream.encode(frame))
            container.mux(stream.encode())
        return out.getvalue()

    @unittest.skipUnless(importlib.util.find_spec("av"), "install frames extra")
    def test_webm_uses_real_pts_and_composites_alpha(self):
        from PIL import Image
        icon = Image.new("RGBA", (64, 64))
        icon.paste("white", (4, 4, 24, 24))
        icon.paste("black", (40, 40, 60, 60))
        clip = self.webm(64, [(n, icon) for n in (0, 2, 5)])
        image = self.sheet([clip], ["matroska"], [[0, 400, 1000]], count=6)
        self.assertEqual(image.size, (432, 160))
        for left in (0, 144, 288):
            self.assertTrue(all(c > 220 for c in image.getpixel((left + 35, 50))))
            self.assertTrue(all(95 < c < 150 for c in image.getpixel((left + 72, 88))))
            self.assertTrue(all(c < 30 for c in image.getpixel((left + 110, 126))))

    @unittest.skipUnless(importlib.util.find_spec("av"), "install frames extra")
    def test_noisy_six_by_six_sheet_stays_under_budget(self):
        import random
        from PIL import Image
        frames = [(i, Image.frombytes("1", (128, 128), random.Random(i).randbytes(2048)).convert("RGBA"))
                  for i in range(6)]
        clip = self.webm(128, frames)
        image = self.sheet([clip] * 6, ["matroska"] * 6, [[0, 200, 400, 600, 800, 1000]] * 6, count=6)
        self.assertGreaterEqual(image.width, 576)

    def test_rejects_invalid_requests_before_rendering(self):
        for lengths, codecs, count in (([0] * 7, ["missing"] * 7, 3), ([0], [], 3), ([0], ["mov"], 3),
                                      ([0], ["missing"], 7), ([0], ["missing"], 2.5), ([1], ["missing"], 2),
                                      ([100], ["still"], 3), ([8 * 1024**2 + 1], ["still"], 2)):
            with self.subTest(lengths=lengths, codecs=codecs, count=count):
                self.assertEqual(request([b"x"], ["emoji", codecs, count], lengths), (1, b""))

    def test_padding_does_not_consume_the_resolution_of_tiny_stills(self):
        from PIL import Image
        padded = Image.new("RGBA", (1024, 1024))
        padded.paste("white", (20, 20, 26, 26))
        out = BytesIO()
        padded.save(out, "WEBP", lossless=True)
        image = self.sheet([out.getvalue()], ["still"], [[]])
        for x in (30, 72, 114):
            self.assertGreater(min(image.getpixel((x, 88))), 220)

    def test_no_jpeg_when_every_item_fails(self):
        from PIL import Image
        out = BytesIO()
        Image.new("RGB", (16385, 1)).save(out, "JPEG")
        parts = [out.getvalue(), b"", still("red", "PNG"), b"broken"]
        with patch.dict("sys.modules", {"rlottie_python": None}):
            image = self.sheet(parts, ["still", "missing", "still", "tgs"],
                               ["PIXEL_LIMIT", "NO_PREVIEW", "INVALID_IMAGE", "CODEC_UNAVAILABLE"])
        self.assertIsNone(image)
