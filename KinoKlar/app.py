import ctypes
from ctypes import wintypes
import json
import math
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socketserver import ThreadingMixIn
from urllib.parse import unquote, urlparse

APP_NAME = "KinoKlar"
APP_AUTHOR = "Gilbert"
APP_DIR = Path(__file__).resolve().parent
ASSETS_DIR = APP_DIR / "assets"
SUBTITLES_ROOT = APP_DIR.parent
DEFAULT_SOURCES_DIR = SUBTITLES_ROOT / "Sources"
DEFAULT_OUTPUT_DIR = SUBTITLES_ROOT / "Output"
CONFIG_PATH = APP_DIR / "config.json"
UI_PATH = APP_DIR / "ui.html"
ICON_ICO_PATH = ASSETS_DIR / "kinoklar.ico"
ICON_PNG_256 = ASSETS_DIR / "kinoklar_256.png"
ICON_PNG_512 = ASSETS_DIR / "kinoklar_logo.png"

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta"
MAX_CUES_PER_CHUNK = 220

# ASS BGR hex colors (high contrast on dark outline)
SLOT_COLORS = [
    "&H78E6FF&",  # Slot 0: Warm Yellow (#FFE678)
    "&HFFE87C&",  # Slot 1: Soft Cyan   (#7CE8FF)
    "&HB0F59B&",  # Slot 2: Soft Mint   (#9BF5B0)
]
WHITE = "&HFFFFFF&"
SEP_COLOR = "&HB8B8B8&"

DE_MARKERS = {"ich", "nicht", "und", "die", "der", "das", "sie", "wir", "ist", "ein", "eine", "auf", "mit", "zu"}
FR_MARKERS = {"je", "pas", "les", "des", "une", "est", "que", "qui", "vous", "nous", "dans", "pour", "avec", "sur"}

LEVEL_GUIDANCE = {
    "A2": (
        "Target level: A2 (elementary). Gloss most B1+ and harder A2 vocabulary, idioms, and separable verbs "
        "(aim to omit ~20-25% of very simple A1 lines; 1-3 glosses on most other lines)."
    ),
    "A2-B1": (
        "Target level: A2-B1 (lower intermediate). Skip basic A1/A2 vocabulary and French cognates; "
        "omit ~30-40% of easy lines and give 1-2 glosses on typical lines (max 3 on dense lines)."
    ),
    "B1": (
        "Target level: B1 (intermediate). Skip all A1/A2 and common B1 words plus French cognates; "
        "omit ~45-55% of cues and focus only on B2+ nouns, idioms, domain terms, and tricky separable verbs."
    ),
    "B2": (
        "Target level: B2 (upper intermediate). Gloss only rare/C1+ words, slang, legal/forensic terms, "
        "subtle idioms, and confusing phrasing; omit ~60-70% of cues."
    ),
}

JOBS = {}
JOBS_LOCK = threading.Lock()
LAST_HEARTBEAT = time.time()
SHUTDOWN_REQUESTED = False


def load_config() -> dict:
    defaults = {
        "api_key": "",
        "model": "",
        "level": "A2-B1",
        "mode": "gloss",
        "font_scale": "medium",
        "output_dir": str(DEFAULT_OUTPUT_DIR),
        "sources_dir": str(DEFAULT_SOURCES_DIR),
    }
    if CONFIG_PATH.exists():
        try:
            saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            defaults.update({k: v for k, v in saved.items() if v is not None})
        except Exception:
            pass
    return defaults


def save_config(updates: dict) -> dict:
    cfg = load_config()
    for k in ("model", "level", "mode", "font_scale", "output_dir", "sources_dir"):
        if k in updates and updates[k] is not None:
            cfg[k] = str(updates[k]).strip()
    if "api_key" in updates and updates["api_key"] is not None:
        raw = str(updates["api_key"]).strip()
        if raw == "" or not raw.startswith("••"):
            cfg["api_key"] = raw
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    return cfg


