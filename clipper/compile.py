"""Compilations: long horizontal videos made of many moments (e.g. every GTA crash), from keyword-search matches
across any number of streams.

Each moment is copied out of its stream the moment it's added (1920x1080, 60 fps, with a few seconds of handles
each side), so auto-delete can clean up old streams without breaking a compilation. Saved in compilations/<id>/.
"""
import datetime as dt
import json
import random
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from urllib.parse import quote

from .util import ROOT, load_json, probe, safe_unlink, save_json

FOLDER = ROOT / "compilations"
HANDLE = 5.0          # seconds kept each side of a moment, so it can be widened later (and in Premiere)
LEAD, TAIL = 6, 6     # default seconds before / after the matched words
FPS = 60
TRANSITIONS = ("cut", "flash", "fade")
FADE = 0.5            # crossfade length (seconds)
CRASH_WORDS = "crash, crashed, wreck, my car, flip, flipped, oh no, bro, what the, hit me"


def progress(pct, label):
    print(f"@@ {int(pct)} {label}", flush=True)


def _path(cid):
    return FOLDER / re.sub(r"[^\w-]", "", cid) / "comp.json"


def _safe(name):
    return re.sub(r'[<>:"/\\|?*]+', "", name).strip()[:80] or "Compilation"


SHAPES = ("vertical", "horizontal")


def tall(c):
    """A Short project (Video editor tab): a 9:16 timeline, each part a 1080x1920 file."""
    return c.get("kind") == "vproject"


def _src(c, m):
    """(file, in, out, file length, width, height) of one clip for this compilation/collection's shape.
    Collections keep both the finished vertical Short (vfile) and the horizontal moment with handles (file)."""
    if tall(c):
        return m["file"], m["a"], m["b"], m["dur"], 1080, 1920
    if c.get("kind") == "collection" and (c.get("shape", "vertical") == "vertical" or not m.get("file")):
        w, h = (1080, 1920) if c.get("shape", "vertical") == "vertical" else (1920, 1080)
        return m["vfile"], 0.0, m["vdur"], m["vdur"], w, h
    return m["file"], m["a"], m["b"], m["dur"], 1920, 1080


def _length(c):
    return sum(_src(c, m)[2] - _src(c, m)[1] for m in c["moments"])


def _summary(c):
    return {"id": c["id"], "name": c["name"], "count": len(c["moments"]), "length": round(_length(c), 1),
            "goal": c.get("goal", 480), "created": c.get("created", ""), "kind": c.get("kind", "compilation"),
            "origin": c.get("origin")}


def all_comps(kind="compilation"):
    out = []
    for f in sorted(FOLDER.glob("*/comp.json")) if FOLDER.exists() else []:
        c = load_json(f)
        if c and c.get("kind", "compilation") == kind:
            out.append(_summary(c))
    return sorted(out, key=lambda x: x["created"], reverse=True)


def memberships(kind="collection"):
    """Which collections (or compilations) each Review Short is in: {"job:id": [{id, name}, ...]}."""
    out = {}
    for f in sorted(FOLDER.glob("*/comp.json")) if FOLDER.exists() else []:
        c = load_json(f)
        if c and c.get("kind", "compilation") == kind:
            for m in c["moments"]:
                out.setdefault(f"{m.get('job')}:{m.get('clip_id')}", []).append({"id": c["id"], "name": c["name"]})
    return out


def get(cid):
    c = load_json(_path(cid))
    if not c:
        raise SystemExit("[!] That compilation wasn't found.")
    return c


def info(cid):
    return _view(get(cid))


def _view(c):
    """What the page gets back: the compilation + its length, how many Undo steps, and whether + Add can work."""
    src = c.get("source_file")
    out = dict(c, length=round(_length(c), 1), undo=len(load_json(_hist_path(c["id"]), []) or []),
               source_ok=bool(src and Path(src).is_file()))
    if tall(c):
        out["boxes"] = tall_boxes()
        org = _origin(c)
        out["origin_ok"] = org is not None
        if org:
            clip = org[2]
            out["origin_title"] = clip.get("title", "")
            out["origin_status"] = clip.get("status")
            out["origin_stream"] = bool(clip.get("source_file")) and Path(clip.get("source_file") or "").is_file()
    return out


def new(name, goal=480, kind="compilation"):
    cid = dt.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    kind = kind if kind in ("collection", "vproject") else "compilation"
    c = {"id": cid, "name": (name or "").strip()[:60] or f"New {kind}", "goal": int(goal or 480),
         "transition": "cut", "numbers": False, "created": dt.datetime.now().isoformat(timespec="seconds"),
         "kind": kind, "moments": []}
    if kind in ("collection", "vproject"):
        c["shape"] = "vertical"
    if kind == "vproject":
        c["name"] = (name or "").strip()[:60] or "New Short"
        c["goal"] = 60
    _path(cid).parent.mkdir(parents=True, exist_ok=True)
    save_json(_path(cid), c)
    return c


UNDO_KEEP = 40
ZOOMS = ("full", "cam", "game")
EDITS = ("remove", "trim", "order", "shuffle", "oldest", "split", "moment", "settings", "media")


def _hist_path(cid):
    return _path(cid).parent / "history.json"


def _snapshot(c):
    return {k: c.get(k) for k in ("moments", "transition", "numbers", "intro", "outro", "music", "music_volume")}


def _push_history(cid, c):
    h = load_json(_hist_path(cid), []) or []
    h.append(json.loads(json.dumps(_snapshot(c))))
    save_json(_hist_path(cid), h[-UNDO_KEEP:])


def _gc(cid, c):
    """Delete moment files nothing uses any more - not the moments now, and not any step Undo can go back to."""
    used = set()
    for snap in [c] + (load_json(_hist_path(cid), []) or []):
        for m in snap.get("moments") or []:
            used.update(m.get(k) for k in ("file", "vfile", "poster") if m.get(k))
    now = time.time()
    for pat in ("m_*", "v_*"):
        for f in _path(cid).parent.glob(pat):
            try:
                fresh = now - f.stat().st_mtime < 600       # may be an add job still copying it in
            except OSError:
                continue
            if f.name not in used and not fresh:
                safe_unlink(f)


