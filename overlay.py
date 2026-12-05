"""Burmese overlay rendering and capability detection."""
from __future__ import annotations
import shutil, subprocess
from pathlib import Path
from typing import Any


def find_myanmar_font() -> Path | None:
    candidates=[Path("C:/Windows/Fonts/NotoSansMyanmar-Regular.ttf"),Path("C:/Windows/Fonts/NotoSansMyanmarUI-Regular.ttf"),Path("/usr/share/fonts/truetype/noto/NotoSansMyanmar-Regular.ttf")]
    for p in candidates:
        if p.exists(): return p
    return None

def detect_overlay_method() -> dict[str, Any]:
    font=find_myanmar_font()
    if font:
        try:
            from PIL import Image, ImageFont
            layout=getattr(ImageFont,"Layout",None)
            if layout and hasattr(layout,"RAQM"):
                ImageFont.truetype(str(font), 28, layout=layout.RAQM)
                return {"method":"pillow-raqm","reliable":True,"font":str(font)}
        except Exception: pass
    ffmpeg=shutil.which("ffmpeg")
    if ffmpeg:
        try:
            result=subprocess.run([ffmpeg,"-hide_banner","-filters"],capture_output=True,text=True,timeout=10)
            if "ass" in result.stdout.lower() or "subtitles" in result.stdout.lower():
                return {"method":"ffmpeg-libass","reliable":True,"font":str(font) if font else ""}
        except Exception: pass
    return {"method":"none","reliable":False,"font":str(font) if font else ""}

def render_overlay(frame: Any, text: str, *, position="bottom-left", config: dict[str,Any]|None=None) -> Any:
    config=config or {}; method=detect_overlay_method()
    if not text or not method["reliable"]: return frame
    from PIL import ImageDraw, ImageFont
    font=ImageFont.truetype(method["font"],int(config.get("size",48)),layout=getattr(ImageFont.Layout,"RAQM",None))
    draw=ImageDraw.Draw(frame); margin=int(config.get("safe_margin",48)); box=draw.textbbox((0,0),text,font=font,stroke_width=2)
    width=box[2]-box[0]; height=box[3]-box[1]
    xy=(margin,frame.height-margin-height) if position=="bottom-left" else ((frame.width-width)//2,(frame.height-height)//2)
    draw.text(xy,text,font=font,fill=config.get("color","white"),stroke_width=int(config.get("outline_width",3)),stroke_fill=config.get("outline_color","black"))
    return frame

def preview_overlay(output_dir: Path, config: dict[str,Any]|None=None) -> dict[str,Any]:
    output_dir.mkdir(parents=True,exist_ok=True); result=detect_overlay_method()
    try:
        from PIL import Image,ImageDraw
        frame=Image.new("RGB",(1280,720),(235,240,244)); d=ImageDraw.Draw(frame); d.line((560,350,620,450),fill=(45,45,45),width=5); d.ellipse((520,250,600,330),outline=(45,45,45),width=5)
        render_overlay(frame,"မြန်မာစာ စမ်းသပ်ချက်",position="bottom-left",config=config).save(output_dir/"overlay_bottom_left.png")
        frame=Image.new("RGB",(1280,720),(235,240,244)); render_overlay(frame,"မြန်မာစာ စမ်းသပ်ချက်",position="center",config=config).save(output_dir/"overlay_center.png")
    except Exception as exc: result["error"]=str(exc)
    return result
