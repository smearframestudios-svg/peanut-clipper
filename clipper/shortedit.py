"""Helpers for the Video editor tab (Short projects live in compile.py, kind "vproject"):
where Peanut sits inside a finished Short, the list of Shorts to pick from, and new ids for copies."""
from pathlib import Path

from .util import load_json

H = 1920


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


def _new_id(data, cid):
    ids = {c["id"] for c in data["clips"]}
    n = 2
    while f"{cid}e{n}" in ids:
        n += 1
    return f"{cid}e{n}"