def edit(cid, action, body):
    """Changes from the Compilations editor (no ffmpeg). Every change can be undone (Undo)."""
    f = _path(cid)
    c = get(cid)
    ms = c["moments"]
    find = lambda: next((m for m in ms if m["mid"] == body.get("mid")), None)  # noqa: E731
    if action == "delete":
        shutil.rmtree(f.parent, ignore_errors=True)
        return None
    if action == "undo":
        h = load_json(_hist_path(cid), []) or []
        if not h:
            return _view(c)
        c.update(h.pop())
        save_json(_hist_path(cid), h)
        save_json(f, c)
        _gc(cid, c)
        return _view(c)
    if action in EDITS and not (action == "settings" and set(body) <= {"id", "action", "name", "goal"}):
        _push_history(cid, c)
    if action == "settings":
        if "name" in body:
            c["name"] = str(body["name"]).strip()[:60] or c["name"]
        if "goal" in body:
            c["goal"] = max(30, min(4 * 3600, int(float(body["goal"]))))
        if body.get("transition") in TRANSITIONS:
            c["transition"] = body["transition"]
        if "numbers" in body:
            c["numbers"] = bool(body["numbers"])
        if body.get("shape") in SHAPES:
            c["shape"] = body["shape"]
    elif action == "remove":
        m = find()
        if m:
            ms.remove(m)                       # its files go once Undo can't bring it back (_gc)
    elif action == "split":
        m = find()
        t = float(body.get("t", -1))
        if m and m["a"] + 0.5 < t < m["b"] - 0.5:
            two = json.loads(json.dumps(m))
            two["mid"] = uuid.uuid4().hex[:8]
            two["a"], m["b"] = round(t, 2), round(t, 2)
            ms.insert(ms.index(m) + 1, two)
    elif action == "moment":
        m = find()
        if m:
            if "title" in body:
                m["title"] = str(body["title"]).strip()[:100]
            if "text" in body:
                m["text"] = str(body["text"]).strip()[:120]
            if "tr" in body:                   # "" = follow the compilation's default
                if body["tr"] in TRANSITIONS:
                    m["tr"] = body["tr"]
                else:
                    m.pop("tr", None)
            if body.get("zoom") in ZOOMS:
                m["zoom"] = body["zoom"]
    elif action == "media":
        for k in ("intro", "outro", "music"):
            if k in body:
                c[k] = Path(str(body[k] or "")).name
        if "music_volume" in body:
            c["music_volume"] = max(0, min(100, int(float(body["music_volume"]))))
    elif action == "trim":
        m = find()
        if m:
            a = min(max(0.0, float(body.get("a", m["a"]))), m["dur"])
            b = min(max(0.0, float(body.get("b", m["b"]))), m["dur"])
            if b - a >= 1:
                m.setdefault("a0", m["a"])
                m.setdefault("b0", m["b"])
                m["a"], m["b"] = round(a, 2), round(b, 2)
    elif action == "order":
        pos = {mid: i for i, mid in enumerate(body.get("order") or [])}
        ms.sort(key=lambda m: pos.get(m["mid"], 10 ** 6))
    elif action == "shuffle":
        random.shuffle(ms)
    elif action == "oldest":
        ms.sort(key=lambda m: (m.get("stream_date", ""), m.get("stream_t", 0)))
    save_json(f, c)
    if action == "remove":
        _gc(cid, c)
    return _view(c)


def _enc(cfg, quality=18):
    if cfg.get("render_encoder") == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p5", "-profile:v", "high", "-rc", "vbr", "-cq", str(quality),
                "-b:v", "0", "-bf", "2", "-b_ref_mode", "disabled"]
    return ["-c:v", "libx264", "-preset", "fast", "-profile:v", "high", "-crf", str(quality), "-threads", "4"]


NORM = (f"scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,"
        f"fps={FPS},setsar=1,format=yuv420p")
AUDIO = ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]


def copy_range(cfg, folder, src, start, end):
    """Copy start..end of a video (plus HANDLE seconds each side) into a compilation folder as 1920x1080 60 fps.
    Returns (mid, file name, poster name, where the copy starts in src, copy length)."""
    fdur = probe(src)[0]
    ca, cb = max(0.0, start - HANDLE), min(fdur, end + HANDLE)
    mid = uuid.uuid4().hex[:8]
    name = f"m_{mid}.mp4"
    cmd = ["ffmpeg", "-v", "error", "-y", "-ss", f"{ca:.3f}", "-i", str(src), "-t", f"{cb - ca:.3f}",
           "-map", "0:v:0", "-map", "0:a:0?", "-vf", NORM, "-af", "aresample=async=1"] + _enc(cfg) + \
        ["-pix_fmt", "yuv420p", "-fps_mode", "cfr"] + AUDIO + ["-movflags", "+faststart", name]
    subprocess.run(cmd, check=True, cwd=folder)
    fdur, _, _ = probe(Path(folder) / name)
    poster = f"m_{mid}.jpg"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{min(fdur, start - ca + 1):.2f}", "-i", name,
                    "-frames:v", "1", "-vf", "scale=320:-2", poster], check=True, cwd=folder)
    return mid, name, poster, ca, fdur


def add_moment(cfg, cid, sid, idx):
    """Copy a keyword-search match into a compilation (one quick encode)."""
    from .search import _segments_from_cache, snap
    f = _path(cid)
    c = get(cid)
    out_dir = Path(cfg["paths"]["output_dir"]) / sid
    data = load_json(out_dir / "search.json")
    if not data:
        raise SystemExit("[!] That search wasn't found.")
    m = next((x for x in data["matches"] if x["i"] == int(idx)), None)
    if not m:
        raise SystemExit("[!] That match wasn't found.")
    if any(x.get("sid") == sid and x.get("i") == m["i"] for x in c["moments"]):
        print("  already in this compilation")
        progress(100, "Already in the compilation")
        return
    from .search import match_video
    from .util import media_duration
    segs, words = _segments_from_cache(data["transcript_cache"])
    if data.get("audio_only"):
        dur = float(data.get("duration") or 0) or media_duration(data["source_file"])
    else:
        src = Path(data["source_file"])
        if not src.exists():
            raise SystemExit("[!] The stream for this search was already deleted. Search again to re-download it.")
        dur = probe(src)[0]
    start, end = snap(segs, max(0.0, m["t"] - LEAD), min(dur, m["t_end"] + TAIL))
    end = min(end, start + 60)
    src, shift = match_video(cfg, data, start, end)
    progress(40, "Copying the moment")
    mid, name, poster, ca, fdur = copy_range(cfg, f.parent, src, start - shift, end - shift)
    said = " ".join(w["w"].strip() for w in words if start <= w["s"] < end)
    title = (m["text"].split('"')[1] if m["kind"] == "chat" and '"' in m["text"] else said)[:70].strip() or m["query"]
    c = get(cid)                       # re-read: the page may have changed it while this ran
    c["moments"].append({
        "mid": mid, "file": name, "poster": poster, "title": title, "query": m["query"], "kind": m["kind"],
        "sid": sid, "i": m["i"], "stream": data.get("source", ""), "stream_date": data.get("created", "")[:10],
        "stream_t": round(data.get("offset", 0) + start, 2),
        "a": round(start - shift - ca, 2), "b": round(min(fdur, end - shift - ca), 2), "dur": round(fdur, 2),
        "added": dt.datetime.now().isoformat(timespec="seconds")})
    save_json(f, c)
    progress(100, f"Added to {c['name']} ({len(c['moments'])} moments, {_mmss(_length(c))})")


