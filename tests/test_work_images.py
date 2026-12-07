import io
import threading

import pytest
from PIL import Image
from plugins import cerry_images


@pytest.fixture
def api(tmp_path):
    class App:
        def send(self):
            pass

    cerry_images.install({"App": App, "DATA_DIR": tmp_path})
    return App._im_api


def picture():
    buffer = io.BytesIO()
    Image.new("RGBA", (4, 4), "red").save(buffer, "PNG")
    return buffer.getvalue(), "image/png", "", "sample-model"


def test_image_format_and_shared_quota(tmp_path, api, monkeypatch):
    monkeypatch.setattr(cerry_images, "make_picture", lambda *args: picture())
    api["cfg"]["daily_limit"] = 1
    generate = api["generate"]
    options = dict(local_only=False, provider="cloudflare", token=threading.Event())
    path = tmp_path / "output" / "drawing.jpg"
    result = generate(path, "a red square", **options)
    assert result == {"saved": str(path), "model": "sample-model", "provider": "cloudflare"}
    with Image.open(path) as output:
        assert output.format == "JPEG"
    assert api["usage"].count() == 1
    with pytest.raises(FileExistsError):
        generate(path, "another", **options)
    with pytest.raises(cerry_images.ImageError, match="limit"):
        generate(tmp_path / "other.png", "another", **options)


def test_image_respects_provider_and_cancellation(tmp_path, api, monkeypatch):
    token = threading.Event()
    path = tmp_path / "picture.png"
    def cancel(*args):
        token.set()
        return picture()
    monkeypatch.setattr(cerry_images, "make_picture", cancel)
    generate = api["generate"]
    with pytest.raises(cerry_images.ImageError, match="online"):
        generate(path, "scene", local_only=True, provider="cloudflare", token=token)
    with pytest.raises(cerry_images.ImageError, match="provider changed"):
        generate(path, "scene", local_only=False, provider="gemini", token=token)
    assert not token.is_set()
    with pytest.raises(cerry_images.ImageError, match="stopped"):
        generate(path, "scene", local_only=False, provider="cloudflare", token=token)
    assert not path.exists()
    assert api["usage"].count() == 1


def test_image_preserves_competing_write(tmp_path, api, monkeypatch):
    path = tmp_path / "picture.png"
    def compete(*args):
        path.write_bytes(b"existing file")
        return picture()
    monkeypatch.setattr(cerry_images, "make_picture", compete)
    with pytest.raises(FileExistsError):
        api["generate"](path, "something", local_only=False, provider="cloudflare", token=threading.Event())
    assert path.read_bytes() == b"existing file"
