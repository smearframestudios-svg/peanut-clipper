"""Video editor tab: edit a finished Short's own file (works after its stream was deleted).

An edit is a list of parts, each a range of the Short file in seconds, played one after another:
    {"a": 1.2, "b": 9.8, "zoom": {"x": .2, "y": 0, "s": .4} | null, "text": "..."}
zoom is a square-in-shape box (same 9:16 shape as the Short) as fractions of the frame: x/y = top-left corner,
s = its size (s=.5 -> half as wide and half as tall). The part is cropped to it and blown up to full size.
"""
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from .util import load_json, save_json

W, H = 1080, 1920


def _job_file(cfg, job):
    return Path(cfg["paths"]["output_dir"]) / job / "clips.json"


def _find(cfg, job, cid):
    f = _job_file(cfg, job)
    data = load_json(f)
    if not data:
        raise SystemExit("[!] That Short's folder is gone.")
    for c in data["clips"]:
        if c["id"] == cid:
            return f, data, c
    raise SystemExit("[!] That Short is gone.")


def _probe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,width,height,r_frame_rate",
                        "-of", "json", str(path)], capture_output=True, text=True)
    j = json.loads(r.stdout or "{}")
    dur = float((j.get("format") or {}).get("duration") or 0)
    v = next((s for s in j.get("streams", []) if s.get("codec_type") == "video"), {})
    has_audio = any(s.get("codec_type") == "audio" for s in j.get("streams", []))
    try:
        n, d = (v.get("r_frame_rate") or "60/1").split("/")
        fps = round(float(n) / float(d)) or 60
    except (ValueError, ZeroDivisionError):
        fps = 60
    return dur, int(v.get("width") or W), int(v.get("height") or H), fps, has_audio


def default_box(cfg, layout_id=None):
    """Where Peanut usually is in a finished Short, for the Close-up button."""
    from .util import load_layouts
    src = load_layouts()
    lay = next((l for l in src.get("layouts", []) if l.get("id") == layout_id), None) or \
        next((l for l in src.get("layouts", []) if l.get("id") == src.get("default")), None) or {}
    mode = lay.get("mode")
    if mode == "stack" and lay.get("top_height"):
        s = max(0.2, min(1.0, float(lay["top_height"]) / H))
        return {"x": round((1 - s) / 2, 4), "y": 0.0, "s": round(s, 4)}
    if mode == "cutout" and isinstance(lay.get("cut"), dict):
        c = lay["cut"]
        s = max(0.2, min(1.0, float(c.get("h", .45))))
        x = min(max(0.0, float(c.get("x", .5)) - s / 2), 1 - s)
        y = min(max(0.0, float(c.get("y", .9)) - s), 1 - s)
        return {"x": round(x, 4), "y": round(y, 4), "s": round(s, 4)}
    return {"x": 0.25, "y": 0.0, "s": 0.5}


def info(cfg, job, cid):
    f, data, c = _find(cfg, job, cid)
    vf = f.parent / c["file"]
    if not vf.is_file():
        return {"ok": False, "error": "This Short's video file is missing."}
    dur, w, h, fps, _ = _probe(vf)
    src = Path(c.get("source_file") or "")
    return {"ok": True, "job": job, "id": cid, "title": c.get("title", ""), "status": c.get("status"),
            "file": f"/media/{job}/{c['file']}", "poster": f"/media/{job}/{c.get('poster', '')}",
            "duration": round(dur, 3), "width": w, "height": h, "box": default_box(cfg, c.get("layout")),
            "stream": bool(c.get("source_file")) and src.is_file()}


