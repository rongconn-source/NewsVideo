#!/usr/bin/env python3
"""Dựng bản tin (ảnh lướt hoặc video) từ 1 file JSON.

Dùng được với mọi AI / mọi người: chỉ cần Python 3.10+, Node.js (npx) và ffmpeg.

    python skills/ban-tin/scripts/ban_tin.py check  inbox/20261003-quy-nhon.json
    python skills/ban-tin/scripts/ban_tin.py render inbox/20261003-quy-nhon.json
    python skills/ban-tin/scripts/ban_tin.py render inbox/x.json --mode video --preview-music nhac.mp3

Kết quả nằm ở data/output/<tên file JSON>-<chế độ>/
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import shutil
import subprocess
import sys
import unicodedata
import urllib.parse
import urllib.request
from html import unescape
from pathlib import Path

HF_VERSION = "0.8.114"
SKILL_DIR = Path(__file__).resolve().parent.parent
TEMPLATE_DIR = SKILL_DIR / "template"
REPO_DIR = SKILL_DIR.parent.parent
INPUT_DIR = REPO_DIR / "input"
OUTPUT_DIR = REPO_DIR / "data" / "output"

CATEGORIES = {"khu-vuc", "tinh", "trong-nuoc", "the-gioi"}
IMAGE_PREFIXES = ("input:", "press:", "ai:", "pexels:", "icon:", "text:", "map:")
ICON_NAMES = {"pin", "globe", "flag", "money", "bolt", "car", "shield", "school", "warning",
              "leaf", "walk", "chart", "ship", "home", "mic"}
COVER_SECONDS, OUTRO_SECONDS, MAX_ITEM_SECONDS, MAX_TOTAL_SECONDS = 2.5, 3.0, 7.0, 59.0  # 7s/tin để kịp đọc + xem ảnh → tối đa 7 tin
DEFAULT_COLORS = {"dark": "#061633", "mid": "#0a2350", "light": "#1a4c8f", "accent": "#f6b93b"}

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")


def load_config() -> dict:
    for f in (SKILL_DIR / "config.json", REPO_DIR / "config" / "ban-tin.json"):
        if f.exists():
            return json.loads(f.read_text(encoding="utf-8"))
    return {}


def validate(d: dict) -> tuple[list[str], list[str]]:
    errors, warnings = [], []
    cfg = load_config()
    allowed = set(cfg.get("allowed_categories") or CATEGORIES)

    def need(cond, msg):
        if not cond:
            errors.append(msg)

    need(d.get("type") == "digest", '"type" phải là "digest"')
    need(d.get("output", "anh") in ("anh", "video"), '"output" phải là "anh" hoặc "video"')
    need(re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(d.get("date", ""))), '"date" phải dạng YYYY-MM-DD')
    need(isinstance(d.get("region"), str) and d["region"].strip(), 'thiếu "region" (vd. "Quy Nhơn")')
    if cfg.get("region") and d.get("region") and cfg["region"] != d["region"]:
        warnings.append(f"region \"{d['region']}\" khác cấu hình \"{cfg['region']}\" (config/ban-tin.json)")
    cover = d.get("cover") or {}
    need(cover.get("title"), 'thiếu "cover.title"')
    need(cover.get("subtitle"), 'thiếu "cover.subtitle" (vd. "Ngày 3/10/2026")')
    need(d.get("outro"), 'thiếu "outro"')
    items = d.get("items")
    need(isinstance(items, list) and 1 <= len(items or []) <= 30, '"items" phải có 1–30 tin')
    for i, it in enumerate(items or [], 1):
        p = f"tin {i}"
        if not isinstance(it, dict):
            errors.append(f"{p}: phải là object")
            continue
        text = str(it.get("text", ""))
        need(20 <= len(text) <= 260, f"{p}: \"text\" dài {len(text)} ký tự (cần 20–260)")
        need(it.get("category") in CATEGORIES, f"{p}: \"category\" phải là 1 trong {sorted(CATEGORIES)}")
        if it.get("category") in CATEGORIES and it.get("category") not in allowed and not it.get("from_user"):
            errors.append(f"{p}: chuyên mục \"{it.get('category')}\" nằm ngoài phạm vi cấu hình {sorted(allowed)} "
                          f"(config/ban-tin.json) – chỉ lấy tin {cfg.get('region', 'khu vực')}")
        need(str(it.get("source", "")).startswith("http"), f"{p}: thiếu \"source\" (link nguồn)")
        need(it.get("source_name"), f"{p}: thiếu \"source_name\" (vd. \"Báo Gia Lai\")")
        pub = str(it.get("published", ""))[:10]
        if not it.get("from_user") and re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(d.get("date", ""))):
            import datetime as _dt
            day = _dt.date.fromisoformat(d["date"])
            ok_days = {day.isoformat(), (day - _dt.timedelta(days=1)).isoformat()}
            need(pub in ok_days, f"{p}: \"published\" = \"{pub or 'trống'}\" ngoài 24h qua của bản tin {d.get('date')} "
                 f"(lấy bằng lệnh meta; chỉ lấy tin đăng trong 24 giờ tính lùi từ lúc làm bản tin)")
        img = str(it.get("image") or "press:auto")
        need(img.startswith(IMAGE_PREFIXES), f"{p}: \"image\" phải bắt đầu bằng {IMAGE_PREFIXES}")
        if img.startswith("press:"):
            pass  # ảnh thật bài gốc: mặc định, ghi "Ảnh: <báo>" trên ảnh
        if (img.startswith("ai:") and len(img) < 15) or (it.get("ai_prompt") is not None and len(str(it["ai_prompt"])) < 12):
            errors.append(f"{p}: \"ai:\" cần mô tả cảnh bằng tiếng Anh, vd. ai:busy coastal street at sunset")
        if img.startswith("icon:") and img[5:] and img[5:] not in ICON_NAMES:
            warnings.append(f"{p}: icon \"{img[5:]}\" không có, dùng icon mặc định. Có: {sorted(ICON_NAMES)}")
        if len(text) > 210:
            warnings.append(f"{p}: tin dài {len(text)} ký tự – chữ sẽ nhỏ, nên rút gọn")
    cap = d.get("caption") or {}
    for k in ("tiktok", "youtube", "facebook"):
        need(cap.get(k), f'thiếu "caption.{k}"')
    n_items = len(items or [])
    out_mode = d.get("output") or cfg.get("default_output", "anh")
    if out_mode == "video" and n_items * MAX_ITEM_SECONDS + COVER_SECONDS + OUTRO_SECONDS > MAX_TOTAL_SECONDS:
        warnings.append(f"{n_items} tin → mỗi tin chỉ còn {timing(n_items)['item']}s (< {MAX_ITEM_SECONDS:g}s). "
                        f"Để đủ {MAX_ITEM_SECONDS:g}s/tin trong video ≤ {MAX_TOTAL_SECONDS:g}s: tối đa "
                        f"{int((MAX_TOTAL_SECONDS - COVER_SECONDS - OUTRO_SECONDS) // MAX_ITEM_SECONDS)} tin")
    for r in d.get("needs_review") or []:
        warnings.append(f"cần duyệt: {r}")
    if not d.get("pin_comment"):
        warnings.append('thiếu "pin_comment" (bình luận ghim sau khi đăng)')
    return errors, warnings


# ---------------------------------------------------------------- ảnh
def slugify(s: str) -> str:
    s = unicodedata.normalize("NFD", s.replace("đ", "d").replace("Đ", "D"))
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:40] or "ban-tin"


def download(url: str, dest: Path) -> Path:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read()
        ctype = r.headers.get("Content-Type", "")
    ext = ".png" if "png" in ctype else ".webp" if "webp" in ctype else ".jpg"
    out = dest.with_suffix(ext)
    out.write_bytes(data)
    return out


def pexels(query: str, dest: Path) -> tuple[Path, str] | None:
    key = secret("PEXELS_API_KEY")
    if not key:
        return None
    url = "https://api.pexels.com/v1/search?" + urllib.parse.urlencode({"query": query, "per_page": 1, "orientation": "landscape"})
    req = urllib.request.Request(url, headers={"Authorization": key, "User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        photos = json.load(r).get("photos") or []
    if not photos:
        return None
    p = photos[0]
    return download(p["src"]["large2x"], dest), f"Pexels/{p.get('photographer', '')}"


def resolve_one(kind: str, val: str, it: dict, i: int, img_dir: Path) -> None:
    """Gắn 1 nguồn ảnh cho tin; lỗi thì raise để thử nguồn kế tiếp."""
    src_credit = f"Nguồn: {it['source_name']}"
    if kind == "input":
        f = next((p for p in [INPUT_DIR / val, *INPUT_DIR.rglob(val)] if p.is_file()), None)
        if not f:
            raise FileNotFoundError(f"không thấy input/{val}")
        out = img_dir / f"{i:02d}{f.suffix.lower()}"
        shutil.copy2(f, out)
        it["_img"] = f"assets/img/{out.name}"
        it["_credit"] = f"Ảnh: {it['image_credit']} · {src_credit}" if it.get("image_credit") else src_credit
    elif kind == "press":
        url = resolve_visuals_press_auto(it) if val in ("", "auto") else val
        out = download(url, img_dir / f"{i:02d}")
        if out.stat().st_size < 15_000:
            raise ValueError("ảnh bài gốc quá nhỏ (có thể là logo)")
        it["_img"] = f"assets/img/{out.name}"
        it["_credit"] = f"Ảnh: {it.get('image_credit') or it['source_name']}"
    elif kind == "ai":
        out = ai_image(val, img_dir / f"{i:02d}", seed=1000 + i)
        it["_img"] = f"assets/img/{out.name}"
        it["_ai"] = True
        it["_credit"] = f"Ảnh minh hoạ AI · {src_credit}"
    elif kind == "pexels":
        got = pexels(val, img_dir / f"{i:02d}")
        if not got:
            raise ValueError("chưa có PEXELS_API_KEY hoặc không tìm thấy ảnh")
        it["_img"] = f"assets/img/{got[0].name}"
        it["_credit"] = f"Ảnh: {got[1]} · {src_credit}"
    elif kind == "text":
        it["_text"], it["_credit"] = val, src_credit
    else:  # icon / map
        it["_icon"], it["_credit"] = ("pin" if kind == "map" else val), src_credit


def resolve_visuals(d: dict, img_dir: Path) -> list[str]:
    """Thứ tự thử ảnh mỗi tin: image (mặc định press:auto = ảnh thật bài gốc) → ai_prompt → icon theo chuyên mục."""
    notes = []
    for i, it in enumerate(d["items"], 1):
        chain = [str(it.get("image") or "press:auto")]
        if it.get("ai_prompt"):
            chain.append("ai:" + it["ai_prompt"])
        chain.append("icon:")
        for k, cand in enumerate(chain):
            kind, _, val = cand.partition(":")
            try:
                resolve_one(kind, val, it, i, img_dir)
                if k:
                    notes.append(f"tin {i}: dùng nguồn ảnh dự phòng → {cand[:60]}")
                break
            except Exception as e:
                notes.append(f"tin {i}: {cand[:40]} lỗi ({e})")
                for key in ("_img", "_ai", "_text", "_icon"):
                    it.pop(key, None)
    return notes


# ---------------------------------------------------------------- dựng
def timing(n: int) -> dict:
    item = min(MAX_ITEM_SECONDS, int((MAX_TOTAL_SECONDS - COVER_SECONDS - OUTRO_SECONDS) / n * 100) / 100)  # làm tròn xuống
    total = round(COVER_SECONDS + n * item + OUTRO_SECONDS, 2)
    return {"cover": COVER_SECONDS, "item": item, "outro": OUTRO_SECONDS, "total": total}


def build_project(d: dict, proj: Path) -> dict:
    if proj.exists():
        shutil.rmtree(proj)
    (proj / "assets" / "img").mkdir(parents=True)
    shutil.copytree(TEMPLATE_DIR / "fonts", proj / "assets" / "fonts")
    notes = resolve_visuals(d, proj / "assets" / "img")
    cover = dict(d["cover"])
    pick = str(cover.get("image", "item:1"))  # mặc định: ảnh tin 1 làm nền bìa; "icon" = không dùng ảnh
    if pick.startswith("item:"):
        k = int(pick[5:] or 1)
        src = d["items"][k - 1] if 1 <= k <= len(d["items"]) else {}
        if not src.get("_img"):  # tin chỉ định không có ảnh → lấy ảnh thật đầu tiên
            src = next((it for it in d["items"] if it.get("_img")), {})
        if src.get("_img"):
            cover["_img"] = src["_img"]
    elif pick.startswith("input:"):
        val = pick[6:]
        f = next((p for p in [INPUT_DIR / val, *INPUT_DIR.rglob(val)] if p.is_file()), None)
        if f:
            out = proj / "assets" / "img" / f"cover{f.suffix.lower()}"
            shutil.copy2(f, out)
            cover["_img"] = f"assets/img/{out.name}"
    t = timing(len(d["items"]))
    colors = {**DEFAULT_COLORS, **(d.get("colors") or {})}
    cfg = load_config()
    logo = ""
    logo_src = None
    if cfg.get("logo"):
        for base in (SKILL_DIR, REPO_DIR):
            p = base / cfg["logo"]
            if p.is_file():
                logo_src = p
                break
    if logo_src and logo_src.is_file():
        shutil.copy2(logo_src, proj / "assets" / f"logo{logo_src.suffix.lower()}")
        logo = f"assets/logo{logo_src.suffix.lower()}"
    data = {
        "region": d["region"], "province": d.get("province", ""), "brand": d.get("brand") or cfg.get("brand") or ["NEWS", "VIDEO"],
        "chip": d.get("chip", ""), "cover": cover, "outro": d["outro"], "outro_sub": d.get("outro_sub", "Nhà bạn có tin? Nhắn kênh, kênh đưa!"), "outro_question": d.get("outro_question", ""),
        "logo": logo, "timing": t,
        "items": [{k: v for k, v in it.items() if k in ("category", "label", "text", "_img", "_ai", "_text", "_icon", "_credit")}
                  for it in d["items"]],
    }
    html = (TEMPLATE_DIR / "index.html").read_text(encoding="utf-8")
    html = (html.replace("__DATA__", json.dumps(data, ensure_ascii=False).replace("</", "<\\/"))
                .replace("__DURATION__", str(t["total"]))
                .replace("__C_DARK__", colors["dark"]).replace("__C_MID__", colors["mid"])
                .replace("__C_LIGHT__", colors["light"]).replace("__C_ACCENT__", colors["accent"]))
    (proj / "index.html").write_text(html, encoding="utf-8")
    (proj / "hyperframes.json").write_text(json.dumps({"paths": {"assets": "assets"}, "media": {"autoProxy": True}}, indent=2), encoding="utf-8")
    (proj / "meta.json").write_text(json.dumps({"id": proj.parent.name, "name": proj.parent.name}), encoding="utf-8")
    for n in notes:
        print("  ·", n)
    return t


def run(cmd: list[str], cwd: Path) -> None:
    print("  $", " ".join(cmd[1:] if cmd[0].lower().endswith(("npx.cmd", "npx")) else cmd)[:160])
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        print(r.stdout[-3000:], r.stderr[-3000:], sep="\n")
        raise SystemExit(f"Lỗi khi chạy: {cmd[1:4]}")


def hf(*args: str) -> list[str]:
    cmd = shutil.which("hyperframes")
    if cmd:
        return [cmd, *args]
    npx = shutil.which("npx")
    if not npx:
        raise SystemExit("Không thấy hyperframes hoặc npx – cần cài Node.js (https://nodejs.org)")
    return [npx, "--yes", f"hyperframes@{HF_VERSION}", *args]


def ffmpeg() -> str:
    f = shutil.which("ffmpeg")
    if not f:
        raise SystemExit("Không thấy ffmpeg – cần cài ffmpeg")
    return f


def slide_times(n: int, t: dict) -> list[float]:
    ts = [t["cover"] - 0.3]
    ts += [round(t["cover"] + i * t["item"] + t["item"] - 0.3, 2) for i in range(n)]
    ts.append(round(t["total"] - 1.0, 2))
    return ts


def render_slides(proj: Path, out: Path, n: int, t: dict) -> list[Path]:
    snap = proj / "snapshots"
    times = slide_times(n, t)
    run(hf("snapshot", "--at", ",".join(map(str, times)), "--no-end", "-o", str(snap), "--describe", "false", "."), proj)
    shots = sorted(snap.glob("frame-*.png"), key=lambda p: int(re.search(r"frame-(\d+)", p.name).group(1)))
    slides_dir = out / "anh"
    if slides_dir.exists():
        shutil.rmtree(slides_dir)  # xoá ảnh cũ của lần dựng trước
    slides_dir.mkdir(parents=True, exist_ok=True)
    files = []
    for k, s in enumerate(shots, 1):
        dest = slides_dir / f"{k:02d}.png"
        shutil.copy2(s, dest)
        files.append(dest)
    return files


def slideshow(files: list[Path], t: dict, mp4: Path) -> None:
    durs = [t["cover"]] + [t["item"]] * (len(files) - 2) + [t["outro"]]
    lst = mp4.with_suffix(".txt")
    lines = []
    for f, du in zip(files, durs):
        lines += [f"file '{f.as_posix()}'", f"duration {du}"]
    lines.append(f"file '{files[-1].as_posix()}'")
    lst.write_text("\n".join(lines), encoding="utf-8")
    run([ffmpeg(), "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
         "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
         "-vf", "fps=30,format=yuv420p", "-c:v", "libx264", "-preset", "veryfast", "-threads", "0", "-crf", "20", "-c:a", "aac", "-t", str(t["total"]), str(mp4)], mp4.parent)
    lst.unlink()


def clean_tts_text(text: str) -> str:
    """Làm sạch text để edge-tts đọc tự nhiên tiếng Việt."""
    s = re.sub(r"\*\*(.+?)\*\*", r"\1", str(text))
    s = s.replace("•", ",").replace("–", " đến ").replace("—", ", ").replace("->", "")
    s = re.sub(r"(\d+)\s*h\s*(\d{1,2})\b", r"\1 giờ \2", s, flags=re.IGNORECASE)
    s = re.sub(r"(\d+)\s*h\b", r"\1 giờ", s, flags=re.IGNORECASE)
    s = re.sub(r"\bP\.\s*", "phường ", s)
    s = re.sub(r"\bQ\.\s*", "quận ", s)
    s = re.sub(r"\bTT\.\s*", "thị trấn ", s)
    s = re.sub(r"\bQL(\d+)", r"quốc lộ \1", s)
    s = re.sub(r"\bCSGT\b", "cảnh sát giao thông", s)
    s = re.sub(r"\bUBND\b", "ủy ban nhân dân", s)
    s = re.sub(r"\bĐH\b", "đại học", s)
    s = re.sub(r"\bTP\.HCM\b", "thành phố Hồ Chí Minh", s)
    s = re.sub(r"\bEVNCPC\b", "điện lực miền Trung", s)
    s = re.sub(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", r"\1 tháng \2 năm \3", s)
    s = re.sub(r"\b(\d{1,2})/(\d{1,2})\b", r"\1 tháng \2", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def audio_duration(path: Path) -> float:
    ffprobe = shutil.which("ffprobe") or str(Path(ffmpeg()).with_name("ffprobe.exe"))
    res = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        capture_output=True, text=True, check=True,
    )
    return float(res.stdout.strip())


def build_video_with_tts(
    d: dict,
    files: list[Path],
    out: Path,
    mp4: Path,
    voice: str = "vi-VN-NamMinhNeural",
    rate: str = "+18%",
    max_items: int | None = None,
    max_total: float = 59.0,
) -> tuple[float, int]:
    """Ghép bộ slide ảnh + giọng đọc edge-tts từng slide → 1 video 9:16 ≤ max_total giây
    (dùng đăng chéo Facebook Reels + YouTube Shorts, KHÔNG nhúng nhạc bản quyền)."""
    import asyncio
    try:
        import edge_tts
    except ImportError as e:
        raise SystemExit("Chưa cài edge-tts. Chạy: py -X utf8 -m pip install edge-tts") from e

    items = d["items"]
    if max_items is not None and max_items > 0:
        selected_indices = list(range(min(len(items), max_items)))
    else:
        selected_indices = list(range(len(items)))

    cover = d.get("cover") or {}
    tts_dir = out / "_tts"
    if tts_dir.exists():
        shutil.rmtree(tts_dir)
    tts_dir.mkdir(parents=True, exist_ok=True)

    async def synth_one(text: str, dest: Path) -> None:
        cleaned = clean_tts_text(text)
        last_err: Exception | None = None
        for attempt in range(4):
            try:
                use_voice = voice if attempt < 2 else (
                    "vi-VN-HoaiMyNeural" if voice == "vi-VN-NamMinhNeural" else "vi-VN-NamMinhNeural"
                )
                comm = edge_tts.Communicate(cleaned, voice=use_voice, rate=rate)
                await comm.save(str(dest))
                if dest.exists() and dest.stat().st_size > 500:
                    return
            except Exception as e:
                last_err = e
                await asyncio.sleep(1.5 * (attempt + 1))
        raise RuntimeError(f"edge-tts lỗi sau 4 lần thử cho câu: {cleaned[:60]}… ({last_err})")

    async def synth_all(scripts: list[str]) -> list[Path]:
        paths = []
        for idx, txt in enumerate(scripts):
            p = tts_dir / f"seg_{idx:02d}.mp3"
            await synth_one(txt, p)
            paths.append(p)
            await asyncio.sleep(0.35)
        return paths

    # Tạo danh sách câu đọc & slide tương ứng; nếu quá max_total thì tự cắt bớt tin cuối
    def make_scripts(idxs: list[int]) -> tuple[list[Path], list[str]]:
        slide_paths = [files[0]] + [files[i + 1] for i in idxs] + [files[-1]]
        buoi = str(d.get("session") or "").lower()
        buoi_text = {"sang": "sáng nay", "trua": "trưa nay", "chieu": "chiều nay", "toi": "tối nay"}.get(buoi, "hôm nay")
        # Tự nhận câu dẫn mở đầu/kết thúc tùy chỉnh từ JSON nếu có
        intro = d.get("tts_intro") or f"Mời các bạn đến với bản tin Quy Nhơn 24 giờ qua trong {buoi_text} như sau."
        outro_tts = d.get("tts_outro") or "Mời các bạn vào kênh để đọc tin tức nhiều hơn."
        scripts = [intro]
        for k, i in enumerate(idxs, 1):
            scripts.append(f"Tin {k}. {items[i]['text']}")
        scripts.append(outro_tts)
        return slide_paths, scripts

    slide_paths, scripts = make_scripts(selected_indices)
    print(f"  · Tạo giọng đọc AI ({voice}, tốc độ {rate}) cho {len(scripts)} slide…")
    seg_mp3s = asyncio.run(synth_all(scripts))
    durs = [round(max(2.0, audio_duration(p) + 0.25), 2) for p in seg_mp3s]
    total = sum(durs)

    # Nếu tổng > max_total giây (mặc định 59s cho YT Shorts), tự rút gọn bớt tin cuối cho vừa khít
    while total > max_total and len(selected_indices) > 3:
        selected_indices = selected_indices[:-1]
        slide_paths, scripts = make_scripts(selected_indices)
        seg_mp3s = [seg_mp3s[0]] + seg_mp3s[1:1 + len(selected_indices)] + [seg_mp3s[-1]]
        durs = [durs[0]] + durs[1:1 + len(selected_indices)] + [durs[-1]]
        total = sum(durs)
        print(f"  · Tự rút gọn còn {len(selected_indices)} tin để vừa ≤ {max_total:.0f}s (hiện {total:.1f}s)")

    # Ghép từng đoạn (ảnh tĩnh + audio mp3 của slide đó) rồi nối lại
    seg_mp4s: list[Path] = []
    ff = ffmpeg()
    for idx, (img, mp3, du) in enumerate(zip(slide_paths, seg_mp3s, durs)):
        seg_out = tts_dir / f"seg_{idx:02d}.mp4"
        run([
            ff, "-y", "-loglevel", "error",
            "-loop", "1", "-framerate", "30", "-i", str(img),
            "-i", str(mp3),
            "-vf", "scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2,format=yuv420p",
            "-af", "apad",
            "-t", f"{du:.2f}",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
            "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "128k",
            "-shortest",
            str(seg_out),
        ], out)
        seg_mp4s.append(seg_out)

    lst = tts_dir / "concat.txt"
    lst.write_text("\n".join(f"file '{p.as_posix()}'" for p in seg_mp4s), encoding="utf-8")
    run([
        ff, "-y", "-loglevel", "error",
        "-f", "concat", "-safe", "0", "-i", str(lst),
        "-c", "copy", "-movflags", "+faststart",
        str(mp4),
    ], out)
    # Dọn file tạm _tts
    shutil.rmtree(tts_dir, ignore_errors=True)
    return round(total, 1), len(selected_indices)


def add_music(video: Path, music: Path, start: float, total: float, out: Path) -> None:
    fade_at = max(0.0, total - 2.5)
    run([ffmpeg(), "-y", "-loglevel", "error", "-i", str(video), "-ss", str(start), "-stream_loop", "-1", "-i", str(music),
         "-map", "0:v", "-map", "1:a", "-c:v", "copy",
         "-af", f"afade=t=in:d=0.6,afade=t=out:st={fade_at}:d=2.5,volume=0.8", "-c:a", "aac", "-t", str(total), str(out)], out.parent)


def write_caption(d: dict, out: Path) -> None:
    tags = " ".join(d.get("hashtags") or [])
    src = "\n".join(f"- {it['source_name']}: {it['source']}" for it in d["items"])
    cap = d["caption"]
    txt = (f"=== TIKTOK ===\n{cap['tiktok']}\n{tags}\n\n=== YOUTUBE SHORTS ===\n{cap['youtube']}\n{tags}\n\n"
           f"=== FACEBOOK ===\n{cap['facebook']}\n{tags}\n\n=== NGUỒN ===\n{src}\n")
    if d.get("pin_comment"):
        txt += f"\n=== BÌNH LUẬN GHIM (đăng xong tự bình luận rồi ghim) ===\n{d['pin_comment']}\n"
    if d.get("needs_review"):
        txt += "\n=== CẦN DUYỆT ===\n" + "\n".join(f"- {r}" for r in d["needs_review"]) + "\n"
    (out / "caption.txt").write_text(txt, encoding="utf-8")


def sync_to_cloud(out: Path, conf: dict) -> Path | None:
    sync_cfg = conf.get("cloud_sync", {})
    if not sync_cfg.get("enabled", True):
        return None

    target = sync_cfg.get("target_dir")
    user_home = Path.home()
    dest_base = None

    if target:
        tp = Path(target)
        if tp.is_absolute():
            dest_base = tp
        else:
            dest_base = user_home / target

    if not dest_base or not dest_base.parent.exists():
        for cand in [
            Path("G:/My Drive/BanTinQuyNhon"),
            user_home / "Google Drive" / "BanTinQuyNhon",
            user_home / "OneDrive" / "BanTinQuyNhon",
            user_home / "iCloudDrive" / "BanTinQuyNhon",
        ]:
            if cand.parent.exists():
                dest_base = cand
                break

    if not dest_base:
        return None

    try:
        dest_base.mkdir(parents=True, exist_ok=True)
        dest_folder = dest_base / out.name
        if dest_folder.exists():
            shutil.rmtree(dest_folder)
        dest_folder.mkdir(parents=True, exist_ok=True)

        for item in out.iterdir():
            if item.name == "_project":
                continue
            if item.is_dir():
                shutil.copytree(item, dest_folder / item.name)
            else:
                shutil.copy2(item, dest_folder / item.name)
        return dest_folder
    except Exception as e:
        print(f"  ⚠ Lỗi đồng bộ Cloud Sync ({dest_base}): {e}")
        return None



def cleanup_old_files(ref_date_str: str | None = None, keep_days: int = 3) -> None:
    """Tự động xóa các bản tin, dữ liệu quét và thư mục đầu ra trước đó hơn `keep_days` ngày (mặc định 3 ngày),
    đồng thời dọn bỏ các file/thư mục video cũ vì kênh chỉ dùng chế độ ảnh cuộn (Photo Mode)."""
    import datetime

    try:
        ref = datetime.date.fromisoformat(ref_date_str[:10]) if ref_date_str else datetime.date.today()
    except Exception:
        ref = datetime.date.today()
    cutoff = ref - datetime.timedelta(days=keep_days)
    removed_count = 0

    def parse_item_date(name: str) -> datetime.date | None:
        m8 = re.match(r"^(\d{4})(\d{2})(\d{2})\b", name)
        if m8:
            try:
                return datetime.date(int(m8.group(1)), int(m8.group(2)), int(m8.group(3)))
            except ValueError:
                return None
        m10 = re.match(r"^(\d{4})-(\d{2})-(\d{2})\b", name)
        if m10:
            try:
                return datetime.date(int(m10.group(1)), int(m10.group(2)), int(m10.group(3)))
            except ValueError:
                return None
        return None

    # 1. Dọn data/output/ (xóa bản cũ > 3 ngày; giữ lại bản -video còn mới để đăng FB Reels / YT Shorts)
    if OUTPUT_DIR.exists():
        for p in list(OUTPUT_DIR.iterdir()):
            if p.name == "demo":
                continue
            d_item = parse_item_date(p.name)
            if d_item and d_item < cutoff:
                shutil.rmtree(p, ignore_errors=True)
                removed_count += 1

    # 2. Dọn data/scan/ (xóa file scan JSON > 3 ngày)
    scan_dir = REPO_DIR / "data" / "scan"
    if scan_dir.exists():
        for p in list(scan_dir.glob("*.json")):
            d_item = parse_item_date(p.stem)
            if d_item and d_item < cutoff:
                p.unlink(missing_ok=True)
                removed_count += 1

    # 3. Dọn skills/ban-tin/inbox/ (xóa kịch bản JSON > 3 ngày trên máy; lịch sử vẫn còn trên Git)
    inbox_dir = SKILL_DIR / "inbox"
    if inbox_dir.exists():
        for p in list(inbox_dir.glob("*.json")):
            d_item = parse_item_date(p.stem)
            if d_item and d_item < cutoff:
                p.unlink(missing_ok=True)
                removed_count += 1

    # 4. Dọn thư mục Cloud Sync (BanTinQuyNhon) nếu có
    user_home = Path.home()
    for cand in [
        Path("G:/My Drive/BanTinQuyNhon"),
        user_home / "Google Drive" / "BanTinQuyNhon",
        user_home / "OneDrive" / "BanTinQuyNhon",
        user_home / "iCloudDrive" / "BanTinQuyNhon",
    ]:
        if cand.exists() and cand.is_dir():
            for p in list(cand.iterdir()):
                d_item = parse_item_date(p.name)
                if (p.is_dir() and p.name.endswith("-video")) or (d_item and d_item < cutoff):
                    shutil.rmtree(p, ignore_errors=True)

    if removed_count:
        print(f"🧹 Đã tự động dọn dẹp {removed_count} bản tin/dữ liệu cũ (trước {cutoff.isoformat()}) & file video cũ.")


# ---------------------------------------------------------------- meta (ngày đăng, ảnh bài gốc)
def fetch_html(url: str) -> tuple[str, str]:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/140.0",
                                               "Accept-Language": "vi-VN,vi;q=0.9"})
    with urllib.request.urlopen(req, timeout=12) as r:
        raw, final = r.read(), r.geturl()
    if raw[:2] == bytes([0x1F, 0x8B]):  # gzip
        raw = gzip.decompress(raw)
    return final, raw.decode("utf-8", errors="replace")


def page_meta(url: str) -> dict:
    final, html = fetch_html(url)

    def meta(*names):
        for n in names:
            m = re.search(rf'<meta[^>]+(?:property|name|itemprop)=["\']{re.escape(n)}["\'][^>]*content=["\']([^"\']+)', html, re.I) \
                or re.search(rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]*(?:property|name|itemprop)=["\']{re.escape(n)}["\']', html, re.I)
            if m:
                return m.group(1).strip()
        return ""

    published = meta("article:published_time", "datePublished", "pubdate", "publishdate", "dc.date.issued")
    if not published:
        m = re.search(r'"datePublished"\s*:\s*"([^"]+)"', html)
        published = m.group(1) if m else ""
    title = meta("og:title") or (re.search(r"<title>(.*?)</title>", html, re.S | re.I) or [None, ""])[1].strip()
    return {"url": final, "published": published, "title": unescape(title), "image": unescape(meta("og:image")),
            "site": unescape(meta("og:site_name")), "description": unescape(meta("og:description", "description"))}


def resolve_visuals_press_auto(it: dict) -> str:
    img = page_meta(it["source"]).get("image")
    if not img:
        raise ValueError("bài gốc không có ảnh đại diện (og:image)")
    return img


def secret(name: str) -> str | None:
    if os.environ.get(name):
        return os.environ[name]
    env = REPO_DIR / "config" / "secrets.env"
    if env.exists():
        m = re.search(rf"^{name}=(.+)$", env.read_text(encoding="utf-8"), re.M)
        return m.group(1).strip() if m else None
    return None


def ai_image(prompt: str, dest: Path, seed: int) -> Path:
    """Ảnh minh hoạ AI miễn phí (Pollinations). Không key: ~1 ảnh/30 giây → tự chờ + thử lại.
    Ảnh đã tạo được lưu ở data/cache/ai/ nên dựng lại không phải tạo lại."""
    import hashlib
    import time
    import urllib.error

    full = prompt + ", photorealistic, natural light, no text, no watermark"
    cache = REPO_DIR / "data" / "cache" / "ai" / (hashlib.sha1(f"{full}|{seed}".encode()).hexdigest()[:16] + ".jpg")
    if cache.exists():
        out = dest.with_suffix(".jpg")
        shutil.copy2(cache, out)
        return out
    url = f"https://image.pollinations.ai/prompt/{urllib.parse.quote(full)}?width=1280&height=1024&nologo=true&seed={seed}"
    headers = {"User-Agent": "Mozilla/5.0"}
    token = secret("POLLINATIONS_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    for attempt in range(10):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=180) as r:
                data = r.read()
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_bytes(data)
            out = dest.with_suffix(".jpg")
            out.write_bytes(data)
            return out
        except urllib.error.HTTPError as e:
            if e.code not in (402, 429, 500, 502, 503) or attempt == 9:
                raise
            print(f"    … dịch vụ ảnh AI bận (lỗi {e.code}), chờ 20 giây rồi thử lại ({attempt + 1}/9)", flush=True)
            time.sleep(20)
    raise RuntimeError("không tạo được ảnh AI")



# ---------------------------------------------------------------- scan (thu tin đúng ngày từ nguồn)
def norm(t: str) -> str:
    t = unicodedata.normalize("NFD", t.replace("đ", "d").replace("Đ", "D"))
    return "".join(c for c in t if unicodedata.category(c) != "Mn").lower()


def scan(date: str, out_json: Path | None, since: str | None = None) -> None:
    from concurrent.futures import ThreadPoolExecutor

    cfg = load_config()
    sources = cfg.get("sources") or []
    if not sources:
        raise SystemExit('Chưa có "sources" trong config/ban-tin.json')
    keys = [norm(k) for k in cfg.get("region_keywords") or [cfg.get("region", "")] if k]
    links: dict[str, dict] = {}
    for src in sources:
        try:
            base, html = fetch_html(src["url"])
        except Exception as e:
            print(f"  ✗ không đọc được {src['name']}: {e}")
            continue
        found = []
        for href in re.findall(r'href="([^"#]+)"', html):
            url = urllib.parse.urljoin(base, href)
            m = re.search(src["pattern"], url)
            if m and url not in links:
                found.append((int(m.group(1)), url))
        found = sorted(set(found), reverse=True)[: src.get("max", 40)]
        for _, url in found:
            links[url] = src
        print(f"  · {src['name']}: {len(found)} bài mới nhất")

    def one(url):
        try:
            return url, page_meta(url)
        except Exception:
            return url, None

    import datetime as _dt
    vn = _dt.timezone(_dt.timedelta(hours=7))
    now = _dt.datetime.now(vn)
    end = now if date == now.date().isoformat() else _dt.datetime.fromisoformat(date + "T23:59:59+07:00")
    start = end - _dt.timedelta(hours=24)  # "24h qua" = 24 giờ tính lùi từ lúc quét
    if since:  # người dùng chọn mốc riêng (vd. chưa đăng bản nào từ hôm qua)
        start = _dt.datetime.fromisoformat(since if "T" in since else since + "T00:00")
        if start.tzinfo is None:
            start = start.replace(tzinfo=vn)

    def in_window(pub: str) -> bool:
        try:
            t = _dt.datetime.fromisoformat(pub.strip().replace("Z", "+00:00"))
            if t.tzinfo is None:
                t = t.replace(tzinfo=vn)
            return start <= t <= end
        except ValueError:
            return pub.startswith(date)

    rows = []
    with ThreadPoolExecutor(16) as ex:
        for url, m in ex.map(one, links):
            if not m or not m["published"] or not in_window(m["published"]):
                continue
            src = links[url]
            text = norm(f"{m['title']} {m['description']}")
            match = src.get("region_search", False) or any(k in text for k in keys)
            rows.append({"published": m["published"], "source": src["name"], "title": m["title"], "url": url,
                         "image": m["image"], "description": m["description"], "region_match": match})
    # gộp tin trùng giữa các nguồn (ưu tiên link báo gốc hơn Báo Mới)
    best: dict[str, dict] = {}
    for r in rows:
        key = norm(r["title"])[:70]
        cur = best.get(key)
        if not cur or ("baomoi.com" in cur["url"] and "baomoi.com" not in r["url"]):
            if cur:
                r["region_match"] = r["region_match"] or cur["region_match"]
            best[key] = r
    # gộp thêm link người dùng định sẵn trong config (nếu có)
    user_rows = []
    for u in cfg.get("user_links") or []:
        if not u or not str(u).startswith("http"):
            continue
        try:
            m = page_meta(u)
            if m:
                user_rows.append({"published": m["published"] or now.isoformat(), "source": f"[BẠN GỬI] {m['site']}",
                                  "title": m["title"], "url": u, "image": m["image"], "description": m["description"],
                                  "region_match": True, "from_user": True})
        except Exception as e:
            print(f"  ⚠ Lỗi đọc link bạn gửi {u}: {e}")
    rows = user_rows + list(best.values())
    rows.sort(key=lambda r: (not r.get("from_user", False), not r["region_match"], r["published"]))
    print()
    print(f"TIN TỪ {start:%d/%m %H:%M} → {end:%d/%m %H:%M}: {len(rows)} bài ({sum(r['region_match'] for r in rows)} có từ khoá khu vực / bạn gửi)")
    print()
    for r in rows:
        flag = "★" if r.get("from_user") else ("✓" if r["region_match"] else " ")
        pub = r.get("published", "")
        t_str = f"{pub[8:10]}/{pub[5:7]} {pub[11:16]}" if len(pub) >= 16 else "              "
        print(f"{flag} {t_str} | {r['source'][:14]:14} | {r['title'][:95]}")
        print(f"                           {r['url']}{'' if r['image'] else '   (KHÔNG có ảnh → cần ai_prompt)'}")
    if out_json:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nĐã lưu: {out_json}")
    print("\n★ = link bạn lưu trong config. ✓ = có từ khoá khu vực. Vẫn phải mở bài gốc kiểm tra địa bàn.")

# ---------------------------------------------------------------- main
def main() -> None:
    ap = argparse.ArgumentParser(description="Dựng bản tin ảnh lướt / video từ file JSON")
    ap.add_argument("command", choices=["scan", "check", "render", "meta"])
    ap.add_argument("json", nargs="?", help="file bản tin JSON (check/render)")
    ap.add_argument("urls", nargs="*", help="(meta) các link bài báo cần xem ngày đăng + ảnh")
    ap.add_argument("--mode", choices=["anh", "video", "ca-hai"], help="anh (mặc định) | video (kèm giọng đọc edge-tts) | ca-hai (xuất cả bộ ảnh + video FB Reels/YT Shorts)")
    ap.add_argument("--voice", default="vi-VN-NamMinhNeural", help="(video) giọng đọc edge-tts: vi-VN-NamMinhNeural | vi-VN-HoaiMyNeural")
    ap.add_argument("--rate", default="+18%", help="(video) tốc độ đọc edge-tts, vd. +15%%, +20%%")
    ap.add_argument("--max-video-items", type=int, default=0, help="(video) giới hạn số tin trong video (0 = tự căn vừa ≤ 59s)")
    ap.add_argument("--max-seconds", type=float, default=59.0, help="(video) thời lượng tối đa video (mặc định 59s cho YT Shorts)")
    ap.add_argument("--no-tts", action="store_true", help="(video) dùng HyperFrames không giọng đọc như cũ")
    ap.add_argument("--out", type=Path, help="thư mục kết quả (mặc định data/output/<tên>-<chế độ>)")
    ap.add_argument("--preview-music", type=Path, help="file nhạc chỉ để XEM THỬ (không dùng để đăng)")
    ap.add_argument("--music-start", type=float, help="giây bắt đầu trong file nhạc xem thử")
    ap.add_argument("--no-preview-music", action="store_true", help="không làm bản xem thử có nhạc")
    ap.add_argument("--date", help="(scan) ngày YYYY-MM-DD, mặc định hôm nay")
    ap.add_argument("--since", help="(scan) lấy tin từ mốc này thay vì 24h, vd. 2026-10-03 hoặc 2026-10-04T12:00")
    a = ap.parse_args()
    if a.command == "scan":
        import datetime
        date = a.date or datetime.date.today().isoformat()
        cleanup_old_files(date, keep_days=3)
        scan(date, REPO_DIR / "data" / "scan" / f"{date}.json", a.since)
        return
    if a.command == "meta":
        for u in [str(a.json), *a.urls]:
            try:
                m = page_meta(u)
                print(f"{m['published'] or '?':27} | {m['site'][:16]:16} | {m['title'][:90]}")
                print(f"{'':27}   {m['url']}")
                print(f"{'':27}   ảnh: {m['image'][:110]}")
            except Exception as e:
                print(f"LỖI {u}: {e}")
        return
    if not a.json:
        ap.error("cần đường dẫn file JSON")
    a.json = Path(a.json).resolve()
    pm = load_config().get("preview_music") or {}
    if not a.preview_music and not a.no_preview_music and pm.get("file"):
        for base in (SKILL_DIR, REPO_DIR):
            p = base / pm["file"]
            if p.is_file():
                a.preview_music = p
                break
    if a.music_start is None:
        a.music_start = float(pm.get("start", 0)) if a.preview_music else 0.0
    if a.preview_music:
        a.preview_music = a.preview_music.resolve()
        if not a.preview_music.is_file():
            raise SystemExit(f"Không thấy file nhạc: {a.preview_music}")
    if a.out:
        a.out = a.out.resolve()

    d = json.loads(a.json.read_text(encoding="utf-8"))
    errors, warnings = validate(d)
    for w in warnings:
        print("  ⚠", w)
    if errors:
        print("JSON CHƯA HỢP LỆ:")
        for e in errors:
            print("  ✗", e)
        raise SystemExit(1)
    mode = a.mode or d.get("output") or load_config().get("default_output") or "anh"
    cleanup_old_files(d.get("date"), keep_days=3)
    n = len(d["items"])
    t = timing(n)
    print(f"✓ JSON hợp lệ: {n} tin · chế độ {mode} · {t['item']}s/tin · tổng {t['total']}s")
    if a.command == "check":
        return

    out = a.out or OUTPUT_DIR / f"{a.json.stem}-{'anh' if mode == 'ca-hai' else mode}"
    out.mkdir(parents=True, exist_ok=True)
    proj = out / "_project"
    if mode == "anh":
        for old in out.glob("*.mp4"):  # xoá video cũ, tránh lẫn bản
            old.unlink()
        print("1/2 Chuẩn bị mẫu + ảnh…")
        build_project(d, proj)
        print("2/2 Chụp ảnh từng trang (chế độ ảnh lướt - không tạo file video)…")
        render_slides(proj, out, n, t)
    elif mode == "ca-hai":
        print("1/3 Chuẩn bị mẫu + ảnh…")
        build_project(d, proj)
        print("2/3 Chụp ảnh từng trang (TikTok Photo Mode + Facebook Album)…")
        files = render_slides(proj, out, n, t)
        import datetime
        stamp = datetime.datetime.now().strftime("%Hh%M")
        mp4 = out / f"{a.json.stem}_{stamp}-reels-shorts.mp4"
        print("3/3 Dựng video dọc 9:16 kèm giọng đọc AI (FB Reels + YT Shorts)…")
        dur, used_n = build_video_with_tts(
            d, files, out, mp4,
            voice=a.voice, rate=a.rate,
            max_items=(a.max_video_items or None),
            max_total=a.max_seconds,
        )
        print(f"  ✓ Video sẵn sàng: {mp4.name} ({used_n} tin · {dur}s · giọng {a.voice} · không nhúng nhạc bản quyền)")
    else:
        print("1/3 Chuẩn bị mẫu + ảnh…")
        build_project(d, proj)
        import datetime
        stamp = datetime.datetime.now().strftime("%Hh%M")
        if a.no_tts:
            mp4 = out / f"{a.json.stem}_{stamp}.mp4"
            print("2/3 Render video (HyperFrames, không giọng đọc)…")
            run(hf("render", "-o", str(mp4)), proj)
            print("3/3 Xong render.")
            if a.preview_music:
                add_music(mp4, a.preview_music, a.music_start, t["total"], out / f"{a.json.stem}_{stamp}-XEM-THU-co-nhac.mp4")
        else:
            print("2/3 Chụp ảnh các slide…")
            files = render_slides(proj, out, n, t)
            mp4 = out / f"{a.json.stem}_{stamp}-reels-shorts.mp4"
            print("3/3 Dựng video dọc 9:16 kèm giọng đọc AI (FB Reels + YT Shorts)…")
            dur, used_n = build_video_with_tts(
                d, files, out, mp4,
                voice=a.voice, rate=a.rate,
                max_items=(a.max_video_items or None),
                max_total=a.max_seconds,
            )
            print(f"  ✓ Video sẵn sàng: {mp4.name} ({used_n} tin · {dur}s · giọng {a.voice} · không nhúng nhạc bản quyền)")
    write_caption(d, out)
    print(f"\nKẾT QUẢ: {out}")
    for p in sorted(out.iterdir()):
        if p.name != "_project":
            print("  -", p.name + ("/" if p.is_dir() else ""))
    synced = sync_to_cloud(out, load_config())
    if synced:
        print(f"\n📲 ĐÃ ĐỒNG BỘ SANG ĐIỆN THOẠI (CLOUD SYNC): {synced}")



if __name__ == "__main__":
    main()