def add_range(cfg, cid, start, end, after=None):
    """+ Add in the editor: copy start..end (seconds in the source file) of the compilation's source in as a new
    moment, after the moment `after` (or at the end)."""
    c = get(cid)
    src = Path(c.get("source_file") or "")
    if not src.is_file():
        raise SystemExit("[!] The stream this was made from was already cleaned up, so new parts can't be added. "
                         "Make the long video again to get it back.")
    start, end = float(start), float(end)
    if end - start < 1:
        raise SystemExit("[!] Mark a part at least 1 second long.")
    progress(20, "Copying the new part")
    mid, name, poster, ca, fdur = copy_range(cfg, _path(cid).parent, src, start, end)
    off = float(c.get("source_offset") or 0)
    m = {"mid": mid, "file": name, "poster": poster, "title": f"Added part at {_mmss(off + start)}", "query": "added",
         "kind": "added", "stream": c.get("source_link") or c.get("made_from", ""), "stream_date": c.get("created", "")[:10],
         "stream_t": round(off + start, 2), "a": round(start - ca, 2), "b": round(min(fdur, end - ca), 2),
         "dur": round(fdur, 2), "added": dt.datetime.now().isoformat(timespec="seconds")}
    c = get(cid)                       # re-read: the page may have changed it while this ran
    _push_history(cid, c)
    ms = c["moments"]
    i = next((k + 1 for k, x in enumerate(ms) if x["mid"] == after), len(ms))
    ms.insert(i, m)
    save_json(_path(cid), c)
    progress(100, f"Part added ({_mmss(end - start)}) - {len(ms)} moments, {_mmss(_length(c))}")


def add_short(cfg, cid, job, clip_id, after=None):
    """Put a Review Short into a collection: a copy of the finished vertical Short, plus the horizontal moment
    (with handles) cut from the stream while it's still on the PC - so a montage can be either shape."""
    from .library import stream_info
    f = _path(cid)
    c = get(cid)
    jf = Path(cfg["paths"]["output_dir"]) / job / "clips.json"
    data = load_json(jf)
    clip = next((x for x in (data or {}).get("clips", []) if x["id"] == clip_id), None)
    if not clip:
        raise SystemExit("[!] That Short wasn't found.")
    if any(m.get("job") == job and m.get("clip_id") == clip_id for m in c["moments"]):
        progress(100, f"That Short is already in {c['name']}")
        return
    short = jf.parent / (clip.get("file") or "")
    if not clip.get("file") or not short.is_file():
        raise SystemExit("[!] That Short's video was already deleted.")
    mid = uuid.uuid4().hex[:8]
    progress(10, "Copying the Short")
    vname = f"v_{mid}.mp4"
    if tall(c):
        vname = f"m_{mid}.mp4"
        _tall_copy(cfg, short, f.parent / vname)
    else:
        shutil.copy2(short, f.parent / vname)
    vdur = probe(f.parent / vname)[0]
    poster = f"m_{mid}.jpg"
    if clip.get("poster") and (jf.parent / clip["poster"]).is_file():
        shutil.copy2(jf.parent / clip["poster"], f.parent / poster)
    else:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "1", "-i", vname, "-frames:v", "1", "-vf", "scale=360:-2",
                        poster], cwd=f.parent)
    m = {"mid": mid, "vfile": vname, "vdur": round(vdur, 2), "file": "", "a": 0.0, "b": round(vdur, 2), "dur": 0.0,
         "poster": poster, "title": clip.get("title", ""), "job": job, "clip_id": clip_id, "kind": "short",
         "query": "", "added": dt.datetime.now().isoformat(timespec="seconds")}
    info = stream_info(data, clip)
    m.update(stream_date=info["stream_date"], stream_t=info["stream_start"], stream_title=info["stream_title"],
             stream_link=info["stream_link"])
    if tall(c):                             # a Short project: the Short itself is the part
        m.update(file=vname, vfile="", a=0.0, b=round(vdur, 2), dur=round(vdur, 2))
    src = Path(clip.get("source_file") or "")
    if src.is_file() and not tall(c):       # the horizontal moment, for 16:9 montages / Premiere handles
        progress(40, "Copying the horizontal moment")
        dur, _, _ = probe(src)
        s, e = float(clip["src_start"]), float(clip["src_end"])
        ca, cb = max(0.0, s - HANDLE), min(dur, e + HANDLE)
        name = f"m_{mid}.mp4"
        cmd = ["ffmpeg", "-v", "error", "-y", "-ss", f"{ca:.3f}", "-i", str(src), "-t", f"{cb - ca:.3f}",
               "-map", "0:v:0", "-map", "0:a:0?", "-vf", NORM, "-af", "aresample=async=1"] + _enc(cfg) + \
            ["-pix_fmt", "yuv420p", "-fps_mode", "cfr"] + AUDIO + ["-movflags", "+faststart", name]
        if subprocess.run(cmd, cwd=f.parent).returncode == 0:
            fd = probe(f.parent / name)[0]
            m.update(file=name, a=round(s - ca, 2), b=round(min(fd, e - ca), 2), dur=round(fd, 2))
    if c.get("kind", "compilation") == "compilation" and not m["file"]:
        # the stream is gone: a 16:9 version of the vertical Short with blurred sides, so the editor treats it
        # like any other part
        progress(60, "Making a wide version of the Short")
        name = f"m_{mid}.mp4"
        _blur_wide(cfg, f.parent / vname, f.parent / name)
        m.update(file=name, a=0.0, b=round(vdur, 2), dur=round(probe(f.parent / name)[0], 2))
    c = get(cid)
    if c.get("kind", "compilation") != "collection":
        _push_history(cid, c)
    _insert(c, m, after)
    save_json(f, c)
    word = "Shorts" if c.get("kind") == "collection" else "parts"
    progress(100, f"Added to {c['name']} ({len(c['moments'])} {word}, {_mmss(_length(c))})")