def mask_key(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 10:
        return "••••••••"
    return f"{key[:6]}••••••{key[-4:]}"


def decode_bytes_smart(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def clean_srt_line(line: str) -> str:
    line = re.sub(r"<[^>]+>", "", line)
    line = re.sub(r"\{\\[^}]+\}", "", line)
    line = line.replace("{", "｛").replace("}", "｝")
    return line.strip()


def ts_to_ms(t: str) -> int:
    h, m, s, ms = map(int, re.split(r"[:,]", t))
    return ((h * 3600 + m * 60 + s) * 1000) + ms


def srt_ts_to_ass(t: str) -> str:
    h, m, s, ms = map(int, re.split(r"[:,]", t))
    total_cs = round((h * 3600 + m * 60 + s) * 100 + ms / 10)
    cs = total_cs % 100
    total_s = total_cs // 100
    sec = total_s % 60
    total_m = total_s // 60
    minute = total_m % 60
    hour = total_m // 60
    return f"{hour}:{minute:02d}:{sec:02d}.{cs:02d}"


def parse_srt_text(text: str):
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n\s*\n", text.strip())
    cues = []
    ts_re = re.compile(r"^\d{2}:\d{2}:\d{2}[,.]\d{3}\s*-->\s*\d{2}:\d{2}:\d{2}[,.]\d{3}")
    seq = 1
    for b in blocks:
        lines = [l.strip() for l in b.split("\n") if l.strip()]
        if len(lines) < 2:
            continue
        ts_idx = None
        for i, l in enumerate(lines[:2]):
            if ts_re.match(l):
                ts_idx = i
                break
        if ts_idx is None:
            continue
        ts_raw = lines[ts_idx].replace(".", ",")
        m = re.match(r"^(\d{2}:\d{2}:\d{2},\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2},\d{3})", ts_raw)
        if not m:
            continue
        start_s, end_s = m.group(1), m.group(2)
        body = [clean_srt_line(l) for l in lines[ts_idx + 1 :]]
        body = [l for l in body if l]
        if not body:
            continue
        cues.append(
            {
                "id": seq,
                "start": start_s,
                "end": end_s,
                "start_ms": ts_to_ms(start_s),
                "end_ms": ts_to_ms(end_s),
                "lines": body,
            }
        )
        seq += 1
    return cues


def detect_lang_from_file(path: Path) -> str:
    name = path.stem.lower()
    if re.search(r"(?:^|[._\-\s\[(])(de|deu|ger|german|deutsch)(?:$|[._\-\s\])])", name):
        return "de"
    if re.search(r"(?:^|[._\-\s\[(])(fr|fra|fre|french|français|francais)(?:$|[._\-\s\])])", name):
        return "fr"
    cues = parse_srt_text(decode_bytes_smart(path.read_bytes()))[:60]
    sample = " ".join(" ".join(c["lines"]) for c in cues).lower()
    words = re.findall(r"[a-zäöüßéèêàç]+", sample)
    de_score = sum(1 for w in words if w in DE_MARKERS) + sum(1 for ch in sample if ch in "äöüß") * 2
    fr_score = sum(1 for w in words if w in FR_MARKERS) + sum(1 for ch in sample if ch in "éèêàç") * 2
    return "de" if de_score >= fr_score else "fr"


def base_episode_stem(filename: str) -> str:
    stem = Path(filename).stem
    stem = re.sub(r"[._\-\s]?(de|deu|ger|german|deutsch|fr|fra|fre|french)$", "", stem, flags=re.IGNORECASE)
    return stem.strip("._- ") or Path(filename).stem


def align_french_reference(de_cues, fr_cues):
    if not fr_cues:
        return ["" for _ in de_cues]
    if len(de_cues) == len(fr_cues) and all(
        abs(a["start_ms"] - b["start_ms"]) <= 150 for a, b in zip(de_cues[:20], fr_cues[:20])
    ):
        return [" / ".join(c["lines"]) for c in fr_cues]

    refs = []
    j = 0
    n = len(fr_cues)
    for d in de_cues:
        ds, de_end = d["start_ms"], d["end_ms"]
        while j < n and fr_cues[j]["end_ms"] < ds - 400:
            j += 1
        matched = []
        k = j
        while k < n and fr_cues[k]["start_ms"] <= de_end + 400:
            ov = min(de_end, fr_cues[k]["end_ms"]) - max(ds, fr_cues[k]["start_ms"])
            if ov > 0 or abs(fr_cues[k]["start_ms"] - ds) <= 350:
                matched.append(" / ".join(fr_cues[k]["lines"]))
            k += 1
        refs.append(" | ".join(matched[:2]))
    return refs


def score_model_for_free_flash(model_id: str) -> tuple:
    low = model_id.lower()
    bad = ("tts", "image", "audio", "video", "embed", "aqa", "imagen", "veo", "robotics", "computer", "live", "nano")
    if any(b in low for b in bad):
        return (99, low)
    ver_nums = [int(x) for x in re.findall(r"\d+", low)]
    ver_sort = tuple(-v for v in ver_nums[:2]) if ver_nums else (0, 0)
    if "flash" in low and "lite" not in low and "exp" not in low:
        return (1, ver_sort, low)
    if "flash-lite" in low or ("flash" in low and "lite" in low):
        return (2, ver_sort, low)
    if "hydrogen" in low:
        return (3, ver_sort, low)
    if "flash" in low:
        return (4, ver_sort, low)
    if "gemini" in low:
        return (6, ver_sort, low)
    return (10, ver_sort, low)


def gemini_list_models(api_key: str):
    url = f"{GEMINI_API_BASE}/models?pageSize=100"
    req = urllib.request.Request(url, headers={"x-goog-api-key": api_key})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    models = []
    for m in data.get("models", []):
        methods = m.get("supportedGenerationMethods", [])
        if "generateContent" not in methods:
            continue
        name = m.get("name", "")
        short_id = name.replace("models/", "", 1)
        score = score_model_for_free_flash(short_id)
        if score[0] >= 99:
            continue
        models.append(
            {
                "id": short_id,
                "displayName": m.get("displayName", short_id),
                "recommended": score[0] <= 3,
                "_score": score,
            }
        )
    models.sort(key=lambda x: x["_score"])
    for m in models:
        del m["_score"]
    return models


def build_system_prompt(level: str) -> str:
    lvl_desc = LEVEL_GUIDANCE.get(level, LEVEL_GUIDANCE["A2-B1"])
    return f"""You are a German-to-French language teacher creating ultra-fast, zero-pause "hard-word gloss" subtitles for a French speaker learning German who watches movies/shows at normal speed without pausing.

{lvl_desc}

## Input Format
Each line is one subtitle cue:
`ID | German text` or `ID | German text || French reference`
(A `/` marks a subtitle line break.)

## Output Format (STRICT)
Return ONLY plain text lines (no intro, no summary, no comments):
- One line per glossed cue:
  `ID | exact_German_span = short French ; exact_German_span_2 = short French`
- OMIT easy cues completely (do not output a line for 0-gloss cues).
- Split separable verbs: join both separated parts with `+` so they share the same color:
  `648 | Leg+weg = pose ; Waffe = arme`
- Maximum 3 glosses per cue, ordered left-to-right by appearance in the German cue.
- Exact verbatim German spans: match spelling and capitalization EXACTLY as written in the German cue (do NOT lemmatize, do NOT include surrounding punctuation, do NOT span across `/`).
- Keep French ultra-short: 1-2 words ideally (max 3-4 words), matching grammatical form in context.
- SKIP basic A1/A2 words (pronouns, articles, basic prepositions/conjunctions, numbers, proper names, sein/haben/werden/können/müssen/wollen/gehen/kommen/sagen/wissen/machen/sehen/gut/schlecht/ja/nein/Mann/Frau/Haus/Zeit/Tag...) and obvious German-French cognates (Alibi, Moment, Problem, Detail, Person, Kaffee, Minute, Polizei, Telefon, Restaurant, normal, privat, lokal, absolut, perfekt, interessant, direkt, Chef, Büro, Party, Okay...).
- GLOSS B1+ nouns, non-basic/separable verbs, tricky adjectives/adverbs/idioms, and awkward literal translations (with their intended French meaning in context).
- Process the ENTIRE chunk from the first ID to the very last ID without stopping early."""


def gemini_generate_chunk(api_key: str, model_id: str, system_prompt: str, chunk_text: str, cancel_event: threading.Event):
    url = f"{GEMINI_API_BASE}/models/{model_id}:generateContent"
    payload = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": chunk_text}]}],
        "generationConfig": {
            "temperature": 0.2,
            "maxOutputTokens": 8192,
        },
    }
    body = json.dumps(payload).encode("utf-8")

    last_err = None
    for attempt in range(5):
        if cancel_event.is_set():
            raise RuntimeError("Cancelled by user")
        req = urllib.request.Request(
            url,
            data=body,
            headers={
                "x-goog-api-key": api_key,
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            candidates = data.get("candidates", [])
            if not candidates:
                raise RuntimeError(f"Empty response from Gemini: {json.dumps(data)[:300]}")
            parts = candidates[0].get("content", {}).get("parts", [])
            text = "\n".join(p.get("text", "") for p in parts if "text" in p)
            return text
        except urllib.error.HTTPError as e:
            err_body = ""
            try:
                err_body = e.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            if e.code in (429, 500, 503):
                wait_s = min(45, 6 * (attempt + 1))
                last_err = f"HTTP {e.code} (rate limit/busy). Retrying in {wait_s}s..."
                for _ in range(wait_s * 2):
                    if cancel_event.is_set():
                        raise RuntimeError("Cancelled by user")
                    time.sleep(0.5)
                continue
            msg = f"Gemini API error HTTP {e.code}"
            try:
                parsed = json.loads(err_body)
                detail = parsed.get("error", {}).get("message")
                if detail:
                    msg = f"{msg}: {detail}"
            except Exception:
                if err_body:
                    msg = f"{msg}: {err_body[:250]}"
            raise RuntimeError(msg) from e
        except urllib.error.URLError as e:
            last_err = f"Network error: {e.reason}"
            time.sleep(3)
            continue
    raise RuntimeError(last_err or "Failed after retries (free tier rate limit reached—try again in a minute).")


def parse_gloss_lines(text: str, gloss_map: dict):
    added = 0
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("```") or line.startswith("#"):
            continue
        m = re.match(r"^(?:[-*]\s*)?(\d+)\s*\|\s*(.+)$", line)
        if not m:
            continue
        cid = int(m.group(1))
        rhs = m.group(2).strip()
        if not rhs:
            continue
        items = []
        for part in rhs.split(";"):
            part = part.strip()
            if "=" not in part:
                continue
            de_part, fr_part = part.split("=", 1)
            spans = [s.strip().strip("\"'") for s in de_part.split("+") if s.strip()]
            fr_txt = fr_part.strip()
            if spans and fr_txt:
                items.append({"spans": spans, "fr": fr_txt})
        if items:
            gloss_map[cid] = items[:3]
            added += 1
    return added


def find_span_interval(joined: str, span: str, used: list):
    span = span.strip()
    if not span:
        return None
    parts = re.split(r"\s+", span)
    core = r"\s+".join(re.escape(p) for p in parts)
    prefix = r"(?<!\w)" if re.match(r"^\w", span) else ""
    suffix = r"(?!\w)" if re.search(r"\w$", span) else ""
    patterns = [
        re.compile(prefix + core + suffix),
        re.compile(prefix + core + suffix, re.IGNORECASE),
    ]
    if len(parts) == 1 and len(span) >= 4 and re.match(r"^\w+$", span):
        patterns.append(re.compile(r"(?<!\w)" + re.escape(span) + r"\w*(?!\w)", re.IGNORECASE))
    for pat in patterns:
        for m in pat.finditer(joined):
            s, e = m.start(), m.end()
            if not any(used[s:e]):
                return (s, e)
    return None


def highlight_german(de_lines, glosses):
    joined = "\n".join(de_lines)
    if not glosses:
        return r"\N".join(de_lines), [], [], 0

    intervals = []
    used = [False] * len(joined)
    kept_glosses = []
    skipped = 0

    for g in glosses:
        temp_intervals = []
        temp_used = used.copy()
        ok = True
        for span in g["spans"]:
            found = find_span_interval(joined, span, temp_used)
            if found is None:
                ok = False
                break
            s, e = found
            for i in range(s, e):
                temp_used[i] = True
            temp_intervals.append((s, e))
        if ok and temp_intervals:
            g_idx = len(kept_glosses)
            kept_glosses.append(g)
            used = temp_used
            for s, e in temp_intervals:
                intervals.append((s, e, g_idx))
        else:
            skipped += 1

    if not kept_glosses:
        return r"\N".join(de_lines), [], [], skipped

    earliest = {}
    for s, e, g_idx in intervals:
        if g_idx not in earliest or s < earliest[g_idx]:
            earliest[g_idx] = s
    order = sorted(range(len(kept_glosses)), key=lambda i: earliest[i])
    remap = {old_i: new_i for new_i, old_i in enumerate(order)}
    ordered_glosses = [kept_glosses[i] for i in order]
    intervals = sorted(((s, e, remap[g_idx]) for s, e, g_idx in intervals), key=lambda x: x[0])

    ass_out = []
    preview_segs = []
    pos = 0
    for s, e, slot in intervals:
        if s > pos:
            plain = joined[pos:s]
            ass_out.append(plain.replace("\n", r"\N"))
            preview_segs.append({"t": plain, "slot": -1})
        color = SLOT_COLORS[slot]
        seg = joined[s:e]
        preview_segs.append({"t": seg, "slot": slot})
        if "\n" in seg:
            seg_lines = seg.split("\n")
            ass_out.append(r"\N".join(f"{{\\c{color}}}{part}{{\\c{WHITE}}}" for part in seg_lines))
        else:
            ass_out.append(f"{{\\c{color}}}{seg}{{\\c{WHITE}}}")
        pos = e
    if pos < len(joined):
        tail = joined[pos:]
        ass_out.append(tail.replace("\n", r"\N"))
        preview_segs.append({"t": tail, "slot": -1})

    return "".join(ass_out), ordered_glosses, preview_segs, skipped


def font_sizes_for_scale(scale: str):
    if scale == "small":
        return 42, 34
    if scale == "large":
        return 54, 44
    return 48, 38


def build_gloss_ass(ep_stem: str, de_cues, gloss_map: dict, font_scale: str):
    de_fs, gl_fs = font_sizes_for_scale(font_scale)
    header = f"""[Script Info]
; Generated by {APP_NAME} — crafted by {APP_AUTHOR}
Title: {ep_stem} - German with Fast French Word Glosses ({APP_NAME} by {APP_AUTHOR})
ScriptType: v4.00+
WrapStyle: 0
ScaledBorderAndShadow: yes
PlayResX: 1920
PlayResY: 1080
YCbCr Matrix: None

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: German,Arial,{de_fs},&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,2.8,1.2,2,80,80,42,1
Style: Gloss,Arial,{gl_fs},&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,2.4,1.0,2,80,80,42,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"""

    lines = [header]
    counts = {0: 0, 1: 0, 2: 0, 3: 0}
    preview_cues = []
    total_skipped = 0

    for c in de_cues:
        cid = c["id"]
        raw_glosses = gloss_map.get(cid, [])
        hl_de, ordered, prev_segs, skipped = highlight_german(c["lines"], raw_glosses)
        total_skipped += skipped
        counts[len(ordered)] = counts.get(len(ordered), 0) + 1
        start_a, end_a = srt_ts_to_ass(c["start"]), srt_ts_to_ass(c["end"])

        if ordered:
            gloss_parts = []
            for slot, g in enumerate(ordered):
                fr_txt = g["fr"].replace("{", "｛").replace("}", "｝")
                gloss_parts.append(f"{{\\c{SLOT_COLORS[slot]}}}{fr_txt}")
            sep = f"{{\\c{SEP_COLOR}}}  ·  "
            text = f"{hl_de}\\N{{\\rGloss}}{sep.join(gloss_parts)}"
            if len(preview_cues) < 60:
                preview_cues.append(
                    {
                        "id": cid,
                        "ts": f"{c['start'][:8]}",
                        "segs": prev_segs,
                        "glosses": [g["fr"] for g in ordered],
                    }
                )
        else:
            text = hl_de

        lines.append(f"Dialogue: 0,{start_a},{end_a},German,,0,0,0,,{text}")

    return "\n".join(lines) + "\n", counts, preview_cues, total_skipped


def build_full_dual_ass(ep_stem: str, de_cues, fr_refs, mode: str, font_scale: str):
    de_fs, fr_fs = font_sizes_for_scale(font_scale)
    if mode == "split":
        header = f"""[Script Info]
; Generated by {APP_NAME} — crafted by {APP_AUTHOR}
Title: {ep_stem} - German & French Dual Subtitles Top/Bottom ({APP_NAME} by {APP_AUTHOR})
ScriptType: v4.00+
WrapStyle: 0
ScaledBorderAndShadow: yes
PlayResX: 1920
PlayResY: 1080
YCbCr Matrix: None

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: German,Arial,{de_fs + 2},&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,2.8,1.2,2,80,80,45,1
Style: French,Arial,{fr_fs + 4},&H0078E6FF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,2.6,1.1,8,80,80,35,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"""
    else:
        header = f"""[Script Info]
; Generated by {APP_NAME} — crafted by {APP_AUTHOR}
Title: {ep_stem} - German & French Dual Subtitles Stacked ({APP_NAME} by {APP_AUTHOR})
ScriptType: v4.00+
WrapStyle: 0
ScaledBorderAndShadow: yes
PlayResX: 1920
PlayResY: 1080
YCbCr Matrix: None

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: German,Arial,{de_fs},&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,2.8,1.2,2,80,80,40,1
Style: French,Arial,{fr_fs + 2},&H0078E6FF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,2.4,1.0,2,80,80,40,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"""

    lines = [header]
    preview_cues = []
    for c, fref in zip(de_cues, fr_refs):
        start_a, end_a = srt_ts_to_ass(c["start"]), srt_ts_to_ass(c["end"])
        de_txt = r"\N".join(c["lines"])
        fr_clean = fref.replace(" / ", r"\N").replace(" | ", r"\N")
        if mode == "split":
            lines.append(f"Dialogue: 0,{start_a},{end_a},German,,0,0,0,,{de_txt}")
            if fr_clean:
                lines.append(f"Dialogue: 0,{start_a},{end_a},French,,0,0,0,,{fr_clean}")
        else:
            if fr_clean:
                lines.append(f"Dialogue: 0,{start_a},{end_a},German,,0,0,0,,{de_txt}\\N{{\\rFrench}}{fr_clean}")
            else:
                lines.append(f"Dialogue: 0,{start_a},{end_a},German,,0,0,0,,{de_txt}")
        if fr_clean and len(preview_cues) < 60:
            preview_cues.append(
                {
                    "id": c["id"],
                    "ts": c["start"][:8],
                    "segs": [{"t": "\n".join(c["lines"]), "slot": -1}],
                    "glosses": [fref.replace(" / ", " ")],
                }
            )
    return "\n".join(lines) + "\n", preview_cues


def run_generation_job(job_id: str, params: dict, cancel_event: threading.Event):
    def update(**kw):
        with JOBS_LOCK:
            JOBS[job_id].update(kw)

    try:
        cfg = load_config()
        mode = params.get("mode") or cfg["mode"] or "gloss"
        level = params.get("level") or cfg["level"] or "A2-B1"
        font_scale = params.get("font_scale") or cfg["font_scale"] or "medium"
        out_dir = Path(cfg.get("output_dir") or str(DEFAULT_OUTPUT_DIR))
        out_dir.mkdir(parents=True, exist_ok=True)

        de_name = params.get("de_name") or "episode-de.srt"
        de_text = params.get("de_text") or ""
        fr_text = params.get("fr_text") or ""

        if not de_text.strip():
            raise RuntimeError("German subtitle file is empty.")

        update(status="running", percent=5, message="Parsing German & French subtitles...")
        de_cues = parse_srt_text(de_text)
        if not de_cues:
            raise RuntimeError("Could not parse any subtitle cues from the German .srt file.")
        fr_cues = parse_srt_text(fr_text) if fr_text.strip() else []
        fr_refs = align_french_reference(de_cues, fr_cues)
        ep_stem = base_episode_stem(de_name)

        if mode in ("stacked", "split"):
            if not fr_cues:
                raise RuntimeError("Full Stacked / Top-Bottom modes require a French .srt file.")
            update(percent=60, message="Building color-styled dual .ass file...")
            ass_content, preview_cues = build_full_dual_ass(ep_stem, de_cues, fr_refs, mode, font_scale)
            suffix = "de-fr-split.ass" if mode == "split" else "de-fr-stacked.ass"
            out_path = out_dir / f"{ep_stem}-{suffix}"
            out_path.write_text(ass_content, encoding="utf-8-sig", newline="\r\n")
            update(
                status="done",
                percent=100,
                message=f"Done! Created {out_path.name}",
                output_name=out_path.name,
                output_path=str(out_path),
                total_cues=len(de_cues),
                stats={"mode": mode, "cues": len(de_cues)},
                preview_cues=preview_cues,
            )
            return

        api_key = cfg.get("api_key", "").strip()
        if not api_key:
            raise RuntimeError("No Gemini API key set. Click 'API Key' at the top right to paste your free Google AI Studio key.")

        model_id = params.get("model") or cfg.get("model", "").strip()
        if not model_id:
            update(percent=8, message="Auto-detecting best free Gemini Flash model...")
            models = gemini_list_models(api_key)
            if not models:
                raise RuntimeError("No compatible Gemini Flash models found for this API key.")
            model_id = models[0]["id"]
            save_config({"model": model_id})

        n_chunks = max(1, math.ceil(len(de_cues) / MAX_CUES_PER_CHUNK))
        chunk_size = math.ceil(len(de_cues) / n_chunks)
        sys_prompt = build_system_prompt(level)
        gloss_map = {}

        update(
            percent=10,
            chunks_done=0,
            chunks_total=n_chunks,
            model=model_id,
            message=f"Sending chunk 1 of {n_chunks} to {model_id}...",
        )

        for idx in range(n_chunks):
            if cancel_event.is_set():
                raise RuntimeError("Cancelled by user")
            c_de = de_cues[idx * chunk_size : (idx + 1) * chunk_size]
            c_fr = fr_refs[idx * chunk_size : (idx + 1) * chunk_size]
            lines = []
            for c, fref in zip(c_de, c_fr):
                de_line = " / ".join(c["lines"])
                lines.append(f"{c['id']} | {de_line} || {fref}" if fref else f"{c['id']} | {de_line}")
            chunk_text = "\n".join(lines)

            update(
                message=f"Generating glosses — chunk {idx + 1} / {n_chunks} ({model_id})...",
                percent=10 + int((idx / n_chunks) * 78),
            )
            reply_text = gemini_generate_chunk(api_key, model_id, sys_prompt, chunk_text, cancel_event)
            parse_gloss_lines(reply_text, gloss_map)
            update(chunks_done=idx + 1, percent=10 + int(((idx + 1) / n_chunks) * 78))

            if idx + 1 < n_chunks:
                for _ in range(4):
                    if cancel_event.is_set():
                        raise RuntimeError("Cancelled by user")
                    time.sleep(0.5)

        update(percent=92, message="Highlighting words & building VLC .ass file...")
        ass_content, counts, preview_cues, skipped = build_gloss_ass(ep_stem, de_cues, gloss_map, font_scale)
        out_path = out_dir / f"{ep_stem}-de-fr-gloss.ass"
        out_path.write_text(ass_content, encoding="utf-8-sig", newline="\r\n")

        update(
            status="done",
            percent=100,
            message=f"Saved {out_path.name}",
            output_name=out_path.name,
            output_path=str(out_path),
            total_cues=len(de_cues),
            stats={
                "mode": "gloss",
                "cues": len(de_cues),
                "counts": counts,
                "skipped": skipped,
                "model": model_id,
                "level": level,
            },
            preview_cues=preview_cues,
        )
    except Exception as exc:
        update(status="error", message=str(exc))


def list_sources_pairs():
    cfg = load_config()
    src_dir = Path(cfg.get("sources_dir") or str(DEFAULT_SOURCES_DIR))
    if not src_dir.exists():
        return []
    srts = sorted(src_dir.glob("*.srt"), key=lambda p: p.stat().st_mtime, reverse=True)
    de_files = []
    fr_files = []
    for p in srts:
        if detect_lang_from_file(p) == "de":
            de_files.append(p)
        else:
            fr_files.append(p)

    pairs = []
    for de_p in de_files:
        de_base = base_episode_stem(de_p.name).lower()
        ep_m = re.search(r"s\d{1,2}e\d{1,2}", de_base, flags=re.IGNORECASE)
        ep_tag = ep_m.group(0).lower() if ep_m else None
        fr_match = None
        for fr_p in fr_files:
            if base_episode_stem(fr_p.name).lower() == de_base or (ep_tag and ep_tag in fr_p.stem.lower()):
                fr_match = fr_p
                break
        if fr_match is None and len(de_files) == 1 and len(fr_files) == 1:
            fr_match = fr_files[0]
        pairs.append(
            {
                "label": base_episode_stem(de_p.name),
                "de_file": de_p.name,
                "fr_file": fr_match.name if fr_match else None,
            }
        )
    return pairs


def list_recent_outputs():
    cfg = load_config()
    out_dir = Path(cfg.get("output_dir") or str(DEFAULT_OUTPUT_DIR))
    if not out_dir.exists():
        return []
    files = sorted(
        [p for p in out_dir.iterdir() if p.is_file() and p.suffix.lower() in (".ass", ".srt")],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return [
        {
            "name": p.name,
            "path": str(p),
            "size_kb": round(p.stat().st_size / 1024, 1),
            "mtime": int(p.stat().st_mtime),
        }
        for p in files[:15]
    ]


class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True


class AppHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def send_bytes(self, data: bytes, content_type: str, code=200, cache="no-store"):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, obj, code=200):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_bytes(raw, "application/json; charset=utf-8", code=code)

    def read_json_body(self):
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_GET(self):
        global LAST_HEARTBEAT
        LAST_HEARTBEAT = time.time()
        parsed = urlparse(self.path)
        path = parsed.path

        if path in ("/", "/index.html"):
            self.send_bytes(UI_PATH.read_bytes(), "text/html; charset=utf-8")
            return

        if path == "/favicon.ico" and ICON_ICO_PATH.exists():
            self.send_bytes(ICON_ICO_PATH.read_bytes(), "image/x-icon", cache="public, max-age=86400")
            return

        if path == "/assets/kinoklar_256.png" and ICON_PNG_256.exists():
            self.send_bytes(ICON_PNG_256.read_bytes(), "image/png", cache="public, max-age=86400")
            return

        if path == "/assets/kinoklar_logo.png" and ICON_PNG_512.exists():
            self.send_bytes(ICON_PNG_512.read_bytes(), "image/png", cache="public, max-age=86400")
            return

        if path == "/manifest.json":
            manifest = {
                "name": f"{APP_NAME} — by {APP_AUTHOR}",
                "short_name": APP_NAME,
                "start_url": "/",
                "display": "standalone",
                "background_color": "#0b0d13",
                "theme_color": "#0b0d13",
                "icons": [
                    {"src": "/assets/kinoklar_256.png", "sizes": "256x256", "type": "image/png"},
                    {"src": "/assets/kinoklar_logo.png", "sizes": "512x512", "type": "image/png"},
                ],
            }
            self.send_bytes(json.dumps(manifest).encode("utf-8"), "application/manifest+json; charset=utf-8")
            return

        if path == "/api/config":
            cfg = load_config()
            self.send_json(
                {
                    "app_name": APP_NAME,
                    "author": APP_AUTHOR,
                    "has_key": bool(cfg.get("api_key")),
                    "masked_key": mask_key(cfg.get("api_key", "")),
                    "model": cfg.get("model", ""),
                    "level": cfg.get("level", "A2-B1"),
                    "mode": cfg.get("mode", "gloss"),
                    "font_scale": cfg.get("font_scale", "medium"),
                    "output_dir": cfg.get("output_dir", str(DEFAULT_OUTPUT_DIR)),
                    "sources_dir": cfg.get("sources_dir", str(DEFAULT_SOURCES_DIR)),
                }
            )
            return

        if path == "/api/sources":
            self.send_json({"pairs": list_sources_pairs()})
            return

        if path == "/api/outputs":
            self.send_json({"files": list_recent_outputs()})
            return

        if path.startswith("/api/job/"):
            jid = path.split("/api/job/", 1)[1]
            with JOBS_LOCK:
                job = JOBS.get(jid)
                if not job:
                    self.send_json({"error": "Job not found"}, 404)
                    return
                safe = {k: v for k, v in job.items() if k != "_cancel"}
            self.send_json(safe)
            return

        if path.startswith("/api/download/"):
            fname = Path(unquote(path.split("/api/download/", 1)[1])).name
            out_dir = Path(load_config().get("output_dir") or str(DEFAULT_OUTPUT_DIR))
            target = out_dir / fname
            if not target.exists() or not target.is_file():
                self.send_json({"error": "File not found"}, 404)
                return
            data = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        self.send_json({"error": "Not found"}, 404)

    def do_POST(self):
        global LAST_HEARTBEAT, SHUTDOWN_REQUESTED
        LAST_HEARTBEAT = time.time()
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/ping":
            self.send_json({"ok": True})
            return

        if path == "/api/shutdown":
            SHUTDOWN_REQUESTED = True
            self.send_json({"ok": True})
            return

        try:
            body = self.read_json_body()
        except Exception as e:
            self.send_json({"error": f"Invalid JSON: {e}"}, 400)
            return

        if path == "/api/config":
            cfg = save_config(body)
            self.send_json(
                {
                    "ok": True,
                    "has_key": bool(cfg.get("api_key")),
                    "masked_key": mask_key(cfg.get("api_key", "")),
                    "model": cfg.get("model", ""),
                    "level": cfg.get("level", "A2-B1"),
                    "mode": cfg.get("mode", "gloss"),
                    "font_scale": cfg.get("font_scale", "medium"),
                }
            )
            return

        if path == "/api/test-key":
            raw_key = str(body.get("api_key", "")).strip()
            cfg = load_config()
            key_to_test = raw_key if (raw_key and not raw_key.startswith("••")) else cfg.get("api_key", "")
            if not key_to_test:
                self.send_json({"ok": False, "error": "Please enter your Google AI Studio API key first."}, 400)
                return
            try:
                models = gemini_list_models(key_to_test)
                updates = {"api_key": key_to_test}
                if models and (not cfg.get("model") or not any(m["id"] == cfg.get("model") for m in models)):
                    updates["model"] = models[0]["id"]
                new_cfg = save_config(updates)
                self.send_json(
                    {
                        "ok": True,
                        "models": models,
                        "selected_model": new_cfg.get("model", ""),
                        "masked_key": mask_key(key_to_test),
                    }
                )
            except urllib.error.HTTPError as e:
                detail = ""
                try:
                    detail = json.loads(e.read().decode("utf-8")).get("error", {}).get("message", "")
                except Exception:
                    pass
                self.send_json({"ok": False, "error": f"API key rejected (HTTP {e.code}): {detail or e.reason}"}, 400)
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)}, 400)
            return

        if path == "/api/load-source":
            cfg = load_config()
            src_dir = Path(cfg.get("sources_dir") or str(DEFAULT_SOURCES_DIR))
            de_file = Path(str(body.get("de_file", ""))).name
            fr_file = Path(str(body.get("fr_file", ""))).name if body.get("fr_file") else ""
            de_p = src_dir / de_file
            if not de_p.exists():
                self.send_json({"error": "German source file not found"}, 404)
                return
            de_text = decode_bytes_smart(de_p.read_bytes())
            de_count = len(parse_srt_text(de_text))
            fr_text = ""
            fr_count = 0
            if fr_file and (src_dir / fr_file).exists():
                fr_text = decode_bytes_smart((src_dir / fr_file).read_bytes())
                fr_count = len(parse_srt_text(fr_text))
            self.send_json(
                {
                    "de_name": de_file,
                    "de_text": de_text,
                    "de_count": de_count,
                    "fr_name": fr_file or None,
                    "fr_text": fr_text,
                    "fr_count": fr_count,
                }
            )
            return

        if path == "/api/generate":
            jid = uuid.uuid4().hex[:12]
            cancel_ev = threading.Event()
            with JOBS_LOCK:
                JOBS[jid] = {
                    "id": jid,
                    "status": "queued",
                    "percent": 0,
                    "message": "Starting...",
                    "_cancel": cancel_ev,
                }
            t = threading.Thread(target=run_generation_job, args=(jid, body, cancel_ev), daemon=True)
            t.start()
            self.send_json({"job_id": jid})
            return

        if path.startswith("/api/cancel/"):
            jid = path.split("/api/cancel/", 1)[1]
            with JOBS_LOCK:
                job = JOBS.get(jid)
                if job and "_cancel" in job:
                    job["_cancel"].set()
            self.send_json({"ok": True})
            return

        if path == "/api/open-folder":
            cfg = load_config()
            out_dir = Path(cfg.get("output_dir") or str(DEFAULT_OUTPUT_DIR))
            out_dir.mkdir(parents=True, exist_ok=True)
            fname = body.get("filename")
            if fname:
                target = out_dir / Path(fname).name
                if target.exists():
                    subprocess.Popen(["explorer", f"/select,{target}"])
                    self.send_json({"ok": True})
                    return
            subprocess.Popen(["explorer", str(out_dir)])
            self.send_json({"ok": True})
            return

        self.send_json({"error": "Not found"}, 404)