def listing(cfg):
    """Every Short waiting in Review or Approved, newest stream first."""
    out = []
    for f in sorted(Path(cfg["paths"]["output_dir"]).glob("*/clips.json")):
        data = load_json(f) or {}
        for c in data.get("clips", []):
            if c.get("status") not in ("pending", "approved") or c.get("deleted"):
                continue
            out.append({"job": f.parent.name, "id": c["id"], "title": c.get("title", ""), "status": c["status"],
                        "length": c.get("length"), "poster": f"/media/{f.parent.name}/{c.get('poster', '')}",
                        "made": data.get("created") or "", "edited": bool(c.get("short_edited")), "copy": bool(c.get("edited_from")),
                        "stream": bool(c.get("source_file")) and Path(c.get("source_file") or "").is_file()})
    out.sort(key=lambda x: (x["made"], x["job"], x["id"]), reverse=True)
    return out


def _clean_parts(parts, dur):
    out = []
    for p in parts or []:
        a, b = max(0.0, float(p["a"])), min(dur, float(p["b"]))
        if b - a < 0.1:
            continue
        z = p.get("zoom")
        if isinstance(z, dict):
            s = max(0.1, min(1.0, float(z.get("s", .5))))
            z = {"s": s, "x": min(max(0.0, float(z.get("x", 0))), 1 - s), "y": min(max(0.0, float(z.get("y", 0))), 1 - s)}
        else:
            z = None
        out.append({"a": a, "b": b, "zoom": z, "text": str(p.get("text") or "").strip()[:120]})
    return out