def _insert(c, m, after=None):
    ms = c["moments"]
    ms.insert(next((k + 1 for k, x in enumerate(ms) if x["mid"] == after), len(ms)), m)


def _blur_wide(cfg, src, out):
    """A tall (or any non-16:9) video -> 1920x1080 60 fps with blurred, darkened copies of itself filling the sides."""
    vf = ("[0:v]split[x][y];[x]scale=1920:1080:force_original_aspect_ratio=increase,crop=1920:1080,boxblur=22:2,"
          "eq=brightness=-0.15[bg];[y]scale=-2:1080[fg];[bg][fg]overlay=(W-w)/2:0,setsar=1,"
          f"fps={FPS},format=yuv420p[v]")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-filter_complex", vf, "-map", "[v]", "-map", "0:a:0?",
                    "-af", "aresample=async=1"] + _enc(cfg) + ["-pix_fmt", "yuv420p", "-fps_mode", "cfr"] + AUDIO +
                   ["-movflags", "+faststart", str(out)], check=True)


def _fit_filter(W, H, src="0:v"):
    """Any picture -> exactly WxH: fitted in the middle, with a blurred, darkened copy of itself filling the rest."""
    return (f"[{src}]split[x][y];[x]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=22:2,"
            f"eq=brightness=-0.15[bg];[y]scale={W}:{H}:force_original_aspect_ratio=decrease[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1")


def _tall_copy(cfg, src, out):
    """A clip for a Short project: 1080x1920 60 fps (a finished Short goes in as it is; wide clips get blurred
    top and bottom)."""
    dur, w, h = probe(src)
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name,r_frame_rate,pix_fmt",
                        "-of", "json", str(src)], capture_output=True, text=True)
    st = json.loads(r.stdout or "{}").get("streams", [])
    v = next((x for x in st if x.get("codec_type") == "video"), {})
    try:
        n, d = (v.get("r_frame_rate") or "0/1").split("/")
        fps = float(n) / float(d)
    except (ValueError, ZeroDivisionError):
        fps = 0
    if (w, h) == (1080, 1920) and abs(fps - FPS) < 0.5 and v.get("codec_name") == "h264" and \
            v.get("pix_fmt") == "yuv420p" and any(x.get("codec_type") == "audio" for x in st):
        shutil.copy2(src, out)              # a finished Short is already right: no re-encode, opens instantly
        return
    vf = "[0:v]scale=1080:1920,setsar=1" if abs(w / h - 9 / 16) < 0.02 else _fit_filter(1080, 1920)
    has_audio = bool(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                                     "-of", "csv=p=0", str(src)], capture_output=True, text=True).stdout.strip())
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(src)]
    if not has_audio:
        cmd += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
    subprocess.run(cmd + ["-filter_complex", vf + f",fps={FPS},format=yuv420p[v]", "-map", "[v]",
                          "-map", "0:a:0" if has_audio else "1:a:0"] + (["-shortest"] if not has_audio else []) +
                   ["-af", "aresample=async=1"] + _enc(cfg) + ["-pix_fmt", "yuv420p", "-fps_mode", "cfr"] + AUDIO +
                   ["-movflags", "+faststart", str(out)], check=True)


def tall_boxes():
    """Close-up and Gameplay zoom boxes inside a finished 9:16 Short ({x, y, s}: top-left + size, same shape as the
    Short), from where the default layout puts Peanut and the game."""
    from .shortedit import default_box
    from .util import load_layouts
    cam = default_box(None)
    src = load_layouts()
    lay = next((l for l in src.get("layouts", []) if l.get("id") == src.get("default")), None) or {}
    game = {"x": 0.0, "y": 0.0, "s": 1.0}
    if lay.get("mode") == "stack" and lay.get("top_height"):
        top = float(lay["top_height"]) / 1920
        s = max(0.3, min(1.0, 1 - top))
        game = {"x": round((1 - s) / 2, 4), "y": round(1 - s, 4), "s": round(s, 4)}
    return {"cam": cam, "game": game}


def _tall_zoom(zoom, W=1080, H=1920):
    if zoom not in ("cam", "game"):
        return ""
    z = tall_boxes()[zoom]
    if z["s"] >= 0.999:
        return ""
    ev = lambda v: int(v) // 2 * 2  # noqa: E731
    cw, ch = ev(z["s"] * W), ev(z["s"] * H)
    return f",crop={cw}:{ch}:{min(ev(z['x'] * W), W - cw)}:{min(ev(z['y'] * H), H - ch)},scale={W}:{H}:flags=lanczos,setsar=1"


def add_file(cfg, cid, path, after=None):
    """+ Add > Clip from your PC: the whole clip goes in as one part (1920x1080 60 fps; tall clips get blurred
    sides). The uploaded copy is deleted afterwards - the part keeps its own file."""
    path = Path(path)
    folder = _path(cid).parent
    try:
        if not path.is_file():
            raise SystemExit("[!] The uploaded clip is missing. Add it again.")
        try:
            dur, w, h = probe(path)
        except RuntimeError:
            raise SystemExit("[!] Couldn't read that clip - it may be damaged, or not a real video file.")
        if dur < 0.5:
            raise SystemExit("[!] That clip is too short.")
        progress(15, f"Copying {path.name} in")
        if tall(get(cid)):
            mid = uuid.uuid4().hex[:8]
            name, poster = f"m_{mid}.mp4", f"m_{mid}.jpg"
            _tall_copy(cfg, path, folder / name)
            fdur = probe(folder / name)[0]
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{min(1, fdur / 2):.2f}", "-i", name, "-frames:v", "1",
                            "-vf", "scale=320:-2", poster], check=True, cwd=folder)
            a, b = 0.0, fdur
        elif h > w or abs(w / h - 16 / 9) > 0.15:
            mid = uuid.uuid4().hex[:8]
            name, poster = f"m_{mid}.mp4", f"m_{mid}.jpg"
            _blur_wide(cfg, path, folder / name)
            fdur = probe(folder / name)[0]
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{min(1, fdur / 2):.2f}", "-i", name, "-frames:v", "1",
                            "-vf", "scale=320:-2", poster], check=True, cwd=folder)
            a, b = 0.0, fdur
        else:
            mid, name, poster, ca, fdur = copy_range(cfg, folder, path, 0.0, dur)
            a, b = 0.0, min(fdur, dur)
        m = {"mid": mid, "file": name, "poster": poster, "title": path.stem.replace("_", " ")[:80], "query": "clip",
             "kind": "clip", "stream": "", "a": round(a, 2), "b": round(b, 2), "dur": round(fdur, 2),
             "added": dt.datetime.now().isoformat(timespec="seconds")}
        c = get(cid)
        _push_history(cid, c)
        _insert(c, m, after)
        save_json(_path(cid), c)
        progress(100, f"Clip added ({_mmss(b - a)}) - {len(c['moments'])} parts, {_mmss(_length(c))}")
    finally:
        safe_unlink(path)
        if path.parent.name == "_in" and path.parent.is_dir() and not any(path.parent.iterdir()):
            path.parent.rmdir()


