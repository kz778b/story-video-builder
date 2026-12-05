from pathlib import Path

import overlay


def test_font_detection_prefers_myanmar_font(monkeypatch, tmp_path):
    font = tmp_path / "NotoSansMyanmar-Regular.ttf"
    font.write_bytes(b"font")
    monkeypatch.setattr(overlay, "find_myanmar_font", lambda: font)
    class FakeFont:
        class Layout:
            RAQM = 1
        @staticmethod
        def truetype(*args, **kwargs):
            return object()
    class FakeImage:
        Font = FakeFont
    monkeypatch.setitem(__import__("sys").modules, "PIL", FakeImage)
    assert overlay.find_myanmar_font() == font


def test_overlay_returns_frame_when_unavailable(monkeypatch):
    frame = object()
    monkeypatch.setattr(overlay, "detect_overlay_method", lambda: {"reliable": False, "method": "none", "font": ""})
    assert overlay.render_overlay(frame, "မြန်မာစာ") is frame
