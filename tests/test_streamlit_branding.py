"""Approved local artwork, portable paths and native responsive rendering."""

from pathlib import Path
from hashlib import sha256
import socket
from unittest.mock import Mock

import httpx
import httpx2
from PIL import Image, ImageChops
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

import agent
import app_safety


ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Branding must never construct provider clients or use the network")
    monkeypatch.setattr(agent, "OpenAI", forbidden)
    monkeypatch.setattr(agent, "answer_question_from_env", forbidden)
    monkeypatch.setattr(app_safety, "validate_startup", lambda: None)
    monkeypatch.setattr(agent, "load_dotenv", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


@pytest.mark.parametrize("name,size,digest", [
    ("Hopwise Transit H Icon.png", (1254, 1254), "4e757592fda127dc36cd0823f453a50e58263ea8782feb81bc73017191b6609a"),
    ("hopwise_banner.png", (2172, 724), "014568a389cb408285d6f3a2ad25e92ed4c2e9ca64469cacf4ed1a4a2df8c417"),
])
def test_approved_originals_are_preserved_exactly(name, size, digest):
    path = ASSETS / name
    assert sha256(path.read_bytes()).hexdigest() == digest
    with Image.open(path) as image:
        assert image.format == "PNG" and image.size == size
        assert image.mode == "RGB"  # Original backgrounds are opaque, not transparent.


@pytest.mark.parametrize("name,size", [("hopwise_favicon_16.png", (16, 16)),
    ("hopwise_favicon_32.png", (32, 32)), ("hopwise_header.png", (2040, 545))])
def test_optimized_assets_are_valid_pngs_with_preserved_opacity(name, size):
    with Image.open(ASSETS / name) as image:
        assert image.format == "PNG" and image.size == size
        assert image.convert("RGBA").getchannel("A").getextrema() == (255, 255)
    assert (ASSETS / name).stat().st_size < (ASSETS / ("hopwise_banner.png" if "header" in name else "Hopwise Transit H Icon.png")).stat().st_size


def test_header_is_a_lossless_crop_of_the_complete_approved_design():
    with Image.open(ASSETS / "hopwise_banner.png") as original, Image.open(ASSETS / "hopwise_header.png") as header:
        # Crop retains the train, divider, wordmark, slogan and green underline.
        assert ImageChops.difference(original.crop((59, 76, 2099, 621)).convert("RGB"), header.convert("RGB")).getbbox() is None
        assert header.width / header.height == pytest.approx(2040 / 545)


@pytest.mark.parametrize("size", [16, 32])
def test_small_favicons_retain_blue_white_and_green_artwork_without_large_margins(size):
    path = ASSETS / f"hopwise_favicon_{size}.png"
    with Image.open(path) as image:
        rgb = image.convert("RGB")
        pixels = [rgb.getpixel((x, y)) for y in range(size) for x in range(size)]
        assert sum(b > r + 40 for r, g, b in pixels) > len(pixels) * 0.4
        assert any(g > r + 20 and g > b + 20 for r, g, b in pixels)
        assert any(min(r, g, b) > 230 for r, g, b in pixels)
    assert path.stat().st_size < 4096


def test_header_uses_only_the_responsive_banner_and_new_local_favicon(monkeypatch):
    from streamlit_app import BRANDING_ALT
    config = Mock(wraps=st.set_page_config)
    images = Mock(wraps=st.image)
    monkeypatch.setattr(st, "set_page_config", config)
    monkeypatch.setattr(st, "image", images)
    application = AppTest.from_file(str(ROOT / "streamlit_app.py"), default_timeout=10).run()
    assert not application.exception
    config.assert_called_once_with(page_title="Hopwise", page_icon=str(ASSETS / "hopwise_favicon_32.png"), initial_sidebar_state="collapsed")
    images.assert_called_once_with(str(ASSETS / "hopwise_header.png"), width="stretch", alt=BRANDING_ALT)
    image, = application.get("image")
    assert image.proto.imgs[0].alt == BRANDING_ALT
    assert "://" not in image.proto.imgs[0].url
    assert not application.title and not application.subheader and len(application.chat_input) == 1
    assert "Your guide to trains in Melbourne" in image.proto.imgs[0].alt
    assert "Ask about upcoming trains, destinations and disruptions." not in [item.value for item in application.markdown]
    assert application.session_state["chat_messages"] == []


@pytest.mark.parametrize("available", [(), ("hopwise_header.png",), ("hopwise_favicon_32.png",),
    ("hopwise_banner.png", "Hopwise Transit H Icon.png"),
    ("hopwise_header.png", "hopwise_banner.png", "hopwise_favicon_32.png", "Hopwise Transit H Icon.png")])
def test_missing_derivatives_use_originals_or_plain_text_without_network(monkeypatch, tmp_path, available):
    import streamlit_app

    for name in available:
        (tmp_path / name).write_bytes((ASSETS / name).read_bytes())
    monkeypatch.setattr(streamlit_app, "ASSETS_DIR", tmp_path)
    monkeypatch.setattr(streamlit_app, "validate_startup", lambda: None)
    config = Mock(wraps=st.set_page_config)
    images = Mock(wraps=st.image)
    monkeypatch.setattr(st, "set_page_config", config)
    monkeypatch.setattr(st, "image", images)
    application = AppTest.from_string("from streamlit_app import main\nmain()", default_timeout=10).run()
    assert not application.exception and len(application.chat_input) == 1
    icon_name = next((name for name in ("hopwise_favicon_32.png", "Hopwise Transit H Icon.png") if name in available), None)
    banner_name = next((name for name in ("hopwise_header.png", "hopwise_banner.png") if name in available), None)
    expected_icon = str(tmp_path / icon_name) if icon_name else None
    config.assert_called_once_with(page_title="Hopwise", page_icon=expected_icon, initial_sidebar_state="collapsed")
    if banner_name:
        images.assert_called_once_with(str(tmp_path / banner_name), width="stretch", alt=streamlit_app.BRANDING_ALT)
        assert len(application.get("image")) == 1 and not application.title and not application.subheader
    else:
        images.assert_not_called()
        assert application.title[0].value == "Hopwise"
        assert "Your guide to trains in Melbourne" in [item.value for item in application.markdown]


def test_branding_paths_resolve_from_entrypoint_independently_of_working_directory(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    config = Mock(wraps=st.set_page_config)
    monkeypatch.setattr(st, "set_page_config", config)
    application = AppTest.from_file(str(ROOT / "streamlit_app.py"), default_timeout=10).run()
    assert not application.exception and len(application.get("image")) == 1
    config.assert_called_once_with(page_title="Hopwise", page_icon=str(ASSETS / "hopwise_favicon_32.png"), initial_sidebar_state="collapsed")


def test_branding_rerenders_without_duplicate_images_or_provider_requests():
    application = AppTest.from_file(str(ROOT / "streamlit_app.py"), default_timeout=10).run()
    for _ in range(2):
        application.run()
        assert not application.exception and len(application.get("image")) == 1
        assert len(application.chat_input) == 1 and not application.title and not application.subheader
    application.button(key="new_conversation").click().run()
    assert application.session_state["chat_messages"] == []
    assert len(application.get("image")) == 1 and len(application.chat_input) == 1
