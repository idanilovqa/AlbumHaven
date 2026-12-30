"""Owner 2026-12-08: one picture is never in both artboxes, whatever file, size or format holds it.

Every image here is drawn by the test; none is the owner's.
"""

from __future__ import annotations

from io import BytesIO

import pytest
from PIL import Image, ImageDraw

from music_app.services import picture_signature as pictures


def _front(size=1200, *, title_bars=(0.10, 0.80), sticker=False):
    image = Image.new("RGB", (size, size), "#1a1030")
    draw = ImageDraw.Draw(image)
    for offset in range(0, size, size // 25):
        draw.line([(0, offset), (size, size - offset)], fill=(80 + offset * 100 // size, 20, 60), width=size // 120)
    draw.ellipse([size * 0.25, size * 0.2, size * 0.75, size * 0.7], fill="#d4a017", outline="#ffffff", width=size // 80)
    # The "title": white bars, so a different title is a different set of bars.
    left, right = title_bars
    draw.rectangle([size * left, size * 0.80, size * right, size * 0.86], fill="#ffffff")
    if sticker:
        draw.rectangle([size * 0.78, size * 0.03, size * 0.97, size * 0.15], fill="#ffffff")
    return image


def _back(size=1200):
    image = Image.new("RGB", (size, size), "#1a1030")
    draw = ImageDraw.Draw(image)
    for offset in range(0, size, size // 25):
        draw.line([(0, offset), (size, size - offset)], fill=(80 + offset * 100 // size, 20, 60), width=size // 120)
    for row in range(12):  # a track list
        top = size * (0.1 + row * 0.065)
        draw.rectangle([size * 0.12, top, size * (0.5 + (row % 4) * 0.1), top + size * 0.03], fill="#ffffff")
    return image


def _file(tmp_path, name, image, fmt, **options):
    path = tmp_path / name
    image.save(path, fmt, **options)
    return path


def _encoded(image, fmt, **options):
    buffer = BytesIO()
    image.save(buffer, fmt, **options)
    buffer.seek(0)
    return Image.open(buffer)


def _signature(tmp_path, name, image, fmt="PNG", **options):
    signature = pictures.picture_signature(_file(tmp_path, name, image, fmt, **options))
    assert signature, f"{name} has a signature"
    return signature


@pytest.mark.parametrize("name, copy", [
    ("Front.jpg", lambda front: front.resize((1000, 1000), Image.Resampling.LANCZOS), ),
    ("cover.jpg", lambda front: _encoded(front.resize((480, 480), Image.Resampling.LANCZOS), "JPEG", quality=60)),
    ("folder.jpg", lambda front: _encoded(front.resize((300, 300), Image.Resampling.BICUBIC), "JPEG", quality=40)),
    ("small.webp", lambda front: _encoded(front.resize((160, 160), Image.Resampling.LANCZOS), "WEBP", quality=75)),
    ("nearest.png", lambda front: front.resize((200, 200), Image.Resampling.NEAREST)),
    ("odd.png", lambda front: front.resize((601, 600), Image.Resampling.BILINEAR)),
])
def test_another_file_size_or_format_of_a_picture_is_the_same_picture(tmp_path, name, copy):
    front = _front()
    original = _signature(tmp_path, "original.png", front)
    suffix = name.rsplit(".", 1)[1].upper().replace("JPG", "JPEG")

    assert pictures.same_picture(original, _signature(tmp_path, name, copy(front).convert("RGB"), suffix))


@pytest.mark.parametrize("name, other", [
    ("back cover", lambda: _back()),
    ("front with a sticker", lambda: _front(sticker=True)),
    ("front with another title", lambda: _front(title_bars=(0.30, 0.95))),
    ("mirrored front", lambda: _front().transpose(Image.Transpose.FLIP_LEFT_RIGHT)),
    ("front cropped to a banner", lambda: _front().crop((0, 0, 1200, 900))),
])
def test_a_genuinely_different_picture_is_never_the_same_picture(tmp_path, name, other):
    original = _signature(tmp_path, "front.png", _front())

    assert not pictures.same_picture(original, _signature(tmp_path, "other.png", other())), name


def test_flat_pictures_of_different_colors_differ_and_of_one_color_match(tmp_path):
    navy = _signature(tmp_path, "navy.png", Image.new("RGB", (300, 300), "#000080"))
    navy_jpeg = _signature(tmp_path, "navy.jpg", Image.new("RGB", (900, 900), "#000080"), "JPEG", quality=70)
    red = _signature(tmp_path, "red.png", Image.new("RGB", (300, 300), "#ff0000"))

    assert pictures.same_picture(navy, navy_jpeg)
    assert not pictures.same_picture(navy, red)


def test_exif_orientation_and_transparency_are_seen_as_a_browser_shows_them(tmp_path):
    front = _front(600)
    upright = _signature(tmp_path, "upright.png", front)
    exif = Image.Exif()
    exif[0x0112] = 6  # stored turned; shown rotated 90 degrees clockwise
    turned = tmp_path / "turned.jpg"
    front.transpose(Image.Transpose.ROTATE_90).save(turned, "JPEG", quality=92, exif=exif)
    transparent = front.convert("RGBA")
    transparent.putalpha(255)

    assert pictures.same_picture(upright, pictures.picture_signature(turned))
    assert pictures.same_picture(upright, _signature(tmp_path, "alpha.png", transparent))


def test_an_unreadable_image_has_no_signature_and_matches_nothing(tmp_path):
    broken = tmp_path / "broken.jpg"
    broken.write_bytes(b"not an image")
    front = _signature(tmp_path, "front.png", _front(300))

    assert pictures.picture_signature(broken) is None
    assert pictures.picture_signature(tmp_path / "missing.jpg") is None
    assert not pictures.same_picture(front, None)
    assert not pictures.same_picture(front, "garbage")


def test_the_browser_fixture_holds_the_signatures_the_index_stores(tmp_path):
    """tests/components/coverLookupArtboxSamePicture.spec.js compares the browser's signature of a remote preview
    with these stored values; they must be exactly what the inventory stores for each image."""
    import base64
    import json
    from pathlib import Path

    fixture = Path(__file__).resolve().parents[1] / "fixtures" / "picture-signature" / "synthetic-covers.json"
    images = json.loads(fixture.read_text(encoding="utf-8"))["images"]
    for name, image in images.items():
        path = tmp_path / name
        path.write_bytes(base64.b64decode(image["base64"]))
        signature = pictures.picture_signature(path)
        # A PNG decodes to the same pixels everywhere; a JPEG decoder may round differently, never by a picture.
        if name.endswith(".png"):
            assert signature == image["picture_signature"], name
        assert pictures.same_picture(signature, image["picture_signature"]), name

    assert pictures.same_picture(images["front.png"]["picture_signature"], images["front-copy.jpg"]["picture_signature"])
    assert not pictures.same_picture(images["front.png"]["picture_signature"], images["back.png"]["picture_signature"])


def test_a_signature_is_small_text_that_names_the_picture_shape(tmp_path):
    signature = _signature(tmp_path, "wide.png", _front(400).resize((400, 300)))

    version, width, height, pixels = signature.split(":")
    assert (version, width, height) == ("v1", "400", "300")
    assert len(signature) < 1100, "one listed image adds about a kilobyte"


def test_scans_of_one_design_are_told_from_another_design_but_not_called_the_same():
    # Light and dark halves lie alike in the first two; the third is turned, the fourth is one plain colour.
    def signature(cells):
        import base64
        return f"v1:500:500:{base64.b64encode(bytes(value for cell in cells for value in (cell, cell, cell))).decode()}"

    design, darker = signature([200] * 128 + [40] * 128), signature([120] * 128 + [30] * 128)
    turned, plain = signature([40] * 128 + [200] * 128), signature([90] * 256)
    assert pictures.may_be_one_design(design, darker) and not pictures.same_picture(design, darker)
    assert not any(pictures.may_be_one_design(design, other) for other in (turned, plain, None))


def test_a_text_that_calls_itself_a_colour_profile_is_no_profile():
    from PIL import PngImagePlugin

    said = PngImagePlugin.PngInfo()
    said.add_text("icc_profile", "mntrRGB XYZ")
    plain, named = BytesIO(), BytesIO()
    Image.new("RGB", (64, 64), (200, 120, 40)).save(plain, "PNG")
    Image.new("RGB", (64, 64), (200, 120, 40)).save(named, "PNG", pnginfo=said)
    assert pictures.picture_signature(named) == pictures.picture_signature(plain) is not None
