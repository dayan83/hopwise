"""Local owner-supplied branding, without provider access or image modification."""

from pathlib import Path
import socket
from unittest.mock import Mock

import httpx
import httpx2
from PIL import Image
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


@pytest.mark.parametrize("size", [64, 128, 512])
def test_supplied_png_assets_are_bundled_at_their_original_sizes(size):
    with Image.open(ASSETS / f"hopwise_icon_{size}.png") as image:
        assert image.format == "PNG" and image.size == (size, size)
        # The train/speech-bubble centre has its own opaque background. Its
        # colours do not depend on the surrounding light or dark page theme.
        alpha = image.convert("RGBA").getchannel("A")
        assert alpha.crop((size // 4, size // 4, 3 * size // 4, 3 * size // 4)).getextrema() == (255, 255)


def test_header_uses_local_favicon_and_small_accessible_icon_without_extra_widgets(monkeypatch):
    config = Mock(wraps=st.set_page_config)
    images = Mock(wraps=st.image)
    monkeypatch.setattr(st, "set_page_config", config)
    monkeypatch.setattr(st, "image", images)
    application = AppTest.from_file(str(ROOT / "streamlit_app.py"), default_timeout=10).run()
    assert not application.exception
    config.assert_called_once_with(page_title="Hopwise", page_icon=str(ASSETS / "hopwise_icon_64.png"))
    images.assert_called_once_with(str(ASSETS / "hopwise_icon_128.png"), width=48,
        alt="Hopwise train and conversation icon")
    image, = application.get("image")
    assert image.proto.imgs[0].alt == "Hopwise train and conversation icon"
    assert "://" not in image.proto.imgs[0].url
    assert application.title[0].value == "Hopwise" and len(application.chat_input) == 1
    assert application.session_state["chat_messages"] == []


@pytest.mark.parametrize("available", [(), (64,), (128,)])
def test_missing_optional_icons_preserve_title_and_input_without_network_fallback(monkeypatch, tmp_path, available):
    import streamlit_app

    for size in available:
        (tmp_path / f"hopwise_icon_{size}.png").write_bytes((ASSETS / f"hopwise_icon_{size}.png").read_bytes())
    monkeypatch.setattr(streamlit_app, "ASSETS_DIR", tmp_path)
    monkeypatch.setattr(streamlit_app, "validate_startup", lambda: None)
    config = Mock(wraps=st.set_page_config)
    monkeypatch.setattr(st, "set_page_config", config)
    application = AppTest.from_string("from streamlit_app import main\nmain()", default_timeout=10).run()
    assert not application.exception and len(application.chat_input) == 1
    assert application.title[0].value == "Hopwise"
    expected_icon = str(tmp_path / "hopwise_icon_64.png") if 64 in available else None
    config.assert_called_once_with(page_title="Hopwise", page_icon=expected_icon)
    assert len(application.get("image")) == (1 if 128 in available else 0)


def test_icons_resolve_relative_to_entrypoint_when_working_directory_changes(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    config = Mock(wraps=st.set_page_config)
    monkeypatch.setattr(st, "set_page_config", config)
    application = AppTest.from_file(str(ROOT / "streamlit_app.py"), default_timeout=10).run()
    assert not application.exception and len(application.get("image")) == 1
    config.assert_called_once_with(page_title="Hopwise", page_icon=str(ASSETS / "hopwise_icon_64.png"))