def _mmss(t):
    return f"{int(t // 60)}:{int(t % 60):02d}"


# ------------------------------------------------------------------ number badge (no fonts needed)
_DIGITS = {
    "0": ["01110", "10001", "10011", "10101", "11001", "10001", "01110"],
    "1": ["00100", "01100", "00100", "00100", "00100", "00100", "01110"],
    "2": ["01110", "10001", "00001", "00010", "00100", "01000", "11111"],
    "3": ["11110", "00001", "00001", "01110", "00001", "00001", "11110"],
    "4": ["00010", "00110", "01010", "10010", "11111", "00010", "00010"],
    "5": ["11111", "10000", "11110", "00001", "00001", "10001", "01110"],
    "6": ["00110", "01000", "10000", "11110", "10001", "10001", "01110"],
    "7": ["11111", "00001", "00010", "00100", "01000", "01000", "01000"],
    "8": ["01110", "10001", "10001", "01110", "10001", "10001", "01110"],
    "9": ["01110", "10001", "10001", "01111", "00001", "00010", "01100"],
    "#": ["01010", "01010", "11111", "01010", "11111", "01010", "01010"],
}


def _badge(text, path, px=12):
    """A small '#12' badge as raw RGBA (yellow on dark). Returns (width, height)."""
    import numpy as np
    pad, gap = 2 * px, px
    cw = 5 * px
    w = pad * 2 + len(text) * cw + (len(text) - 1) * gap
    h = pad * 2 + 7 * px
    img = np.zeros((h, w, 4), dtype=np.uint8)
    img[:, :] = (17, 18, 20, 215)
    for k, ch in enumerate(text):
        rows = _DIGITS.get(ch)
        if not rows:
            continue
        x0 = pad + k * (cw + gap)
        for r, line in enumerate(rows):
            for q, bit in enumerate(line):
                if bit == "1":
                    img[pad + r * px: pad + (r + 1) * px, x0 + q * px: x0 + (q + 1) * px] = (255, 201, 60, 255)
    Path(path).write_bytes(img.tobytes())
    return w, h


# ------------------------------------------------------------------ export
def _export_folder(cfg):
    st = cfg["settings"]
    folder = Path(st.get("export_folder") or (ROOT / "exports"))
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _unique(path):
    n = 2
    p = path
    while p.exists():
        p = path.with_name(f"{path.stem} ({n}){path.suffix}")
        n += 1
    return p


MEDIA = ROOT / "data" / "editor_media"       # the owner's intro/outro clips and music, shared by every compilation
TEXT_SEC = 4.5                                # on-screen text shows for the first few seconds of a moment


def _layout_boxes():
    from .util import DATA
    ly = load_json(DATA / "layouts.json", {}) or {}
    cur = next((x for x in ly.get("layouts", []) if x.get("id") == ly.get("default")), None) or \
        (ly.get("layouts") or [{}])[0]
    return cur.get("avatar") or {"x": 0.7, "y": 0.5, "w": 0.3, "h": 0.5}, \
        cur.get("gameplay") or {"x": 0.15, "y": 0.0, "w": 0.7, "h": 1.0}


def _zoom_filter(c, zoom, W=1920, H=1080):
    """crop+scale for Peanut cam / Gameplay, from the default layout's boxes (fractions of the stream picture)."""
    if zoom not in ("cam", "game"):
        return ""
    box = _layout_boxes()[0 if zoom == "cam" else 1]
    sa = (c.get("source_w") or 16) / (c.get("source_h") or 9)
    if sa >= W / H:
        cw, ch = W, W / sa
    else:
        cw, ch = H * sa, H
    ox, oy = (W - cw) / 2, (H - ch) / 2
    bx, by, bw, bh = ox + box["x"] * cw, oy + box["y"] * ch, box["w"] * cw, box["h"] * ch
    cx, cy = bx + bw / 2, by + bh / 2
    if bw / bh < W / H:
        bw = bh * W / H
    else:
        bh = bw * H / W
    bw, bh = min(bw, W), min(bh, H)
    x0 = min(max(0, cx - bw / 2), W - bw)
    y0 = min(max(0, cy - bh / 2), H - bh)
    ev = lambda v: int(v) // 2 * 2  # noqa: E731
    return f",crop={ev(bw)}:{ev(bh)}:{ev(x0)}:{ev(y0)},scale={W}:{H}:flags=lanczos,setsar=1"


def _text_png(text, path, W=1920, H=1080):
    """The moment's on-screen text: big white letters with a black edge, low on the screen, on a soft dark bar."""
    from PIL import Image, ImageDraw, ImageFont
    font = ImageFont.truetype(str(Path(__file__).parent / "fonts" / "BarlowCondensed-BlackItalic.ttf"), 96)
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    words, lines, line = text.split(), [], ""
    for w in words:
        t = (line + " " + w).strip()
        if d.textlength(t, font=font) > W - 320 and line:
            lines.append(line)
            line = w
        else:
            line = t
    lines.append(line)
    lines = lines[:2]
    lh = 104
    y = H - 150 - lh * len(lines)
    width = max(d.textlength(x, font=font) for x in lines)
    d.rounded_rectangle([(W - width) / 2 - 40, y - 18, (W + width) / 2 + 40, y + lh * len(lines) + 22], 18,
                        fill=(10, 10, 12, 150))
    for i, x in enumerate(lines):
        d.text((W / 2, y + i * lh), x, font=font, fill=(255, 255, 255, 255), anchor="ma", stroke_width=6,
               stroke_fill=(0, 0, 0, 255))
    img.save(path)