def apply_windows_taskbar_icon(ico_path: Path, title_prefix: str = "KinoKlar"):
    """Apply our multi-res .ico directly to the native Windows taskbar & title bar via Win32 WM_SETICON."""
    if sys.platform != "win32" or not ico_path.exists():
        return
    try:
        user32 = ctypes.windll.user32
        IMAGE_ICON = 1
        LR_LOADFROMFILE = 0x0010
        WM_SETICON = 0x0080
        ICON_SMALL = 0
        ICON_BIG = 1

        user32.LoadImageW.argtypes = [
            wintypes.HINSTANCE,
            wintypes.LPCWSTR,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        user32.LoadImageW.restype = ctypes.c_void_p

        user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.SendMessageW.restype = ctypes.c_ssize_t

        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL

        hicon_big = user32.LoadImageW(None, str(ico_path), IMAGE_ICON, 64, 64, LR_LOADFROMFILE)
        hicon_small = user32.LoadImageW(None, str(ico_path), IMAGE_ICON, 24, 24, LR_LOADFROMFILE)
        if not hicon_big and not hicon_small:
            return

        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def set_matching_windows():
            matched = []

            def cb(hwnd, lparam):
                if user32.IsWindowVisible(hwnd):
                    buf = ctypes.create_unicode_buffer(256)
                    if user32.GetWindowTextW(hwnd, buf, 256) > 0:
                        if buf.value.startswith(title_prefix):
                            matched.append(hwnd)
                return True

            user32.EnumWindows(WNDENUMPROC(cb), 0)
            for hwnd in matched:
                if hicon_big:
                    user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, hicon_big)
                if hicon_small:
                    user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, hicon_small)
            return bool(matched)

        # Retry a few times while Chromium loads the page & favicon, ensuring our ICO stays active
        for delay in (0.6, 0.8, 1.2, 1.8, 2.5):
            time.sleep(delay)
            set_matching_windows()
    except Exception:
        pass


def pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def find_chromium_browser():
    candidates = [
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    ]
    for c in candidates:
        if c.exists():
            return str(c)
    return None


def launch_desktop_window(url: str):
    browser = find_chromium_browser()
    if browser:
        profile_dir = APP_DIR / ".profile"
        profile_dir.mkdir(exist_ok=True)
        cmd = [
            browser,
            f"--app={url}",
            f"--user-data-dir={profile_dir}",
            "--window-size=1140,805",
            "--no-first-run",
            "--disable-extensions",
        ]
        subprocess.Popen(cmd)
        threading.Thread(
            target=apply_windows_taskbar_icon,
            args=(ICON_ICO_PATH, APP_NAME),
            daemon=True,
        ).start()
    else:
        import webbrowser

        webbrowser.open(url)


def main():
    DEFAULT_SOURCES_DIR.mkdir(parents=True, exist_ok=True)
    DEFAULT_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    no_browser = "--no-browser" in sys.argv
    port = pick_free_port()
    for arg in sys.argv[1:]:
        if arg.startswith("--port="):
            port = int(arg.split("=", 1)[1])

    server = ThreadedHTTPServer(("127.0.0.1", port), AppHandler)
    url = f"http://127.0.0.1:{port}"

    if not no_browser:
        threading.Timer(0.25, launch_desktop_window, args=(url,)).start()
    else:
        print(f"{APP_NAME} server listening on {url}", flush=True)

    def watchdog():
        global LAST_HEARTBEAT
        time.sleep(10)
        while True:
            time.sleep(2)
            if SHUTDOWN_REQUESTED:
                time.sleep(0.4)
                server.shutdown()
                return
            if not no_browser and (time.time() - LAST_HEARTBEAT > 25):
                server.shutdown()
                return

    threading.Thread(target=watchdog, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