def _text_png(text, path, w, h):
    """Big white words with a black edge on a soft dark bar, in the middle-low part of a Short."""
    from PIL import Image, ImageDraw, ImageFont
    size = int(w * 0.085)
    font = ImageFont.truetype(str(Path(__file__).parent / "fonts" / "BarlowCondensed-BlackItalic.ttf"), size)
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    words, lines, line = text.split(), [], ""
    for wd in words:
        t = (line + " " + wd).strip()
        if d.textlength(t, font=font) > w * 0.82 and line:
            lines.append(line)
            line = wd
        else:
            line = t
    lines.append(line)
    lines = lines[:3]
    lh = int(size * 1.08)
    y = int(h * 0.60)
    width = max(d.textlength(x, font=font) for x in lines)
    pad = int(size * 0.35)
    d.rounded_rectangle([(w - width) / 2 - pad, y - pad / 2, (w + width) / 2 + pad, y + lh * len(lines) + pad / 2],
                        int(size * .2), fill=(10, 10, 12, 150))
    for i, x in enumerate(lines):
        d.text((w / 2, y + i * lh), x, font=font, fill=(255, 255, 255, 255), anchor="ma",
               stroke_width=max(3, size // 16), stroke_fill=(0, 0, 0, 255))
    img.save(path)


def _even(v):
    return max(2, int(v) // 2 * 2)


def render(cfg, job, cid, parts, mode="over"):
    from .render import _encoder_args
    f, data, c = _find(cfg, job, cid)
    vf = f.parent / c["file"]
    if not vf.is_file():
        raise SystemExit("[!] This Short's video file is missing.")
    dur, w, h, fps, has_audio = _probe(vf)
    parts = _clean_parts(parts, dur)
    if not parts:
        raise SystemExit("[!] Nothing left to save - keep at least one part.")
    total = sum(p["b"] - p["a"] for p in parts)
    if total < 1:
        raise SystemExit("[!] That's too short - keep at least 1 second.")
    print(f"@@ 5 Editing the Short ({len(parts)} part{'s' if len(parts) != 1 else ''})", flush=True)
    tmp = Path(tempfile.mkdtemp(prefix="shortedit_", dir=str(f.parent)))
    try:
        pieces = []
        for i, p in enumerate(parts):
            out = tmp / f"p{i:03d}.mp4"
            cmd = ["ffmpeg", "-v", "error", "-y", "-ss", f"{p['a']:.3f}", "-t", f"{p['b'] - p['a']:.3f}", "-i", str(vf)]
            n = 1
            if p["text"]:
                png = tmp / f"t{i:03d}.png"
                _text_png(p["text"], png, w, h)
                cmd += ["-loop", "1", "-i", str(png)]
                txt_in = n
                n += 1
            if not has_audio:
                cmd += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
                aud_in = n
            chain = "[0:v]"
            if p["zoom"]:
                z = p["zoom"]
                cw, ch = _even(z["s"] * w), _even(z["s"] * h)
                cx, cy = int(z["x"] * w), int(z["y"] * h)
                chain += f"crop={cw}:{ch}:{min(cx, w - cw)}:{min(cy, h - ch)},scale={w}:{h}:flags=lanczos,"
            chain += f"fps={fps},setsar=1,format=yuv420p"
            if p["text"]:
                fc = f"{chain}[b];[b][{txt_in}:v]overlay=0:0:shortest=1,format=yuv420p[v]"
            else:
                fc = f"{chain}[v]"
            cmd += ["-filter_complex", fc, "-map", "[v]", "-map", "0:a:0" if has_audio else f"{aud_in}:a:0",
                    "-t", f"{p['b'] - p['a']:.3f}"] + _encoder_args(cfg) + \
                ["-pix_fmt", "yuv420p", "-r", str(fps), "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                 "-movflags", "+faststart", str(out)]
            subprocess.run(cmd, check=True)
            pieces.append(out)
            print(f"@@ {int(10 + 75 * (i + 1) / len(parts))} Part {i + 1} of {len(parts)} done", flush=True)
        if mode == "copy":
            new_id = _new_id(data, cid)
            name = f"clip_{new_id}_v1.mp4"
        else:
            new_id = cid
            name = f"clip_{cid}_v{int(c.get('version', 1)) + 1}.mp4"
        joined = tmp / "joined.mp4"
        if len(pieces) == 1:
            shutil.move(str(pieces[0]), joined)
        else:
            lst = tmp / "list.txt"
            lst.write_text("".join(f"file '{x.name}'\n" for x in pieces), encoding="utf-8")
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst.name,
                            "-c", "copy", "-movflags", "+faststart", joined.name], check=True, cwd=str(tmp))
        print("@@ 92 Saving", flush=True)
        final = f.parent / name
        shutil.move(str(joined), final)
        poster = final.with_suffix(".jpg")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "0.5", "-i", final.name, "-frames:v", "1",
                        "-vf", "scale=360:-2", poster.name], check=True, cwd=str(f.parent))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    length = round(total, 1)
    if mode == "copy":
        nc = {k: v for k, v in c.items() if k not in ("youtube_id", "publish_at", "deleted")}
        nc.update(id=new_id, file=final.name, poster=poster.name, version=1, length=length, short_edited=True,
                  title=c.get("title", ""), edited_from=cid)
        data["clips"].insert(data["clips"].index(c) + 1, nc)
        save_json(f, data)
        print(f"@@ 100 Saved as a new Short next to the old one", flush=True)
        _last(cfg, job, new_id)
        return
    old = dict(c)
    c.update(file=final.name, poster=poster.name, version=int(c.get("version", 1)) + 1, length=length, short_edited=True)
    if len(parts) == 1 and not parts[0]["zoom"] and not parts[0]["text"] and "src_start" in c:
        a = parts[0]["a"]                   # a plain trim: keep the stream times right, so the stream editor still lines up
        c["src_start"] = round(float(old["src_start"]) + a, 2)
        c["src_end"] = round(c["src_start"] + length, 2)
        if "start" in c:
            c["start"] = round(float(old["start"]) + a, 2)
            c["end"] = round(c["start"] + length, 2)
    save_json(f, data)
    from .library import delete_files
    if old.get("file") != c["file"]:
        delete_files(f.parent, old)         # the previous version, only once the new one is saved
    print("@@ 100 Short saved", flush=True)
    _last(cfg, job, cid)


def _new_id(data, cid):
    ids = {c["id"] for c in data["clips"]}
    n = 2
    while f"{cid}e{n}" in ids:
        n += 1
    return f"{cid}e{n}"


def _last(cfg, job, cid):
    from .util import DATA
    save_json(DATA / "last_shortedit.json", {"job": job, "id": cid})