def _norm_piece(cfg, src, out, a=None, b=None, W=1920, H=1080):
    """Intro / outro clip -> WxH 60 fps piece (silent audio added when the clip has none)."""
    has_audio = bool(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                                     "-of", "csv=p=0", str(src)], capture_output=True, text=True).stdout.strip())
    cmd = ["ffmpeg", "-v", "error", "-y"] + (["-ss", f"{a:.3f}", "-t", f"{b - a:.3f}"] if a is not None else []) + \
        ["-i", str(src)]
    if not has_audio:
        cmd += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
    vf = NORM if (W, H) == (1920, 1080) else _fit_filter(W, H).replace("[0:v]", "", 1) + f",fps={FPS},format=yuv420p"
    cmd += ["-map", "0:v:0", "-map", "0:a:0" if has_audio else "1:a:0", "-vf", vf, "-r", str(FPS)] + \
        (["-shortest"] if not has_audio else []) + _enc(cfg) + ["-pix_fmt", "yuv420p", "-fps_mode", "cfr"] + AUDIO + [str(out)]
    subprocess.run(cmd, check=True)
    return out


def chapters(c, lens=None, intro_len=None):
    """YouTube chapters ("0:00 Title" lines). YouTube needs the first at 0:00, 3+ chapters, each 10 s or longer -
    short moments are folded into the one before."""
    ms = c["moments"]
    if intro_len is None:                         # a preview before export: the intro file's own length
        intro = MEDIA / c["intro"] if c.get("intro") else None
        try:
            intro_len = probe(intro)[0] if intro and intro.is_file() else 0.0
        except RuntimeError:
            intro_len = 0.0
    if lens is None:
        lens = [_src(c, m)[2] - _src(c, m)[1] for m in ms]
        fades = [(m.get("tr") or c.get("transition")) == "fade" for m in ms[:-1]]
        lens = [x - (FADE if k < len(fades) and fades[k] else 0) for k, x in enumerate(lens)]
    t, out = intro_len, []
    if intro_len >= 10:                           # a short intro just goes into the first chapter
        out.append((0.0, "Intro"))
    for m, L in zip(ms, lens):
        title = (m.get("title") or "").strip() or f"Moment {len(out) + 1}"
        if not out or t - out[-1][0] >= 10:
            out.append((t, title[:80]))
        t += L
    if out:
        out[0] = (0.0, out[0][1])
    if len(out) < 3:
        return ""
    return "\n".join(f"{_hhmmss(x)} {title}" for x, title in out) + "\n"


def _hhmmss(t):
    t = int(t)
    return f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60}:{t % 60:02d}"


def export_video(cfg, cid, out=None):
    """One video (16:9, or 9:16 for a Short project): intro, every moment in order (its own zoom, text and
    transition into the next), outro, and the music bed under it all. Writes a chapters .txt next to a 16:9 one
    for the YouTube description. out: where to write it (else the export folder)."""
    c = get(cid)
    ms = c["moments"]
    if not ms:
        raise SystemExit("[!] There's nothing in it yet.")
    to_folder = out is None
    if out is None:
        folder = _export_folder(cfg)
        stamp = dt.datetime.now().strftime("%Y-%m-%d")
        out = _unique(folder / f"{stamp} - {_safe(c['name'])}.mp4")
    out = Path(out)
    OW, OH = (1080, 1920) if tall(c) else (1920, 1080)
    tmp = _path(cid).parent / "_export"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    try:
        pieces, joins = [], []          # joins[k] = how piece k goes into piece k+1
        intro = MEDIA / c["intro"] if c.get("intro") else None
        outro = MEDIA / c["outro"] if c.get("outro") else None
        intro_len = 0.0
        if intro and intro.is_file():
            progress(1, "Preparing the intro")
            pieces.append(_norm_piece(cfg, intro, tmp / "intro.mp4", W=OW, H=OH))
            intro_len = probe(pieces[-1])[0]
            joins.append("cut")
        n = len(ms)
        for k, m in enumerate(ms, 1):
            progress(2 + 75 * (k - 1) / n, f"Preparing clip {k} of {n}")
            name, a, b, _, W, H = _src(c, m)
            src = _path(cid).parent / name
            cmd = ["ffmpeg", "-v", "error", "-y", "-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-i", str(src)]
            _, sw, sh = probe(src)
            if (sw, sh) == (W, H):
                zf = _tall_zoom(m.get("zoom"), W, H) if tall(c) else \
                    (_zoom_filter(c, m.get("zoom")) if (W, H) == (1920, 1080) else "")
                vf = "[0:v]setpts=PTS-STARTPTS" + zf
            else:                                  # e.g. a vertical Short in a 16:9 montage: blurred sides
                vf = "[0:v]setpts=PTS-STARTPTS[s0];" + _fit_filter(W, H, "s0")
            prev_tr = (ms[k - 2].get("tr") or c.get("transition")) if k > 1 else None
            if prev_tr == "flash":
                vf += ",fade=t=in:st=0:d=0.25:color=white"
            nxt = 1
            if m.get("text"):
                _text_png(m["text"], tmp / f"t{k}.png", W, H)
                show = min(TEXT_SEC, b - a)
                cmd += ["-loop", "1", "-framerate", str(FPS), "-t", f"{show:.2f}", "-i", str(tmp / f"t{k}.png")]
                vf += (f"[w0];[{nxt}:v]format=rgba,fade=t=in:st=0.15:d=0.3:alpha=1,"
                       f"fade=t=out:st={max(0.5, show - 0.4):.2f}:d=0.4:alpha=1[tx];[w0][tx]overlay=0:0:eof_action=pass")
                nxt += 1
            if c.get("numbers"):
                bw, bh = _badge(f"#{k}", tmp / f"b{k}.rgba")
                cmd += ["-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{bw}x{bh}", "-i", str(tmp / f"b{k}.rgba")]
                vf += f"[v0];[v0][{nxt}:v]overlay=60:60:enable='lt(t,2.5)':format=auto"
            vf += ",format=yuv420p[v]"
            p = tmp / f"p{k:03d}.mp4"
            subprocess.run(cmd + ["-filter_complex", vf, "-map", "[v]", "-map", "0:a:0?", "-af", "asetpts=PTS-STARTPTS",
                                  "-r", str(FPS)] + _enc(cfg) + ["-pix_fmt", "yuv420p", "-fps_mode", "cfr"] + AUDIO +
                           [str(p)], check=True)
            pieces.append(p)
            joins.append(m.get("tr") or c.get("transition") or "cut")
        if outro and outro.is_file():
            progress(78, "Preparing the outro")
            if joins:
                joins[-1] = "cut"
            pieces.append(_norm_piece(cfg, outro, tmp / "outro.mp4", W=OW, H=OH))
        joins = joins[:len(pieces) - 1]
        lens = [probe(p)[0] for p in pieces]
        progress(82, "Joining the moments")
        joined = tmp / "joined.mp4"
        if "fade" in joins:
            cmd = ["ffmpeg", "-v", "error", "-y"]
            for p in pieces:
                cmd += ["-i", str(p)]
            # xfade needs both sides on the same timebase + frame rate (concat's output isn't), so normalise everything
            fc = "".join(f"[{k}:v]settb=AVTB,fps={FPS}[i{k}];" for k in range(len(pieces)))
            v, a_, total = "i0", "0:a", lens[0]
            for k in range(1, len(pieces)):
                if joins[k - 1] == "fade":
                    fc += (f"[{v}][i{k}]xfade=transition=fade:duration={FADE}:offset={total - FADE:.3f}[v{k}];"
                           f"[{a_}][{k}:a]acrossfade=d={FADE}[a{k}];")
                    total += lens[k] - FADE
                else:
                    fc += f"[{v}][{a_}][i{k}][{k}:a]concat=n=2:v=1:a=1[c{k}][a{k}];[c{k}]settb=AVTB,fps={FPS}[v{k}];"
                    total += lens[k]
                v, a_ = f"v{k}", f"a{k}"
            subprocess.run(cmd + ["-filter_complex", fc.rstrip(";"), "-map", f"[{v}]", "-map", f"[{a_}]"] + _enc(cfg) +
                           ["-pix_fmt", "yuv420p", "-r", str(FPS)] + AUDIO + ["-movflags", "+faststart", str(joined)], check=True)
        else:
            lst = tmp / "list.txt"
            lst.write_text("".join(f"file '{p.name}'\n" for p in pieces), encoding="utf-8")
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst.name, "-c", "copy",
                            "-movflags", "+faststart", joined.name], check=True, cwd=tmp)
        music = MEDIA / c["music"] if c.get("music") else None
        if music and music.is_file():
            progress(92, "Adding the music")
            vol = (c.get("music_volume", 15) or 0) / 100
            total = probe(joined)[0]
            fo = max(0.0, total - 3)
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(joined), "-stream_loop", "-1", "-i", str(music),
                            "-filter_complex", f"[1:a]volume={vol:.3f},afade=t=in:d=2,afade=t=out:st={fo:.2f}:d=3,"
                            f"atrim=0:{total:.3f}[m];[0:a][m]amix=inputs=2:duration=first:normalize=0[a]",
                            "-map", "0:v", "-map", "[a]", "-c:v", "copy"] + AUDIO + ["-movflags", "+faststart", str(out)],
                           check=True)
        else:
            shutil.move(str(joined), str(out))
        # chapters from the real piece lengths
        first = 1 if intro_len else 0
        mlens = [lens[first + j] - (FADE if first + j < len(joins) and joins[first + j] == "fade" else 0)
                 for j in range(len(ms))]
        ch = "" if tall(c) else chapters(c, mlens, intro_len)
        if ch:
            out.with_name(out.stem + " - chapters.txt").write_text(
                "Paste these into the YouTube description:\n\n" + ch, encoding="utf-8")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if not to_folder:
        return out
    print(f"  exported: {out}")
    c = get(cid)
    c["exported_to"] = str(out)
    save_json(_path(cid), c)
    word = {"collection": "Montage", "vproject": "Short"}.get(c.get("kind"), "Compilation")
    progress(100, f"{word} exported ({_mmss(probe(out)[0])})")
    return out


def _xml(c, files, folder):
    """Final Cut Pro 7 XML (Premiere: File > Import) - one sequence, each moment on its own cut."""
    def url(p):
        s = Path(p).resolve().as_posix()
        return "file://localhost/" + quote(s.lstrip("/"), safe="/:")

    def rate():
        return f"<rate><timebase>{FPS}</timebase><ntsc>FALSE</ntsc></rate>"

    def esc(s):
        return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")

    vid, aud, t = [], [], 0
    W, H = 1920, 1080
    for k, (m, p) in enumerate(zip(c["moments"], files), 1):
        _, a, b, d, W, H = _src(c, m)
        try:
            _, fw, fh = probe(p)               # the file's real size (a vertical Short in a 16:9 sequence)
        except RuntimeError:
            fw, fh = W, H
        fd = int(round(d * FPS))
        i0, i1 = int(round(a * FPS)), int(round(b * FPS))
        s, e = t, t + (i1 - i0)
        fileel = (f'<file id="file-{k}"><name>{esc(p.name)}</name><pathurl>{url(p)}</pathurl>{rate()}'
                  f"<duration>{fd}</duration><media><video><samplecharacteristics>{rate()}<width>{fw}</width>"
                  f"<height>{fh}</height></samplecharacteristics></video><audio><samplecharacteristics>"
                  f"<depth>16</depth><samplerate>48000</samplerate></samplecharacteristics><channelcount>2</channelcount>"
                  f"</audio></media></file>")
        common = f"<name>{esc(p.stem)}</name><enabled>TRUE</enabled><duration>{fd}</duration>{rate()}" \
                 f"<start>{s}</start><end>{e}</end><in>{i0}</in><out>{i1}</out>"
        links = (f'<link><linkclipref>v{k}</linkclipref><mediatype>video</mediatype><trackindex>1</trackindex>'
                 f'<clipindex>{k}</clipindex></link><link><linkclipref>a{k}</linkclipref><mediatype>audio</mediatype>'
                 f'<trackindex>1</trackindex><clipindex>{k}</clipindex></link>')
        vid.append(f'<clipitem id="v{k}">{common}{fileel}{links}</clipitem>')
        aud.append(f'<clipitem id="a{k}">{common}<file id="file-{k}"/><sourcetrack><mediatype>audio</mediatype>'
                   f'<trackindex>1</trackindex></sourcetrack>{links}</clipitem>')
        t = e
    fmt = (f"<format><samplecharacteristics>{rate()}<width>{W}</width><height>{H}</height>"
           f"<pixelaspectratio>square</pixelaspectratio><fielddominance>none</fielddominance></samplecharacteristics></format>")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n<xmeml version="4">'
            f'<sequence id="sequence-1"><name>{esc(c["name"])}</name><duration>{t}</duration>{rate()}'
            f"<media><video>{fmt}<track>{''.join(vid)}</track></video>"
            f"<audio><numOutputChannels>2</numOutputChannels><track>{''.join(aud)}</track></audio></media>"
            "</sequence></xmeml>\n")


def export_premiere(cfg, cid):
    """Every moment as its own file (with handles) + a sequence XML with each one on its own cut."""
    c = get(cid)
    if not c["moments"]:
        raise SystemExit("[!] There's nothing in it yet.")
    folder = _unique(_export_folder(cfg) / f"{_safe(c['name'])} (Premiere)")
    folder.mkdir(parents=True)
    files = []
    n = len(c["moments"])
    for k, m in enumerate(c["moments"], 1):
        progress(5 + 85 * (k - 1) / n, f"Copying clip {k} of {n}")
        dest = folder / f"{k:02d} - {_safe(m['title'])[:50]}.mp4"
        shutil.copy2(_path(cid).parent / _src(c, m)[0], dest)
        files.append(dest)
    xml = folder / f"{_safe(c['name'])}.xml"
    xml.write_text(_xml(c, files, folder), encoding="utf-8")
    (folder / "How to open in Premiere.txt").write_text(
        "In Premiere Pro: File > Import, pick the .xml file in this folder.\n"
        "You get a sequence with every moment already cut in order. Each clip has a few extra seconds\n"
        "on both ends, so you can drag the edges out if a moment needs more room.\n"
        "Zoom, on-screen text, intro/outro and music from the editor are only in the MP4 export - add them in Premiere.\n",
        encoding="utf-8")
    print(f"  exported: {folder}")
    c = get(cid)
    c["premiere_to"] = str(folder)
    save_json(_path(cid), c)
    progress(100, "Exported for Premiere")
    return folder


def _origin(c):
    """(clips.json path, its data, the Short) this project came from, if that Short is still in Review/Approved."""
    from .util import load_config
    o = c.get("origin") or {}
    if not o.get("job"):
        return None
    cfg = load_config()
    jf = Path(cfg["paths"]["output_dir"]) / o["job"] / "clips.json"
    data = load_json(jf)
    clip = next((x for x in (data or {}).get("clips", []) if x["id"] == o.get("id")), None)
    if not clip or clip.get("status") not in ("pending", "approved") or clip.get("deleted"):
        return None
    return jf, data, clip


def save_short(cfg, cid, mode="over"):
    """Video editor tab: render the Short project (9:16) and put it back where it came from - over the original
    Short (same place in Review/Approved, an Approved one keeps its YouTube slot), or as a new Short next to it."""
    from .library import delete_files
    from .shortedit import _new_id
    c = get(cid)
    if not tall(c):
        raise SystemExit("[!] Only Short projects can be saved as a Short.")
    org = _origin(c)
    if not org:
        raise SystemExit("[!] The Short this came from isn't in Review or Approved any more. Use Export instead.")
    jf, data, clip = org
    tmp = jf.parent / f"_save_{cid}.mp4"
    export_video(cfg, cid, out=tmp)
    progress(95, "Saving the Short")
    length = round(probe(tmp)[0], 1)
    if mode == "copy":
        new_id = _new_id(data, clip["id"])
        name = f"clip_{new_id}_v1.mp4"
    else:
        name = f"clip_{clip['id']}_v{int(clip.get('version', 1)) + 1}.mp4"
    final = jf.parent / name
    shutil.move(str(tmp), final)
    poster = final.with_suffix(".jpg")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "0.5", "-i", final.name, "-frames:v", "1", "-vf", "scale=360:-2",
                    poster.name], check=True, cwd=jf.parent)
    data = load_json(jf)
    clip = next(x for x in data["clips"] if x["id"] == clip["id"])
    if mode == "copy":
        nc = {k: v for k, v in clip.items() if k not in ("youtube_id", "publish_at", "deleted")}
        nc.update(id=new_id, file=final.name, poster=poster.name, version=1, length=length, short_edited=True,
                  edited_from=clip["id"])
        data["clips"].insert(data["clips"].index(clip) + 1, nc)
        save_json(jf, data)
        progress(100, f"Saved as a new Short next to the old one ({_mmss(length)})")
        return
    old = dict(clip)
    clip.update(file=final.name, poster=poster.name, version=int(clip.get("version", 1)) + 1, length=length,
                short_edited=True)
    save_json(jf, data)
    if old.get("file") != clip["file"]:
        delete_files(jf.parent, old)        # the previous version, only once the new one is saved
    progress(100, f"Short saved ({_mmss(length)})")


def project_for(cfg, job, clip_id):
    """The Short project for a Short (made the first time, with the Short as its only part)."""
    for f in sorted(FOLDER.glob("*/comp.json")) if FOLDER.exists() else []:
        c = load_json(f)
        if c and tall(c) and (c.get("origin") or {}).get("job") == job and c["origin"].get("id") == clip_id:
            return c["id"]
    jf = Path(cfg["paths"]["output_dir"]) / job / "clips.json"
    clip = next((x for x in (load_json(jf) or {}).get("clips", []) if x["id"] == clip_id), None)
    if not clip:
        raise SystemExit("[!] That Short wasn't found.")
    c = new(clip.get("title") or "Short", 60, "vproject")
    c["origin"] = {"job": job, "id": clip_id}
    save_json(_path(c["id"]), c)
    try:
        add_short(cfg, c["id"], job, clip_id)
    except SystemExit:
        shutil.rmtree(_path(c["id"]).parent, ignore_errors=True)
        raise
    h = _hist_path(c["id"])                 # the first part isn't an Undo step
    if h.exists():
        h.unlink()
    return c["id"]


def in_use(cid):
    """Moments already in a compilation, as {(sid, i): position} so search results can say 'Added (4th)'."""
    try:
        c = get(cid)
    except SystemExit:
        return {}
    return {f"{m['sid']}:{m['i']}": k for k, m in enumerate(c["moments"], 1)}


if __name__ == "__main__":
    print(json.dumps(all_comps(), indent=1))
