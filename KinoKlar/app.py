import base64
import ctypes
from ctypes import wintypes
import html
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socketserver import ThreadingMixIn
from urllib.parse import unquote, urlparse

APP_NAME = "KinoKlar"
APP_VERSION = "2.0.0"
APP_AUTHOR = "Gilbert"
IS_FROZEN = bool(getattr(sys, "frozen", False))

if IS_FROZEN:
    BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    APP_EXE_DIR = Path(sys.executable).resolve().parent
    APP_DIR = BUNDLE_DIR
    ASSETS_DIR = BUNDLE_DIR / "assets"
    BUNDLED_RULES_PATH = BUNDLE_DIR / "DUAL_SUBTITLE_RULES.md"
    USER_CONFIG_DIR = Path(os.environ.get("APPDATA", str(Path.home()))) / APP_NAME
    USER_CACHE_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / APP_NAME
    DOCS_BASE = Path.home() / "Documents" / APP_NAME
    SUBTITLES_ROOT = DOCS_BASE
    RULES_PATH = USER_CONFIG_DIR / "DUAL_SUBTITLE_RULES.md"
    CONFIG_PATH = USER_CONFIG_DIR / "config.json"
    BROWSER_PROFILE_DIR = USER_CACHE_DIR / "WebProfile"
    FFMPEG_INSTALL_DIR = USER_CACHE_DIR / "ffmpeg"
    DEFAULT_SOURCES_DIR = DOCS_BASE / "Sources"
    DEFAULT_OUTPUT_DIR = DOCS_BASE / "Output"
else:
    APP_DIR = Path(__file__).resolve().parent
    APP_EXE_DIR = APP_DIR
    BUNDLE_DIR = APP_DIR
    ASSETS_DIR = APP_DIR / "assets"
    SUBTITLES_ROOT = APP_DIR.parent
    BUNDLED_RULES_PATH = SUBTITLES_ROOT / "DUAL_SUBTITLE_RULES.md"
    USER_CONFIG_DIR = APP_DIR
    USER_CACHE_DIR = APP_DIR
    RULES_PATH = SUBTITLES_ROOT / "DUAL_SUBTITLE_RULES.md"
    CONFIG_PATH = APP_DIR / "config.json"
    BROWSER_PROFILE_DIR = APP_DIR / ".profile"
    FFMPEG_INSTALL_DIR = APP_DIR / "ffmpeg"
    DEFAULT_SOURCES_DIR = SUBTITLES_ROOT / "Sources"
    DEFAULT_OUTPUT_DIR = SUBTITLES_ROOT / "Output"

UI_PATH = BUNDLE_DIR / "ui.html"
ICON_ICO_PATH = ASSETS_DIR / "kinoklar.ico"
ICON_PNG_256 = ASSETS_DIR / "kinoklar_256.png"
ICON_PNG_512 = ASSETS_DIR / "kinoklar_logo.png"

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta"
GROQ_API_BASE = "https://api.groq.com/openai/v1"
GROQ_DEFAULT_MODEL = "whisper-large-v3-turbo"
GROQ_WHISPER_MODELS = [
    {"id": "whisper-large-v3-turbo", "label": "whisper-large-v3-turbo (Fastest · ~15s/ep)", "recommended": True},
    {"id": "whisper-large-v3", "label": "whisper-large-v3 (Max accuracy · ~30s/ep)", "recommended": False},
]
MAX_CUES_PER_CHUNK = 90
MAX_OUTPUT_TOKENS = 65536
GROQ_SINGLE_CALL_MAX_SEC = 3000  # ~50 min at 48kbps mono MP3 (~18 MB < 25 MB limit)
GROQ_CHUNK_SEC = 1800            # 30-min chunks for full movies (~10.8 MB each)

SAFETY_SETTINGS_NONE = [
    {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_NONE"},
]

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
        "groq_api_key": "",
        "groq_model": GROQ_DEFAULT_MODEL,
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
    for k in ("model", "groq_model", "level", "mode", "font_scale", "output_dir", "sources_dir"):
        if k in updates and updates[k] is not None:
            cfg[k] = str(updates[k]).strip()
    for secret_k in ("api_key", "groq_api_key"):
        if secret_k in updates and updates[secret_k] is not None:
            raw = str(updates[secret_k]).strip()
            if raw == "" or not raw.startswith("••"):
                cfg[secret_k] = raw
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    return cfg


def ensure_user_rules_file():
    """In installed mode, seed a writable DUAL_SUBTITLE_RULES.md into %APPDATA%\\KinoKlar on first run."""
    if not RULES_PATH.exists() and BUNDLED_RULES_PATH.exists() and RULES_PATH != BUNDLED_RULES_PATH:
        try:
            RULES_PATH.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(BUNDLED_RULES_PATH, RULES_PATH)
        except Exception:
            pass


def mask_key(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 10:
        return "••••••••"
    return f"{key[:6]}••••••{key[-4:]}"


def decode_bytes_smart_with_info(raw: bytes) -> tuple:
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        try:
            return raw.decode("utf-16"), "utf-16"
        except UnicodeDecodeError:
            pass
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8 (lossy)"


def decode_bytes_smart(raw: bytes) -> str:
    text, _ = decode_bytes_smart_with_info(raw)
    return text


def clean_srt_line(line: str) -> str:
    line = line.replace("\xa0", " ").replace("\u200b", "").replace("\ufeff", "")
    line = html.unescape(line)
    line = re.sub(r"<[^>]+>", "", line)
    line = re.sub(r"\{\\[^}]+\}", "", line)
    line = line.replace("{", "｛").replace("}", "｝")
    line = re.sub(r"[ \t]{2,}", " ", line)
    return line.strip()


def normalize_srt_ts(raw_ts: str) -> str:
    parts = re.split(r"[:,.]", raw_ts.strip())
    h, m, s = int(parts[0]), int(parts[1]), int(parts[2])
    ms_str = parts[3] if len(parts) > 3 else "0"
    ms = int(ms_str.ljust(3, "0")[:3])
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def ts_to_ms(t: str) -> int:
    h, m, s, ms = map(int, re.split(r"[:,.]", t))
    return ((h * 3600 + m * 60 + s) * 1000) + ms


def ms_to_mmss(ms: int) -> str:
    total_s = max(0, int(ms // 1000))
    h = total_s // 3600
    m = (total_s % 3600) // 60
    s = total_s % 60
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def srt_ts_to_ass(t: str) -> str:
    h, m, s, ms = map(int, re.split(r"[:,.]", t))
    total_cs = round((h * 3600 + m * 60 + s) * 100 + ms / 10)
    cs = total_cs % 100
    total_s = total_cs // 100
    sec = total_s % 60
    total_m = total_s // 60
    minute = total_m % 60
    hour = total_m // 60
    return f"{hour}:{minute:02d}:{sec:02d}.{cs:02d}"


TS_LINE_RE = re.compile(
    r"^\s*(\d{1,2}:\d{2}:\d{2}[,.]\d{1,3})\s*-->\s*(\d{1,2}:\d{2}:\d{2}[,.]\d{1,3})"
)


def parse_srt_text(text: str):
    """Robust line-based SRT/WebVTT parser tolerant of missing blank lines, 1-digit hours, and HTML entities."""
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    raw_lines = text.split("\n")
    ts_positions = []
    for idx, line in enumerate(raw_lines):
        m = TS_LINE_RE.match(line)
        if m:
            ts_positions.append((idx, normalize_srt_ts(m.group(1)), normalize_srt_ts(m.group(2))))

    cues = []
    seq = 1
    for i, (ts_idx, start_s, end_s) in enumerate(ts_positions):
        next_ts_idx = ts_positions[i + 1][0] if i + 1 < len(ts_positions) else len(raw_lines)
        body_end = next_ts_idx
        # Strip blank lines and the numeric cue index right before the next timestamp
        if i + 1 < len(ts_positions):
            while body_end > ts_idx + 1 and not raw_lines[body_end - 1].strip():
                body_end -= 1
            if body_end > ts_idx + 1 and re.match(r"^\d+$", raw_lines[body_end - 1].strip()):
                body_end -= 1
        body = []
        for raw_l in raw_lines[ts_idx + 1 : body_end]:
            cleaned = clean_srt_line(raw_l)
            if cleaned:
                body.append(cleaned)
        if not body:
            continue
        start_ms = ts_to_ms(start_s)
        end_ms = max(start_ms, ts_to_ms(end_s))
        cues.append(
            {
                "id": seq,
                "start": start_s,
                "end": end_s,
                "start_ms": start_ms,
                "end_ms": end_ms,
                "lines": body,
            }
        )
        seq += 1
    return cues


def detect_lang_from_cues(cues) -> tuple:
    sample = " ".join(" ".join(c["lines"]) for c in cues[:80]).lower()
    words = re.findall(r"[a-zäöüßéèêàçœùîô]+", sample)
    de_score = sum(1 for w in words if w in DE_MARKERS) + sum(1 for ch in sample if ch in "äöüß") * 2
    fr_score = sum(1 for w in words if w in FR_MARKERS) + sum(1 for ch in sample if ch in "éèêàçœù") * 2
    if de_score == 0 and fr_score == 0:
        return "unknown", 0, 0
    return ("de" if de_score >= fr_score else "fr"), de_score, fr_score


def detect_lang_from_file(path: Path) -> str:
    name = path.stem.lower()
    if re.search(r"(?:^|[._\-\s\[(])(de|deu|ger|german|deutsch)(?:$|[._\-\s\])])", name):
        return "de"
    if re.search(r"(?:^|[._\-\s\[(])(fr|fra|fre|french|français|francais)(?:$|[._\-\s\])])", name):
        return "fr"
    cues = parse_srt_text(decode_bytes_smart(path.read_bytes()))
    lang, _, _ = detect_lang_from_cues(cues)
    return "de" if lang != "fr" else "fr"


def base_episode_stem(filename: str) -> str:
    stem = Path(filename).stem
    stem = re.sub(r"[._\-\s]?(de|deu|ger|german|deutsch|fr|fra|fre|french)$", "", stem, flags=re.IGNORECASE)
    return stem.strip("._- ") or Path(filename).stem


def align_french_reference(de_cues, fr_cues):
    if not fr_cues:
        return ["" for _ in de_cues]
    if len(de_cues) == len(fr_cues) and all(
        abs(a["start_ms"] - b["start_ms"]) <= 200 for a, b in zip(de_cues, fr_cues)
    ):
        return [" / ".join(c["lines"]) for c in fr_cues]

    fr_sorted = sorted(fr_cues, key=lambda c: c["start_ms"])
    refs = []
    j = 0
    n = len(fr_sorted)
    for d in de_cues:
        ds, de_end = d["start_ms"], d["end_ms"]
        while j < n and fr_sorted[j]["end_ms"] < ds - 450:
            j += 1
        candidates = []
        k = j
        while k < n and fr_sorted[k]["start_ms"] <= de_end + 450:
            ov = min(de_end, fr_sorted[k]["end_ms"]) - max(ds, fr_sorted[k]["start_ms"])
            dist = abs(fr_sorted[k]["start_ms"] - ds)
            if ov > 0 or dist <= 350:
                candidates.append((ov, -dist, fr_sorted[k]["start_ms"], " / ".join(fr_sorted[k]["lines"])))
            k += 1
        if candidates:
            # Take top 2 overlapping cues, ordered chronologically
            top = sorted(candidates, key=lambda x: (x[0], x[1]), reverse=True)[:2]
            top.sort(key=lambda x: x[2])
            refs.append(" | ".join(x[3] for x in top))
        else:
            refs.append("")
    return refs


def inspect_subtitles(de_text: str, fr_text: str = "", de_encoding: str = "utf-8", fr_encoding: str = "") -> dict:
    de_cues = parse_srt_text(de_text) if de_text.strip() else []
    fr_cues = parse_srt_text(fr_text) if fr_text.strip() else []
    fr_refs = align_french_reference(de_cues, fr_cues) if (de_cues and fr_cues) else []

    warnings = []
    if not de_cues:
        warnings.append("No valid German subtitle cues found in file.")

    if "\ufffd" in de_text:
        warnings.append("German file contains corrupted characters () — check source encoding.")
    if fr_text and "\ufffd" in fr_text:
        warnings.append("French file contains corrupted characters () — check source encoding.")

    de_lang, de_s_de, de_s_fr = detect_lang_from_cues(de_cues) if de_cues else ("unknown", 0, 0)
    if de_cues and de_lang == "fr" and de_s_fr > de_s_de * 1.5:
        warnings.append("German file looks like French text — check if DE and FR files were swapped.")

    fr_lang = None
    if fr_cues:
        fr_lang, fr_s_de, fr_s_fr = detect_lang_from_cues(fr_cues)
        if fr_lang == "de" and fr_s_de > fr_s_fr * 1.5:
            warnings.append("French reference looks like German text — check if DE and FR files were swapped.")

    aligned_count = sum(1 for r in fr_refs if r) if fr_cues else 0
    aligned_pct = round((aligned_count / len(de_cues)) * 100, 1) if (de_cues and fr_cues) else None
    if aligned_pct is not None and aligned_pct < 75:
        warnings.append(
            f"Only {aligned_pct:.0f}% of German cues matched French timestamps — check subtitle sync."
        )

    duration_ms = max((c["end_ms"] for c in de_cues), default=0)
    n_chunks = max(1, math.ceil(len(de_cues) / MAX_CUES_PER_CHUNK)) if de_cues else 0

    return {
        "de_count": len(de_cues),
        "fr_count": len(fr_cues),
        "duration_ms": duration_ms,
        "duration_str": ms_to_mmss(duration_ms),
        "de_encoding": de_encoding,
        "fr_encoding": fr_encoding or None,
        "de_lang": de_lang,
        "fr_lang": fr_lang,
        "aligned_count": aligned_count,
        "aligned_pct": aligned_pct,
        "estimated_chunks": n_chunks,
        "warnings": warnings,
    }


def score_model_for_free_flash(model_id: str) -> tuple:
    low = model_id.lower()
    bad = (
        "tts",
        "image",
        "audio",
        "video",
        "embed",
        "aqa",
        "imagen",
        "veo",
        "robotics",
        "computer",
        "live",
        "nano",
    )
    if any(b in low for b in bad):
        return (99, (0, 0), 1, low)

    m_ver = re.search(r"(?:gemini|omni)-(\d+)(?:\.(\d+))?", low)
    if m_ver:
        major = int(m_ver.group(1))
        minor = int(m_ver.group(2) or 0)
        ver_sort = (-major, -minor)
    else:
        ver_sort = (0, 0)

    is_preview = 1 if ("preview" in low or "exp" in low) else 0
    is_legacy = 1 if (m_ver and int(m_ver.group(1)) <= 2) else 0

    if "flash" in low and "lite" not in low and "omni" not in low:
        tier = 1 if not is_legacy else 4
        if "latest" in low and not m_ver:
            tier = 2
        return (tier, ver_sort, is_preview, low)
    if "flash-lite" in low or ("flash" in low and "lite" in low):
        tier = 3 if not is_legacy else 5
        return (tier, ver_sort, is_preview, low)
    if "omni" in low and "flash" in low:
        return (4, ver_sort, is_preview, low)
    if "gemini" in low:
        return (6, ver_sort, is_preview, low)
    return (10, ver_sort, is_preview, low)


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
                "outputTokenLimit": m.get("outputTokenLimit", 8192),
                "thinking": bool(m.get("thinking")),
                "_score": score,
            }
        )
    models.sort(key=lambda x: x["_score"])
    for m in models:
        del m["_score"]
    return models


FALLBACK_RULES_TEXT = """You are a German-to-French language teacher creating ultra-fast, zero-pause "hard-word gloss" subtitles for a French speaker learning German (level: A2–B1) who watches movies/shows at normal speed without pausing.

## Input Format
Each line is one subtitle cue:
`ID | German text` or `ID | German text || French reference`
(A `/` inside the text marks a subtitle line break.)

## Your Task
For EVERY cue in the file, pick **0 to 3** hard or useful German words, separable verbs, or short idioms and provide an ultra-short French meaning in context.

## Output Format (STRICT)
Return ONLY plain text lines (no intro, no summary, no comments):
- Emit **one line per glossed cue** using this exact format:
  `ID | exact_German_span = short French ; exact_German_span_2 = short French`
- **OMIT easy cues completely** (if a cue needs 0 glosses, do NOT output a line for it).
- **Split separable verbs:** join the two separated pieces with `+` so both get highlighted in the same color:
  `648 | Leg+weg = pose ; Waffe = arme`
- **Maximum 3 glosses per cue** (separated by ` ; `).
- **Order glosses left-to-right** by where they appear in the German cue.
- **Exact verbatim German spans:** copy spelling and capitalization EXACTLY as written in the German cue (do NOT convert to infinitive/singular, do NOT include surrounding punctuation, do NOT span across `/`).
- Process the ENTIRE input from the first ID to the very last ID—do not stop early or summarize."""


def load_rules_info() -> dict:
    if RULES_PATH.exists():
        raw = RULES_PATH.read_bytes()
        text, enc = decode_bytes_smart_with_info(raw)
        stat = RULES_PATH.stat()
        return {
            "exists": True,
            "name": RULES_PATH.name,
            "path": str(RULES_PATH),
            "encoding": enc,
            "lines": len(text.splitlines()),
            "chars": len(text),
            "mtime": int(stat.st_mtime),
            "text": text.strip(),
        }
    return {
        "exists": False,
        "name": RULES_PATH.name,
        "path": str(RULES_PATH),
        "encoding": "embedded",
        "lines": len(FALLBACK_RULES_TEXT.splitlines()),
        "chars": len(FALLBACK_RULES_TEXT),
        "mtime": 0,
        "text": FALLBACK_RULES_TEXT,
    }


def build_system_prompt(level: str) -> tuple:
    rules_info = load_rules_info()
    base_rules = rules_info["text"]
    sections = [base_rules]

    if level and level != "A2-B1" and level in LEVEL_GUIDANCE:
        sections.append(
            f"## Active Learner Level Override ({level})\n"
            f"{LEVEL_GUIDANCE[level]}\n"
            f"Keep ALL output formatting, exact verbatim span rules, split separable verb `+` rules, "
            f"cognate/basic skip rules, and awkward machine-translation rules from the rules above; "
            f"only adjust the difficulty threshold to match level {level}."
        )

    sections.append(
        "## Chunk Processing Enforcement (CRITICAL)\n"
        "- The user message contains ONE complete slice of subtitle cues from an episode.\n"
        "- Inspect EVERY SINGLE cue ID from the FIRST ID to the VERY LAST ID — NEVER stop early, skip sections, or rush.\n"
        "- Emit ONLY cue IDs that appear in the input message, in ascending order.\n"
        "- Return ONLY plain `ID | ...` lines (no markdown prose, no intro, no summary)."
    )

    return "\n\n".join(sections), rules_info


def _extract_retry_seconds(err_body: str, headers, attempt: int) -> int:
    if headers:
        ra = headers.get("Retry-After")
        if ra:
            try:
                return max(2, min(60, int(math.ceil(float(ra)))))
            except ValueError:
                pass
    m = re.search(r"retry\s+in\s+(\d+(?:\.\d+)?)\s*s", err_body, flags=re.IGNORECASE)
    if m:
        return max(2, min(65, int(math.ceil(float(m.group(1)))) + 1))
    return min(45, 6 * (attempt + 1))


def gemini_generate_chunk(
    api_key: str,
    model_id: str,
    system_prompt: str,
    chunk_text: str,
    cancel_event: threading.Event,
    on_status=None,
) -> dict:
    url = f"{GEMINI_API_BASE}/models/{model_id}:generateContent"
    thinking_modes = [{"thinkingLevel": "low"}, {"thinkingBudget": 1024}, None]
    thinking_idx = 0
    include_safety = True

    last_err = None
    for attempt in range(6):
        if cancel_event.is_set():
            raise RuntimeError("Cancelled by user")

        gen_cfg = {
            "temperature": 0.2,
            "maxOutputTokens": MAX_OUTPUT_TOKENS,
        }
        tcfg = thinking_modes[thinking_idx]
        if tcfg is not None:
            gen_cfg["thinkingConfig"] = tcfg

        payload = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": chunk_text}]}],
            "generationConfig": gen_cfg,
        }
        if include_safety:
            payload["safetySettings"] = SAFETY_SETTINGS_NONE

        body = json.dumps(payload).encode("utf-8")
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
            with urllib.request.urlopen(req, timeout=150) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            candidates = data.get("candidates", [])
            block_reason = data.get("promptFeedback", {}).get("blockReason")
            if not candidates:
                if block_reason:
                    return {
                        "text": "",
                        "finish_reason": block_reason,
                        "usage": data.get("usageMetadata", {}),
                        "block_reason": block_reason,
                    }
                raise RuntimeError(f"Empty response from Gemini: {json.dumps(data)[:300]}")
            cand = candidates[0]
            finish_reason = cand.get("finishReason", "STOP")
            parts = cand.get("content", {}).get("parts", [])
            # Exclude internal thinking parts if any are returned
            text = "\n".join(p.get("text", "") for p in parts if "text" in p and not p.get("thought"))
            return {
                "text": text,
                "finish_reason": finish_reason,
                "usage": data.get("usageMetadata", {}),
                "block_reason": block_reason,
            }
        except urllib.error.HTTPError as e:
            err_body = ""
            try:
                err_body = e.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            low_err = err_body.lower()
            # Graceful fallback if a specific model does not support thinkingLevel/thinkingConfig or safetySettings
            if e.code == 400 and ("thinking" in low_err) and thinking_idx + 1 < len(thinking_modes):
                thinking_idx += 1
                continue
            if e.code == 400 and ("safety" in low_err) and include_safety:
                include_safety = False
                continue
            if e.code in (429, 500, 503):
                wait_s = _extract_retry_seconds(err_body, getattr(e, "headers", None), attempt)
                last_err = f"Gemini HTTP {e.code} (rate limit/busy) — waiting {wait_s}s (retry {attempt + 1}/6)..."
                if on_status:
                    on_status(last_err)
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
            if e.code == 404:
                msg += " — Open API Settings and select a current Flash model (e.g. gemini-3.8-flash)."
            raise RuntimeError(msg) from e
        except (urllib.error.URLError, TimeoutError, socket.timeout) as e:
            reason = getattr(e, "reason", str(e))
            last_err = f"Network/timeout error ({reason}) — retrying ({attempt + 1}/6)..."
            if on_status:
                on_status(last_err)
            for _ in range(8):
                if cancel_event.is_set():
                    raise RuntimeError("Cancelled by user")
                time.sleep(0.5)
            continue
    raise RuntimeError(last_err or "Failed after retries (free tier rate limit reached—try again in a minute).")


def parse_gloss_lines(text: str, gloss_map: dict, valid_ids=None) -> list:
    parsed_ids = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("```") or line.startswith("#"):
            continue
        m = re.match(r"^(?:[-*•]\s*)?(\d+)\s*\|\s*(.+)$", line)
        if not m:
            continue
        cid = int(m.group(1))
        if valid_ids is not None and cid not in valid_ids:
            continue
        rhs = m.group(2).strip()
        if not rhs:
            continue
        items = []
        for part in rhs.split(";"):
            part = part.strip()
            if "=" not in part:
                continue
            de_part, fr_part = part.split("=", 1)
            raw_spans = re.split(r"\s*(?:\+|\.\.\.|…)\s*", de_part)
            spans = [s.strip().strip("\"'`*") for s in raw_spans if s.strip().strip("\"'`*")]
            fr_txt = fr_part.strip().strip("`*")
            if spans and fr_txt:
                items.append({"spans": spans, "fr": fr_txt})
        if items:
            gloss_map[cid] = items[:3]
            parsed_ids.append(cid)
    return parsed_ids


def _normalize_match_text(s: str) -> str:
    return (
        s.replace("’", "'")
        .replace("‘", "'")
        .replace("„", '"')
        .replace("“", '"')
        .replace("”", '"')
        .replace("–", "-")
        .replace("—", "-")
    )


def find_span_interval(joined: str, span: str, used: list, min_pos: int = 0, prefer_clause_end: bool = False):
    span = span.strip()
    if not span:
        return None
    norm_joined = _normalize_match_text(joined)
    norm_span = _normalize_match_text(span)

    def try_patterns(target_span: str):
        parts = re.split(r"\s+", target_span)
        core = r"\s+".join(re.escape(p) for p in parts)
        prefix = r"(?<!\w)" if re.match(r"^\w", target_span) else ""
        suffix = r"(?!\w)" if re.search(r"\w$", target_span) else ""
        patterns = [
            re.compile(prefix + core + suffix),
            re.compile(prefix + core + suffix, re.IGNORECASE),
        ]
        if len(parts) == 1 and len(target_span) >= 4 and re.match(r"^\w+$", target_span):
            patterns.append(re.compile(r"(?<!\w)" + re.escape(target_span) + r"\w*(?!\w)", re.IGNORECASE))
            # Mild German stem fallback if LLM accidentally lemmatized an inflected form (e.g. verstecken -> versteckte)
            for end in ("en", "er", "es", "em", "te", "st", "t", "n", "e"):
                if target_span.lower().endswith(end) and len(target_span) - len(end) >= 5:
                    stem = target_span[: -len(end)]
                    patterns.append(re.compile(r"(?<!\w)" + re.escape(stem) + r"\w*(?!\w)", re.IGNORECASE))
                    break
        for pat in patterns:
            matches = []
            for m in pat.finditer(norm_joined):
                s, e = m.start(), m.end()
                if s >= min_pos and not any(used[s:e]):
                    matches.append((s, e))
            if matches:
                if prefer_clause_end and len(matches) > 1:
                    # For separated German verb prefixes (e.g. schüttete ... aus), prefer occurrence at clause end
                    for s, e in matches:
                        tail = norm_joined[e:]
                        if not tail or re.match(r"^(?:[.,!?;:\n]|$)", tail):
                            return (s, e)
                return matches[0]
        return None

    found = try_patterns(norm_span)
    if found is not None:
        return found
    # ß <-> ss fallback
    if "ß" in norm_span:
        found = try_patterns(norm_span.replace("ß", "ss"))
        if found is not None:
            return found
    elif "ss" in norm_span.lower():
        found = try_patterns(re.sub(r"ss", "ß", norm_span, flags=re.IGNORECASE))
        if found is not None:
            return found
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
        is_split = len(g["spans"]) >= 2
        prev_end = 0
        for sp_idx, span in enumerate(g["spans"]):
            found = find_span_interval(
                joined,
                span,
                temp_used,
                min_pos=prev_end if is_split and sp_idx > 0 else 0,
                prefer_clause_end=is_split and sp_idx > 0,
            )
            if found is None and is_split and sp_idx > 0:
                found = find_span_interval(joined, span, temp_used)
            if found is None:
                ok = False
                break
            s, e = found
            for i in range(s, e):
                temp_used[i] = True
            temp_intervals.append((s, e))
            prev_end = e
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


def sample_evenly(items: list, limit: int = 72) -> list:
    if len(items) <= limit:
        return items
    if limit <= 1:
        return items[:1]
    out = []
    n = len(items)
    for i in range(limit):
        idx = round(i * (n - 1) / (limit - 1))
        out.append(items[idx])
    return out


TRIVIAL_SHORT_WORDS = {
    "aber", "alle", "alles", "also", "auch", "beim", "bist", "bitte", "dann", "dass",
    "dein", "deine", "deinen", "dem", "den", "denn", "der", "dich", "die", "dies",
    "diese", "dieser", "doch", "dort", "durch", "euch", "euer", "eine", "einen", "einem",
    "einer", "etwas", "frau", "ganz", "geht", "genau", "gern", "gute", "guten", "habe",
    "haben", "hallo", "hast", "hatte", "haus", "herr", "heute", "hier", "ihnen", "ihre",
    "immer", "jetzt", "kann", "kein", "keine", "klar", "komm", "kommt", "leben", "leute",
    "mach", "macht", "mann", "mehr", "mein", "meine", "mich", "muss", "nach", "nein",
    "nicht", "nichts", "noch", "oder", "okay", "sagen", "sagt", "schon", "sehr", "sein",
    "seine", "sich", "sind", "tag", "über", "unter", "viel", "viele", "vom", "wahr",
    "wann", "warte", "warum", "weil", "weiß", "weit", "wenn", "wird", "wirklich", "woher",
    "wohl", "zeit",
}


def is_substantive_cue(cue: dict) -> bool:
    txt = " ".join(cue["lines"])
    words = re.findall(r"[A-Za-zÄÖÜäöüß]{4,}", txt)
    non_trivial = [w for w in words if w.lower() not in TRIVIAL_SHORT_WORDS]
    return any(len(w) >= 5 for w in non_trivial) or len(non_trivial) >= 2


def build_coverage_audit(de_cues: list, glossed_ids: set, level: str, metrics: dict) -> dict:
    total = len(de_cues)
    glossed_total = sum(1 for c in de_cues if c["id"] in glossed_ids)
    glossed_pct = round((glossed_total / total) * 100, 1) if total else 0.0

    # 6 even timeline buckets across the episode
    n_buckets = min(6, max(1, total // 40)) if total else 1
    bucket_size = math.ceil(total / n_buckets) if total else 1
    segments = []
    for b in range(n_buckets):
        sl = de_cues[b * bucket_size : (b + 1) * bucket_size]
        if not sl:
            continue
        g_cnt = sum(1 for c in sl if c["id"] in glossed_ids)
        pct = round((g_cnt / len(sl)) * 100, 1)
        start_lbl = ms_to_mmss(sl[0]["start_ms"])
        end_lbl = ms_to_mmss(sl[-1]["end_ms"])
        segments.append(
            {
                "label": f"{start_lbl}–{end_lbl}",
                "start_ts": start_lbl,
                "end_ts": end_lbl,
                "cues": len(sl),
                "glossed": g_cnt,
                "pct": pct,
                "first_id": sl[0]["id"],
                "last_id": sl[-1]["id"],
            }
        )

    # Longest consecutive unglossed gap (both raw and substantive)
    max_gap = 0
    max_sub_gap = 0
    max_gap_start = ""
    max_gap_end = ""
    cur_gap = 0
    cur_sub_gap = 0
    cur_start = ""
    for c in de_cues:
        if c["id"] in glossed_ids:
            cur_gap = 0
            cur_sub_gap = 0
            cur_start = ""
        else:
            if cur_gap == 0:
                cur_start = ms_to_mmss(c["start_ms"])
            cur_gap += 1
            if is_substantive_cue(c):
                cur_sub_gap += 1
            if cur_sub_gap > max_sub_gap or (cur_sub_gap == max_sub_gap and cur_gap > max_gap):
                max_sub_gap = cur_sub_gap
                max_gap = cur_gap
                max_gap_start = cur_start
                max_gap_end = ms_to_mmss(c["end_ms"])

    warnings = list(metrics.get("warnings", []))
    min_overall = 10.0 if level == "B2" else 22.0
    min_seg = 6.0 if level == "B2" else 15.0
    max_allowed_sub_gap = 42 if level == "B2" else 28

    if total >= 30 and glossed_pct < min_overall:
        warnings.append(
            f"Overall gloss coverage is unusually low ({glossed_pct:.1f}% for level {level})."
        )
    low_segs = [s for s in segments if s["cues"] >= 20 and s["pct"] < min_seg]
    if low_segs:
        seg_desc = ", ".join(f"{s['label']} ({s['pct']:.0f}%)" for s in low_segs)
        warnings.append(f"Low coverage detected in segment(s): {seg_desc}.")
    if max_sub_gap >= max_allowed_sub_gap:
        warnings.append(
            f"Long unglossed stretch of {max_gap} cues ({max_gap_start}–{max_gap_end})."
        )

    return {
        "ok": len(warnings) == 0,
        "total_cues": total,
        "glossed_cues": glossed_total,
        "glossed_pct": glossed_pct,
        "segments": segments,
        "max_gap_cues": max_gap,
        "max_gap_substantive": max_sub_gap,
        "max_gap_range": f"{max_gap_start}–{max_gap_end}" if max_gap else "",
        "repaired_slices": metrics.get("repaired_slices", 0),
        "truncations_recovered": metrics.get("truncations_recovered", 0),
        "safety_splits": metrics.get("safety_splits", 0),
        "warnings": warnings,
    }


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
    all_preview_cues = []
    glossed_ids = set()
    total_skipped = 0

    for c in de_cues:
        cid = c["id"]
        raw_glosses = gloss_map.get(cid, [])
        hl_de, ordered, prev_segs, skipped = highlight_german(c["lines"], raw_glosses)
        total_skipped += skipped
        counts[len(ordered)] = counts.get(len(ordered), 0) + 1
        start_a, end_a = srt_ts_to_ass(c["start"]), srt_ts_to_ass(c["end"])

        if ordered:
            glossed_ids.add(cid)
            gloss_parts = []
            for slot, g in enumerate(ordered):
                fr_txt = g["fr"].replace("{", "｛").replace("}", "｝")
                gloss_parts.append(f"{{\\c{SLOT_COLORS[slot]}}}{fr_txt}")
            sep = f"{{\\c{SEP_COLOR}}}  ·  "
            text = f"{hl_de}\\N{{\\rGloss}}{sep.join(gloss_parts)}"
            all_preview_cues.append(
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

    preview_cues = sample_evenly(all_preview_cues, limit=72)
    return "\n".join(lines) + "\n", counts, preview_cues, total_skipped, glossed_ids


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
        if fr_clean:
            preview_cues.append(
                {
                    "id": c["id"],
                    "ts": c["start"][:8],
                    "segs": [{"t": "\n".join(c["lines"]), "slot": -1}],
                    "glosses": [fref.replace(" / ", " ")],
                }
            )
    return "\n".join(lines) + "\n", sample_evenly(preview_cues, limit=72)


def _format_chunk_lines(c_de: list, c_fr: list, repair_note: str = "") -> str:
    lines = []
    for c, fref in zip(c_de, c_fr):
        de_line = " / ".join(c["lines"])
        lines.append(f"{c['id']} | {de_line} || {fref}" if fref else f"{c['id']} | {de_line}")
    body = "\n".join(lines)
    if repair_note:
        return f"{repair_note}\n\n{body}"
    return body


def _find_uncovered_slices(c_de: list, local_map: dict, level: str) -> list:
    """Detect tail cutoffs or large internal unglossed stretches inside a chunk."""
    min_tail_sub = 22 if level == "B2" else 13
    min_int_sub = 30 if level == "B2" else 20

    # Find contiguous runs of unglossed indices
    runs = []
    run_start = None
    sub_cnt = 0
    for idx, cue in enumerate(c_de):
        if cue["id"] in local_map:
            if run_start is not None:
                runs.append((run_start, idx, sub_cnt, False))
                run_start = None
                sub_cnt = 0
        else:
            if run_start is None:
                run_start = idx
                sub_cnt = 0
            if is_substantive_cue(cue):
                sub_cnt += 1
    if run_start is not None:
        runs.append((run_start, len(c_de), sub_cnt, True))

    missing = []
    for s, e, sc, is_tail in runs:
        threshold = min_tail_sub if is_tail else min_int_sub
        if sc >= threshold:
            missing.append((s, e, is_tail))
    return missing


def process_chunk_reliably(
    api_key: str,
    model_id: str,
    sys_prompt: str,
    level: str,
    c_de: list,
    c_fr: list,
    gloss_map: dict,
    cancel_event: threading.Event,
    metrics: dict,
    on_status=None,
    depth: int = 0,
    allow_repair: bool = True,
    repair_note: str = "",
):
    if not c_de:
        return
    if cancel_event.is_set():
        raise RuntimeError("Cancelled by user")

    chunk_text = _format_chunk_lines(c_de, c_fr, repair_note=repair_note)
    res = gemini_generate_chunk(
        api_key, model_id, sys_prompt, chunk_text, cancel_event, on_status=on_status
    )

    usage = res.get("usage") or {}
    metrics["output_tokens"] = metrics.get("output_tokens", 0) + int(usage.get("candidatesTokenCount") or 0)
    metrics["thought_tokens"] = metrics.get("thought_tokens", 0) + int(usage.get("thoughtsTokenCount") or 0)

    finish = (res.get("finish_reason") or "STOP").upper()
    valid_ids = {c["id"] for c in c_de}
    local_map = {}
    parsed_ids = parse_gloss_lines(res.get("text", ""), local_map, valid_ids=valid_ids)

    # Case 1: Blocked / safety / empty non-STOP response -> bisect into smaller slices
    if finish not in ("STOP", "MAX_TOKENS") or (not res.get("text", "").strip() and finish != "STOP"):
        if len(c_de) > 16 and depth < 3:
            metrics["safety_splits"] = metrics.get("safety_splits", 0) + 1
            mid = len(c_de) // 2
            if on_status:
                on_status(
                    f"Chunk blocked ({finish}) on cues {c_de[0]['id']}–{c_de[-1]['id']} — splitting cleanly..."
                )
            process_chunk_reliably(
                api_key, model_id, sys_prompt, level, c_de[:mid], c_fr[:mid],
                gloss_map, cancel_event, metrics, on_status=on_status, depth=depth + 1, allow_repair=allow_repair,
            )
            process_chunk_reliably(
                api_key, model_id, sys_prompt, level, c_de[mid:], c_fr[mid:],
                gloss_map, cancel_event, metrics, on_status=on_status, depth=depth + 1, allow_repair=allow_repair,
            )
            return
        metrics.setdefault("warnings", []).append(
            f"Cues {c_de[0]['id']}–{c_de[-1]['id']} returned finishReason={finish}."
        )
        gloss_map.update(local_map)
        return

    # Case 2: Output truncated by MAX_TOKENS -> discard potentially partial last line and continue remaining cues!
    if finish == "MAX_TOKENS":
        metrics["truncations_recovered"] = metrics.get("truncations_recovered", 0) + 1
        if len(local_map) >= 2 and depth < 5:
            last_id = max(local_map.keys())
            # Drop the very last cue because it may have been cut mid-word or mid-gloss
            del local_map[last_id]
            gloss_map.update(local_map)
            last_safe_id = max(local_map.keys())
            resume_idx = next((i for i, c in enumerate(c_de) if c["id"] > last_safe_id), len(c_de))
            if resume_idx < len(c_de):
                if on_status:
                    on_status(
                        f"Output limit hit at cue {last_id} — auto-continuing cues {c_de[resume_idx]['id']}–{c_de[-1]['id']}..."
                    )
                process_chunk_reliably(
                    api_key, model_id, sys_prompt, level, c_de[resume_idx:], c_fr[resume_idx:],
                    gloss_map, cancel_event, metrics, on_status=on_status, depth=depth + 1, allow_repair=allow_repair,
                )
            return
        if len(c_de) > 16 and depth < 4:
            mid = len(c_de) // 2
            if on_status:
                on_status(
                    f"Output limit hit on cues {c_de[0]['id']}–{c_de[-1]['id']} — splitting chunk in half..."
                )
            process_chunk_reliably(
                api_key, model_id, sys_prompt, level, c_de[:mid], c_fr[:mid],
                gloss_map, cancel_event, metrics, on_status=on_status, depth=depth + 1, allow_repair=allow_repair,
            )
            process_chunk_reliably(
                api_key, model_id, sys_prompt, level, c_de[mid:], c_fr[mid:],
                gloss_map, cancel_event, metrics, on_status=on_status, depth=depth + 1, allow_repair=allow_repair,
            )
            return
        gloss_map.update(local_map)
        metrics.setdefault("warnings", []).append(
            f"Cues {c_de[0]['id']}–{c_de[-1]['id']} still hit MAX_TOKENS after splitting."
        )
        return

    # Case 3: Normal STOP -> verify coverage across the entire chunk (catch early stopping / skipped gaps)
    gloss_map.update(local_map)
    if not allow_repair or len(c_de) < 18 or depth >= 4:
        return

    sub_total = sum(1 for c in c_de if is_substantive_cue(c))
    min_ratio = 0.08 if level == "B2" else 0.16
    if sub_total >= 12 and (len(local_map) / sub_total) < min_ratio:
        metrics["repaired_slices"] = metrics.get("repaired_slices", 0) + 1
        if on_status:
            on_status(
                f"Low gloss density on cues {c_de[0]['id']}–{c_de[-1]['id']} ({len(local_map)}/{len(c_de)}) — re-inspecting thoroughly..."
            )
        note = (
            f"IMPORTANT: Inspect EVERY cue from ID {c_de[0]['id']} to {c_de[-1]['id']} carefully "
            f"following ALL rules in the system instructions. Do NOT skip hard B1+ nouns, non-basic/separable verbs, "
            f"idioms, or awkward literal translations."
        )
        process_chunk_reliably(
            api_key, model_id, sys_prompt, level, c_de, c_fr,
            gloss_map, cancel_event, metrics, on_status=on_status, depth=depth + 1,
            allow_repair=False, repair_note=note,
        )
        return

    uncovered = _find_uncovered_slices(c_de, local_map, level)
    for s_idx, e_idx, is_tail in uncovered:
        sub_de = c_de[s_idx:e_idx]
        sub_fr = c_fr[s_idx:e_idx]
        metrics["repaired_slices"] = metrics.get("repaired_slices", 0) + 1
        kind = "remaining tail" if is_tail else "uncovered gap"
        if on_status:
            on_status(
                f"Auto-completing {kind} (cues {sub_de[0]['id']}–{sub_de[-1]['id']})..."
            )
        note = (
            f"CONTINUATION: You stopped before finishing or skipped cues {sub_de[0]['id']}–{sub_de[-1]['id']}. "
            f"Inspect EVERY cue below from ID {sub_de[0]['id']} to {sub_de[-1]['id']} strictly following all rules."
        )
        process_chunk_reliably(
            api_key, model_id, sys_prompt, level, sub_de, sub_fr,
            gloss_map, cancel_event, metrics, on_status=on_status, depth=depth + 1,
            allow_repair=False, repair_note=note,
        )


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

        update(status="running", percent=4, message="Inspecting & aligning German & French subtitles...")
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
            update(percent=7, message="Auto-detecting best free Gemini Flash model...")
            models = gemini_list_models(api_key)
            if not models:
                raise RuntimeError("No compatible Gemini Flash models found for this API key.")
            model_id = models[0]["id"]
            save_config({"model": model_id})

        n_chunks = max(1, math.ceil(len(de_cues) / MAX_CUES_PER_CHUNK))
        chunk_size = math.ceil(len(de_cues) / n_chunks)
        sys_prompt, rules_info = build_system_prompt(level)
        gloss_map = {}
        metrics = {
            "repaired_slices": 0,
            "truncations_recovered": 0,
            "safety_splits": 0,
            "output_tokens": 0,
            "thought_tokens": 0,
            "warnings": [],
        }

        update(
            percent=10,
            chunks_done=0,
            chunks_total=n_chunks,
            model=model_id,
            rules_file=rules_info["name"] if rules_info["exists"] else "embedded fallback",
            message=f"Loaded {rules_info['name']} · sending chunk 1 / {n_chunks} to {model_id}...",
        )

        for idx in range(n_chunks):
            if cancel_event.is_set():
                raise RuntimeError("Cancelled by user")
            c_de = de_cues[idx * chunk_size : (idx + 1) * chunk_size]
            c_fr = fr_refs[idx * chunk_size : (idx + 1) * chunk_size]
            base_pct = 10 + int((idx / n_chunks) * 80)

            def status_cb(msg, pct=base_pct):
                update(message=f"[Chunk {idx + 1}/{n_chunks}] {msg}", percent=pct)

            ts_span = f"{ms_to_mmss(c_de[0]['start_ms'])}–{ms_to_mmss(c_de[-1]['end_ms'])}"
            update(
                message=f"Analyzing chunk {idx + 1} / {n_chunks} ({ts_span} · cues {c_de[0]['id']}–{c_de[-1]['id']}) with {model_id}...",
                percent=base_pct,
            )
            process_chunk_reliably(
                api_key,
                model_id,
                sys_prompt,
                level,
                c_de,
                c_fr,
                gloss_map,
                cancel_event,
                metrics,
                on_status=status_cb,
            )
            update(chunks_done=idx + 1, percent=10 + int(((idx + 1) / n_chunks) * 80))

            if idx + 1 < n_chunks:
                for _ in range(3):
                    if cancel_event.is_set():
                        raise RuntimeError("Cancelled by user")
                    time.sleep(0.5)

        update(percent=93, message="Verifying episode coverage & building VLC .ass file...")
        ass_content, counts, preview_cues, skipped, glossed_ids = build_gloss_ass(
            ep_stem, de_cues, gloss_map, font_scale
        )
        audit = build_coverage_audit(de_cues, glossed_ids, level, metrics)

        out_path = out_dir / f"{ep_stem}-de-fr-gloss.ass"
        out_path.write_text(ass_content, encoding="utf-8-sig", newline="\r\n")

        update(
            status="done",
            percent=100,
            message=f"Saved {out_path.name} ({audit['glossed_cues']}/{audit['total_cues']} cues glossed)",
            output_name=out_path.name,
            output_path=str(out_path),
            total_cues=len(de_cues),
            audit=audit,
            stats={
                "mode": "gloss",
                "cues": len(de_cues),
                "counts": counts,
                "skipped": skipped,
                "model": model_id,
                "level": level,
                "rules_file": rules_info["name"] if rules_info["exists"] else "embedded fallback",
                "chunks": n_chunks,
                "repaired_slices": metrics["repaired_slices"],
                "truncations_recovered": metrics["truncations_recovered"],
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


def _no_window_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


def find_ffmpeg():
    appdata = os.environ.get("APPDATA", "")
    localapp = os.environ.get("LOCALAPPDATA", "")
    candidates = [
        APP_EXE_DIR / "ffmpeg" / "ffmpeg.exe",
        FFMPEG_INSTALL_DIR / "ffmpeg.exe",
        APP_DIR / "ffmpeg" / "ffmpeg.exe",
    ]
    found = shutil.which("ffmpeg")
    if found:
        candidates.append(Path(found))
    candidates.extend(
        [
            Path(appdata) / "Subtitle Edit" / "ffmpeg" / "ffmpeg.exe",
            Path(appdata) / "Subtitle Edit" / "ffmpeg.exe",
            Path(localapp) / "Subtitle Edit" / "ffmpeg" / "ffmpeg.exe",
            Path(localapp) / "Subtitle Edit" / "ffmpeg.exe",
            Path(r"C:\Program Files (x86)\FormatFactory\ffmpeg.exe"),
            Path(r"C:\Program Files\FormatFactory\ffmpeg.exe"),
            Path(r"C:\Program Files\Subtitle Edit\ffmpeg\ffmpeg.exe"),
            Path(r"C:\ffmpeg\bin\ffmpeg.exe"),
            Path(r"C:\ffmpeg\ffmpeg.exe"),
        ]
    )
    for c in candidates:
        if str(c) and c.is_file():
            return c
    return None


def ensure_ffmpeg(on_status=None) -> Path:
    ff = find_ffmpeg()
    if ff:
        return ff
    if sys.platform != "win32":
        raise RuntimeError("FFmpeg not found. Install ffmpeg on your system PATH and try again.")
    dest_dir = FFMPEG_INSTALL_DIR
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_exe = dest_dir / "ffmpeg.exe"
    if on_status:
        on_status("Downloading standalone FFmpeg once (automatic)...")
    api_req = urllib.request.Request(
        "https://api.github.com/repos/BtbN/FFmpeg-Builds/releases/latest",
        headers={"User-Agent": "KinoKlar/2.0"},
    )
    with urllib.request.urlopen(api_req, timeout=25) as resp:
        rel = json.loads(resp.read().decode("utf-8"))
    dl_url = None
    for asset in rel.get("assets", []):
        name = asset.get("name", "")
        if "win64-gpl.zip" in name and "shared" not in name:
            dl_url = asset.get("browser_download_url")
            break
    if not dl_url:
        raise RuntimeError("FFmpeg not found and could not locate automatic Windows build.")
    with tempfile.TemporaryDirectory(prefix="kinoklar_ff_") as td:
        zip_path = Path(td) / "ffmpeg.zip"
        dl_req = urllib.request.Request(dl_url, headers={"User-Agent": "KinoKlar/2.0"})
        with urllib.request.urlopen(dl_req, timeout=300) as r, open(zip_path, "wb") as out_f:
            shutil.copyfileobj(r, out_f)
        with zipfile.ZipFile(zip_path) as zf:
            for member in zf.namelist():
                if member.lower().endswith("/bin/ffmpeg.exe") or member.lower() == "ffmpeg.exe":
                    with zf.open(member) as src, open(dest_exe, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    break
    if not dest_exe.is_file():
        raise RuntimeError("Downloaded FFmpeg archive did not contain ffmpeg.exe.")
    return dest_exe


def probe_media_file(video_path: Path) -> dict:
    ff = find_ffmpeg()
    if not ff:
        return {
            "path": str(video_path),
            "name": video_path.name,
            "size_mb": round(video_path.stat().st_size / (1024 * 1024), 1),
            "duration_sec": 0.0,
            "duration_str": "Ready (auto-FFmpeg)",
            "audio_streams": [],
            "default_audio_idx": 0,
        }
    proc = subprocess.run(
        [str(ff), "-hide_banner", "-i", str(video_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=_no_window_flags(),
        timeout=25,
    )
    info = proc.stderr or ""
    dur_sec = 0.0
    m_dur = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", info)
    if m_dur:
        dur_sec = int(m_dur.group(1)) * 3600 + int(m_dur.group(2)) * 60 + float(m_dur.group(3))

    streams = []
    audio_idx = 0
    for line in info.splitlines():
        m = re.search(r"Stream #(\d+:\d+)(?:\(([^)]+)\))?(?:\[[^\]]+\])?:\s*Audio:\s*(.+)", line)
        if m:
            spec, lang, desc = m.group(1), (m.group(2) or "und").lower(), m.group(3).strip()
            codec = desc.split(",")[0].split()[0]
            short_desc = ", ".join(p.strip() for p in desc.split(",")[:3])
            streams.append(
                {
                    "audio_idx": audio_idx,
                    "spec": spec,
                    "lang": lang,
                    "codec": codec,
                    "label": f"Track {audio_idx + 1} ({lang}) · {short_desc}",
                }
            )
            audio_idx += 1

    # Prefer German audio track automatically if multiple tracks exist
    default_idx = 0
    for s in streams:
        if s["lang"] in ("de", "deu", "ger", "german", "deutsch"):
            default_idx = s["audio_idx"]
            break

    return {
        "path": str(video_path),
        "name": video_path.name,
        "size_mb": round(video_path.stat().st_size / (1024 * 1024), 1),
        "duration_sec": round(dur_sec, 1),
        "duration_str": ms_to_mmss(int(dur_sec * 1000)) if dur_sec > 0 else "Unknown",
        "audio_streams": streams,
        "default_audio_idx": default_idx,
    }


def _find_kinoklar_hwnd(title_prefix: str = "KinoKlar"):
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.windll.user32
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        found = []

        def cb(hwnd, lparam):
            if user32.IsWindowVisible(hwnd):
                buf = ctypes.create_unicode_buffer(256)
                if user32.GetWindowTextW(hwnd, buf, 256) > 0 and buf.value.startswith(title_prefix):
                    found.append(hwnd)
            return True

        user32.EnumWindows(WNDENUMPROC(cb), 0)
        return found[0] if found else None
    except Exception:
        return None


def pick_local_video_file() -> str:
    """Open native Windows Explorer file picker via Win32 GetOpenFileNameW (works cleanly in frozen .exe)."""
    if sys.platform != "win32":
        return ""

    class OPENFILENAMEW(ctypes.Structure):
        _fields_ = [
            ("lStructSize", wintypes.DWORD),
            ("hwndOwner", wintypes.HWND),
            ("hInstance", wintypes.HINSTANCE),
            ("lpstrFilter", wintypes.LPCWSTR),
            ("lpstrCustomFilter", wintypes.LPWSTR),
            ("nMaxCustFilter", wintypes.DWORD),
            ("nFilterIndex", wintypes.DWORD),
            ("lpstrFile", wintypes.LPWSTR),
            ("nMaxFile", wintypes.DWORD),
            ("lpstrFileTitle", wintypes.LPWSTR),
            ("nMaxFileTitle", wintypes.DWORD),
            ("lpstrInitialDir", wintypes.LPCWSTR),
            ("lpstrTitle", wintypes.LPCWSTR),
            ("Flags", wintypes.DWORD),
            ("nFileOffset", wintypes.WORD),
            ("nFileExtension", wintypes.WORD),
            ("lpstrDefExt", wintypes.LPCWSTR),
            ("lCustData", wintypes.LPARAM),
            ("lpfnHook", ctypes.c_void_p),
            ("lpTemplateName", wintypes.LPCWSTR),
            ("pvReserved", ctypes.c_void_p),
            ("dwReserved", wintypes.DWORD),
            ("FlagsEx", wintypes.DWORD),
        ]

    comdlg32 = ctypes.windll.comdlg32
    comdlg32.GetOpenFileNameW.argtypes = [ctypes.POINTER(OPENFILENAMEW)]
    comdlg32.GetOpenFileNameW.restype = wintypes.BOOL

    buf = ctypes.create_unicode_buffer(32768)
    flt = (
        "Video & Audio Files (*.mkv;*.mp4;*.ts;*.avi;*.mov;*.m4v;*.webm;*.mp3;*.wav;*.m4a;*.flac)\0"
        "*.mkv;*.mp4;*.ts;*.avi;*.mov;*.m4v;*.webm;*.mp3;*.wav;*.m4a;*.flac\0"
        "All Files (*.*)\0*.*\0\0"
    )
    ofn = OPENFILENAMEW()
    ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
    ofn.hwndOwner = _find_kinoklar_hwnd(APP_NAME)
    ofn.lpstrFilter = flt
    ofn.nFilterIndex = 1
    ofn.lpstrFile = ctypes.cast(buf, wintypes.LPWSTR)
    ofn.nMaxFile = len(buf)
    ofn.lpstrTitle = "Select German Video or Audio File — KinoKlar"
    # OFN_EXPLORER | OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST | OFN_NOCHANGEDIR
    ofn.Flags = 0x00080000 | 0x00001000 | 0x00000800 | 0x00000008

    try:
        ctypes.windll.ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED for modern Explorer dialog
    except Exception:
        pass
    if comdlg32.GetOpenFileNameW(ctypes.byref(ofn)):
        return buf.value.strip()
    return ""


def groq_test_key(api_key: str) -> list:
    url = f"{GROQ_API_BASE}/models"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "KinoKlar/2.0",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    avail_ids = {m.get("id", "") for m in data.get("data", [])}
    whisper_models = [m for m in GROQ_WHISPER_MODELS if m["id"] in avail_ids]
    return whisper_models or list(GROQ_WHISPER_MODELS)


def _build_multipart_form(fields: list, files: list) -> tuple:
    boundary = f"----KinoKlarBoundary{uuid.uuid4().hex}"
    chunks = []
    for name, val in fields:
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8"))
        chunks.append(f"{val}\r\n".encode("utf-8"))
    for name, filename, content_type, data in files:
        safe_fn = filename.replace('"', "_")
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(
            f'Content-Disposition: form-data; name="{name}"; filename="{safe_fn}"\r\n'.encode("utf-8")
        )
        chunks.append(f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"))
        chunks.append(data)
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return f"multipart/form-data; boundary={boundary}", b"".join(chunks)


def groq_transcribe_mp3(
    api_key: str,
    model_id: str,
    mp3_bytes: bytes,
    filename: str,
    language: str,
    cancel_event: threading.Event,
    on_status=None,
) -> dict:
    url = f"{GROQ_API_BASE}/audio/transcriptions"
    fields = [
        ("model", model_id),
        ("language", language),
        ("response_format", "verbose_json"),
        ("temperature", "0"),
        ("timestamp_granularities[]", "segment"),
        ("timestamp_granularities[]", "word"),
    ]
    ctype, body = _build_multipart_form(fields, [("file", filename, "audio/mpeg", mp3_bytes)])

    last_err = None
    for attempt in range(5):
        if cancel_event.is_set():
            raise RuntimeError("Cancelled by user")
        req = urllib.request.Request(
            url,
            data=body,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": ctype,
                "User-Agent": "KinoKlar/2.0",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=240) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            err_body = ""
            try:
                err_body = e.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            if e.code in (429, 500, 502, 503):
                wait_s = _extract_retry_seconds(err_body, getattr(e, "headers", None), attempt)
                last_err = f"Groq HTTP {e.code} (rate limit/busy) — waiting {wait_s}s (retry {attempt + 1}/5)..."
                if on_status:
                    on_status(last_err)
                for _ in range(wait_s * 2):
                    if cancel_event.is_set():
                        raise RuntimeError("Cancelled by user")
                    time.sleep(0.5)
                continue
            msg = f"Groq API error HTTP {e.code}"
            try:
                detail = json.loads(err_body).get("error", {}).get("message")
                if detail:
                    msg = f"{msg}: {detail}"
            except Exception:
                if err_body:
                    msg = f"{msg}: {err_body[:250]}"
            raise RuntimeError(msg) from e
        except (urllib.error.URLError, TimeoutError, socket.timeout) as e:
            last_err = f"Groq network error ({getattr(e, 'reason', e)}) — retrying..."
            if on_status:
                on_status(last_err)
            for _ in range(6):
                if cancel_event.is_set():
                    raise RuntimeError("Cancelled by user")
                time.sleep(0.5)
            continue
    raise RuntimeError(last_err or "Groq transcription failed after retries.")


HALLUCINATION_RE = re.compile(
    r"(?:untertitel\s+(?:der|von)|amara\.org|vielen\s+dank\s+fürs\s+zuschauen|"
    r"danke\s+fürs\s+zuschauen|abonnieren|copyright\s+(?:wdr|swr|zdf|ard|ndr|br)|"
    r"untertitelung|www\.[a-z0-9\-]+\.[a-z]{2,})",
    re.IGNORECASE,
)


def _wrap_caption_lines(text: str, max_line: int = 42) -> list:
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= max_line:
        return [text]
    words = text.split(" ")
    # Find split closest to middle so both lines are visually balanced
    best_split = None
    best_score = 10**9
    for i in range(1, len(words)):
        l1 = " ".join(words[:i])
        l2 = " ".join(words[i:])
        if len(l1) <= max_line + 4 and len(l2) <= max_line + 4:
            score = abs(len(l1) - len(l2))
            if score < best_score:
                best_score = score
                best_split = (l1, l2)
    if best_split:
        return [best_split[0], best_split[1]]
    mid = len(words) // 2
    return [" ".join(words[:mid]), " ".join(words[mid:])]


def _split_long_segment_with_words(seg_text: str, seg_start: float, seg_end: float, seg_words: list) -> list:
    """Split long Whisper segments into crisp broadcast-length captions (<= 80 chars, <= 6s)."""
    clean = re.sub(r"\s+", " ", seg_text).strip()
    if not clean:
        return []
    if len(clean) <= 82 and (seg_end - seg_start) <= 6.5:
        return [(seg_start, seg_end, clean)]

    # Use word timestamps if available to cut cleanly at punctuation or length limits
    if seg_words and len(seg_words) >= 4:
        chunks = []
        cur_words = []
        cur_len = 0
        for idx, w in enumerate(seg_words):
            wt = str(w.get("word", "")).strip()
            if not wt:
                continue
            cur_words.append(w)
            cur_len += len(wt) + (1 if cur_len else 0)
            dur = float(w.get("end", seg_end)) - float(cur_words[0].get("start", seg_start))
            at_punct = bool(re.search(r"[.!?…]$", wt))
            at_comma = wt.endswith(",") and cur_len >= 42
            is_last = idx == len(seg_words) - 1
            if is_last or (at_punct and cur_len >= 22) or at_comma or cur_len >= 76 or dur >= 5.5:
                txt = " ".join(str(x.get("word", "")).strip() for x in cur_words).strip()
                txt = re.sub(r"\s+([.,!?;:])", r"\1", txt)
                s_t = float(cur_words[0].get("start", seg_start))
                e_t = float(cur_words[-1].get("end", seg_end))
                if txt:
                    chunks.append((s_t, max(s_t + 0.4, e_t), txt))
                cur_words = []
                cur_len = 0
        if chunks:
            return chunks

    # Fallback: proportional split on sentence boundary
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", clean) if p.strip()]
    if len(parts) <= 1:
        return [(seg_start, seg_end, clean)]
    total_chars = max(1, sum(len(p) for p in parts))
    out = []
    cur_t = seg_start
    total_dur = max(0.5, seg_end - seg_start)
    for i, p in enumerate(parts):
        frac = len(p) / total_chars
        next_t = seg_end if i == len(parts) - 1 else cur_t + total_dur * frac
        out.append((cur_t, next_t, p))
        cur_t = next_t
    return out


def whisper_response_to_cues(resp: dict, offset_sec: float = 0.0) -> list:
    segments = resp.get("segments") or []
    all_words = resp.get("words") or []
    raw_cues = []

    w_ptr = 0
    n_words = len(all_words)
    for seg in segments:
        txt = re.sub(r"\s+", " ", str(seg.get("text", ""))).strip()
        if not txt:
            continue
        no_speech = float(seg.get("no_speech_prob") or 0.0)
        comp_ratio = float(seg.get("compression_ratio") or 1.0)
        if no_speech > 0.85 or comp_ratio > 2.4:
            continue
        if no_speech > 0.45 and HALLUCINATION_RE.search(txt):
            continue
        s_t = float(seg.get("start") or 0.0)
        e_t = float(seg.get("end") or (s_t + 1.0))
        if e_t <= s_t:
            e_t = s_t + 0.8

        # Gather words falling inside this segment window
        seg_words = []
        while w_ptr < n_words and float(all_words[w_ptr].get("end", 0.0)) < s_t - 0.15:
            w_ptr += 1
        k = w_ptr
        while k < n_words and float(all_words[k].get("start", 0.0)) <= e_t + 0.15:
            seg_words.append(all_words[k])
            k += 1

        for cs, ce, ctxt in _split_long_segment_with_words(txt, s_t, e_t, seg_words):
            raw_cues.append((offset_sec + cs, offset_sec + ce, ctxt))

    return raw_cues


def ms_to_srt_ts(ms: int) -> str:
    ms = max(0, int(round(ms)))
    h = ms // 3600000
    m = (ms % 3600000) // 60000
    s = (ms % 60000) // 1000
    rem = ms % 1000
    return f"{h:02d}:{m:02d}:{s:02d},{rem:03d}"


def build_srt_from_raw_cues(raw_cues: list) -> str:
    # Sort, remove exact duplicate neighbor loops, clamp overlaps, wrap cleanly
    raw_cues.sort(key=lambda x: x[0])
    cleaned = []
    for s_sec, e_sec, txt in raw_cues:
        if cleaned and cleaned[-1][2].lower() == txt.lower() and (s_sec - cleaned[-1][1]) < 1.5:
            continue
        cleaned.append([int(round(s_sec * 1000)), int(round(e_sec * 1000)), txt])

    for i in range(len(cleaned)):
        s_ms, e_ms, _ = cleaned[i]
        if e_ms < s_ms + 700:
            e_ms = s_ms + 900
        if i + 1 < len(cleaned):
            next_s = cleaned[i + 1][0]
            if e_ms > next_s - 40:
                e_ms = max(s_ms + 300, next_s - 40)
        cleaned[i][1] = e_ms

    blocks = []
    for idx, (s_ms, e_ms, txt) in enumerate(cleaned, 1):
        lines = _wrap_caption_lines(txt, max_line=42)
        blocks.append(f"{idx}\n{ms_to_srt_ts(s_ms)} --> {ms_to_srt_ts(e_ms)}\n" + "\n".join(lines))
    return "\n\n".join(blocks) + "\n"


def run_transcribe_job(job_id: str, params: dict, cancel_event: threading.Event):
    def update(**kw):
        with JOBS_LOCK:
            JOBS[job_id].update(kw)

    t0 = time.time()
    try:
        cfg = load_config()
        groq_key = cfg.get("groq_api_key", "").strip()
        if not groq_key:
            raise RuntimeError("No Groq API key set. Open API Settings and paste your free Groq key from console.groq.com.")

        ff = ensure_ffmpeg(on_status=lambda m: update(percent=4, message=m))

        video_path = Path(str(params.get("video_path") or "").strip())
        if not video_path.exists() or not video_path.is_file():
            raise RuntimeError("Selected video/audio file not found.")

        model_id = str(params.get("groq_model") or cfg.get("groq_model") or GROQ_DEFAULT_MODEL).strip()
        audio_idx = int(params.get("audio_idx") or 0)
        language = str(params.get("language") or "de").strip()

        update(status="running", percent=6, message=f"Inspecting media streams for {video_path.name}...")
        info = probe_media_file(video_path)
        dur_sec = float(info["duration_sec"] or 0.0)

        # Decide single MP3 extract vs chunked 30-min extracts (stays well under Groq's 25 MB limit)
        if dur_sec <= 0 or dur_sec <= GROQ_SINGLE_CALL_MAX_SEC:
            ranges = [(0.0, None)]
        else:
            ranges = []
            pos = 0.0
            while pos < dur_sec:
                ranges.append((pos, GROQ_CHUNK_SEC))
                pos += GROQ_CHUNK_SEC

        all_raw_cues = []
        with tempfile.TemporaryDirectory(prefix="kinoklar_audio_") as tmpdir:
            tmp = Path(tmpdir)
            for idx, (start_s, span_s) in enumerate(ranges):
                if cancel_event.is_set():
                    raise RuntimeError("Cancelled by user")

                part_lbl = f" (part {idx + 1}/{len(ranges)})" if len(ranges) > 1 else ""
                base_pct = 12 + int((idx / len(ranges)) * 75)
                update(
                    percent=base_pct,
                    message=f"Extracting lightweight mono MP3 audio with FFmpeg{part_lbl}...",
                )

                mp3_path = tmp / f"audio_{idx}.mp3"
                cmd = [str(ff), "-y", "-hide_banner", "-loglevel", "error"]
                if start_s > 0:
                    cmd += ["-ss", f"{start_s:.2f}"]
                cmd += ["-i", str(video_path)]
                if span_s is not None:
                    cmd += ["-t", f"{span_s:.2f}"]
                if info["audio_streams"]:
                    cmd += ["-map", f"0:a:{audio_idx}"]
                cmd += ["-vn", "-ac", "1", "-ar", "16000", "-b:a", "48k", str(mp3_path)]

                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=_no_window_flags(),
                    timeout=300,
                )
                if proc.returncode != 0 or not mp3_path.exists():
                    raise RuntimeError(f"FFmpeg audio extraction failed: {(proc.stderr or '')[:250]}")

                mp3_bytes = mp3_path.read_bytes()
                size_mb = len(mp3_bytes) / (1024 * 1024)
                if size_mb > 24.5:
                    # Re-encode at 32k mono if unexpectedly close to 25 MB
                    cmd_small = [
                        str(ff), "-y", "-hide_banner", "-loglevel", "error",
                        "-i", str(mp3_path), "-ac", "1", "-ar", "16000", "-b:a", "32k",
                        str(tmp / f"audio_{idx}_32k.mp3"),
                    ]
                    subprocess.run(cmd_small, capture_output=True, creationflags=_no_window_flags(), timeout=180)
                    mp3_bytes = (tmp / f"audio_{idx}_32k.mp3").read_bytes()
                    size_mb = len(mp3_bytes) / (1024 * 1024)

                update(
                    percent=base_pct + int(22 / len(ranges)),
                    message=f"Transcribing German audio ({size_mb:.1f} MB) with Groq {model_id}{part_lbl}...",
                )

                def status_cb(msg, pct=base_pct + int(22 / len(ranges))):
                    update(message=msg, percent=pct)

                resp = groq_transcribe_mp3(
                    groq_key,
                    model_id,
                    mp3_bytes,
                    f"audio_{idx}.mp3",
                    language,
                    cancel_event,
                    on_status=status_cb,
                )
                all_raw_cues.extend(whisper_response_to_cues(resp, offset_sec=start_s))

        if not all_raw_cues:
            raise RuntimeError("Groq Whisper returned no speech segments. Check that the selected audio track has German speech.")

        update(percent=92, message="Formatting broadcast captions & saving -de.srt to Sources\\...")
        srt_text = build_srt_from_raw_cues(all_raw_cues)

        src_dir = Path(cfg.get("sources_dir") or str(DEFAULT_SOURCES_DIR))
        src_dir.mkdir(parents=True, exist_ok=True)
        clean_stem = re.sub(r'[<>:"/\\|?*]+', "_", video_path.stem).strip(" ._") or "episode"
        if not re.search(r"[._\-\s](de|deu|ger|german|deutsch)$", clean_stem, re.IGNORECASE):
            srt_name = f"{clean_stem}-de.srt"
        else:
            srt_name = f"{clean_stem}.srt"
        srt_path = src_dir / srt_name
        srt_path.write_text(srt_text, encoding="utf-8-sig", newline="\r\n")

        insp = inspect_subtitles(srt_text, "", de_encoding="utf-8-sig")
        elapsed = round(time.time() - t0, 1)

        update(
            status="done",
            percent=100,
            message=f"Transcribed {insp['de_count']} German captions in {elapsed}s -> {srt_name}",
            de_name=srt_name,
            de_text=srt_text,
            de_count=insp["de_count"],
            srt_path=str(srt_path),
            elapsed_s=elapsed,
            model=model_id,
            inspection=insp,
        )
    except Exception as exc:
        update(status="error", message=str(exc))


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
            rules = load_rules_info()
            self.send_json(
                {
                    "app_name": APP_NAME,
                    "version": APP_VERSION,
                    "author": APP_AUTHOR,
                    "frozen": IS_FROZEN,
                    "config_path": str(CONFIG_PATH),
                    "has_key": bool(cfg.get("api_key")),
                    "masked_key": mask_key(cfg.get("api_key", "")),
                    "model": cfg.get("model", ""),
                    "has_groq_key": bool(cfg.get("groq_api_key")),
                    "masked_groq_key": mask_key(cfg.get("groq_api_key", "")),
                    "groq_model": cfg.get("groq_model", GROQ_DEFAULT_MODEL),
                    "groq_models": GROQ_WHISPER_MODELS,
                    "ffmpeg_found": bool(find_ffmpeg()),
                    "level": cfg.get("level", "A2-B1"),
                    "mode": cfg.get("mode", "gloss"),
                    "font_scale": cfg.get("font_scale", "medium"),
                    "output_dir": cfg.get("output_dir", str(DEFAULT_OUTPUT_DIR)),
                    "sources_dir": cfg.get("sources_dir", str(DEFAULT_SOURCES_DIR)),
                    "rules": {
                        "exists": rules["exists"],
                        "name": rules["name"],
                        "path": rules["path"],
                        "lines": rules["lines"],
                        "chars": rules["chars"],
                    },
                }
            )
            return

        if path == "/api/rules":
            self.send_json(load_rules_info())
            return

        if path == "/api/models":
            cfg = load_config()
            key = cfg.get("api_key", "").strip()
            if not key:
                self.send_json({"models": [], "selected_model": ""})
                return
            try:
                models = gemini_list_models(key)
                self.send_json({"models": models, "selected_model": cfg.get("model", "")})
            except Exception as e:
                self.send_json({"models": [], "error": str(e)}, 400)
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
                    "has_groq_key": bool(cfg.get("groq_api_key")),
                    "masked_groq_key": mask_key(cfg.get("groq_api_key", "")),
                    "groq_model": cfg.get("groq_model", GROQ_DEFAULT_MODEL),
                    "level": cfg.get("level", "A2-B1"),
                    "mode": cfg.get("mode", "gloss"),
                    "font_scale": cfg.get("font_scale", "medium"),
                }
            )
            return

        if path == "/api/test-groq-key":
            raw_key = str(body.get("groq_api_key", "")).strip()
            cfg = load_config()
            key_to_test = raw_key if (raw_key and not raw_key.startswith("••")) else cfg.get("groq_api_key", "")
            if not key_to_test:
                self.send_json({"ok": False, "error": "Please enter your free Groq API key first."}, 400)
                return
            try:
                models = groq_test_key(key_to_test)
                chosen = str(body.get("groq_model") or cfg.get("groq_model") or GROQ_DEFAULT_MODEL).strip()
                if not any(m["id"] == chosen for m in models):
                    chosen = models[0]["id"]
                new_cfg = save_config({"groq_api_key": key_to_test, "groq_model": chosen})
                self.send_json(
                    {
                        "ok": True,
                        "models": models,
                        "selected_model": new_cfg.get("groq_model", GROQ_DEFAULT_MODEL),
                        "masked_key": mask_key(key_to_test),
                    }
                )
            except urllib.error.HTTPError as e:
                detail = ""
                try:
                    detail = json.loads(e.read().decode("utf-8")).get("error", {}).get("message", "")
                except Exception:
                    pass
                self.send_json({"ok": False, "error": f"Groq key rejected (HTTP {e.code}): {detail or e.reason}"}, 400)
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)}, 400)
            return

        if path == "/api/pick-video":
            try:
                picked = pick_local_video_file()
                if not picked:
                    self.send_json({"cancelled": True})
                    return
                info = probe_media_file(Path(picked))
                self.send_json({"cancelled": False, "video": info})
            except Exception as e:
                self.send_json({"error": str(e)}, 400)
            return

        if path == "/api/transcribe":
            jid = uuid.uuid4().hex[:12]
            cancel_ev = threading.Event()
            with JOBS_LOCK:
                JOBS[jid] = {
                    "id": jid,
                    "type": "transcribe",
                    "status": "queued",
                    "percent": 0,
                    "message": "Starting Groq Whisper transcription...",
                    "_cancel": cancel_ev,
                }
            t = threading.Thread(target=run_transcribe_job, args=(jid, body, cancel_ev), daemon=True)
            t.start()
            self.send_json({"job_id": jid})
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
            de_text, de_enc = decode_bytes_smart_with_info(de_p.read_bytes())
            fr_text = ""
            fr_enc = ""
            if fr_file and (src_dir / fr_file).exists():
                fr_text, fr_enc = decode_bytes_smart_with_info((src_dir / fr_file).read_bytes())
            insp = inspect_subtitles(de_text, fr_text, de_encoding=de_enc, fr_encoding=fr_enc)
            self.send_json(
                {
                    "de_name": de_file,
                    "de_text": de_text,
                    "de_count": insp["de_count"],
                    "fr_name": fr_file or None,
                    "fr_text": fr_text,
                    "fr_count": insp["fr_count"],
                    "inspection": insp,
                }
            )
            return

        if path == "/api/inspect":
            de_enc = str(body.get("de_encoding") or "utf-8")
            fr_enc = str(body.get("fr_encoding") or "")
            de_text = body.get("de_text") or ""
            fr_text = body.get("fr_text") or ""
            if body.get("de_b64"):
                de_text, de_enc = decode_bytes_smart_with_info(base64.b64decode(body["de_b64"]))
            if body.get("fr_b64"):
                fr_text, fr_enc = decode_bytes_smart_with_info(base64.b64decode(body["fr_b64"]))
            insp = inspect_subtitles(de_text, fr_text, de_encoding=de_enc, fr_encoding=fr_enc)
            self.send_json(
                {
                    "de_text": de_text,
                    "fr_text": fr_text,
                    "inspection": insp,
                }
            )
            return

        if path == "/api/open-rules":
            if RULES_PATH.exists():
                if sys.platform == "win32":
                    os.startfile(str(RULES_PATH))
                else:
                    subprocess.Popen(["xdg-open", str(RULES_PATH)])
                self.send_json({"ok": True, "path": str(RULES_PATH)})
            else:
                self.send_json({"ok": False, "error": f"{RULES_PATH.name} not found"}, 404)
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
            out_dir = Path(cfg.get("output_dir") or str(DEFAULT_OUTPUT_DIR)).resolve()
            out_dir.mkdir(parents=True, exist_ok=True)
            fname = body.get("filename")
            if fname:
                target = (out_dir / Path(fname).name).resolve()
                if target.exists():
                    reveal_in_explorer(target)
                    self.send_json({"ok": True, "path": str(target)})
                    return
            open_folder_in_explorer(out_dir)
            self.send_json({"ok": True, "path": str(out_dir)})
            return

        self.send_json({"error": "Not found"}, 404)


def reveal_in_explorer(target: Path):
    """Open Windows Explorer directly to target's folder with target selected (safe for spaces, commas, Unicode)."""
    norm = os.path.normpath(str(target.resolve()))
    if sys.platform != "win32":
        subprocess.Popen(["xdg-open", str(target.parent)])
        return
    try:
        ole32 = ctypes.windll.ole32
        shell32 = ctypes.windll.shell32
        ole32.CoInitialize(None)
        shell32.ILCreateFromPathW.argtypes = [wintypes.LPCWSTR]
        shell32.ILCreateFromPathW.restype = ctypes.c_void_p
        shell32.SHOpenFolderAndSelectItems.argtypes = [
            ctypes.c_void_p,
            wintypes.UINT,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        shell32.SHOpenFolderAndSelectItems.restype = ctypes.c_long
        shell32.ILFree.argtypes = [ctypes.c_void_p]
        pidl = shell32.ILCreateFromPathW(norm)
        if pidl:
            try:
                hr = shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0)
                if hr == 0:
                    return
            finally:
                shell32.ILFree(pidl)
    except Exception:
        pass
    # Fallback: keep /select, outside quotes so explorer.exe parses paths with spaces correctly
    subprocess.Popen(f'explorer.exe /select,"{norm}"')


def open_folder_in_explorer(folder: Path):
    norm = os.path.normpath(str(folder.resolve()))
    if sys.platform == "win32":
        os.startfile(norm)
    else:
        subprocess.Popen(["xdg-open", norm])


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
        profile_dir = BROWSER_PROFILE_DIR
        profile_dir.mkdir(parents=True, exist_ok=True)
        cmd = [
            browser,
            f"--app={url}",
            f"--user-data-dir={profile_dir}",
            "--window-size=1260,800",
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
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Gilbert.KinoKlar.Desktop.2")
        except Exception:
            pass
    USER_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    USER_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    ensure_user_rules_file()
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
        start_ts = time.time()
        while True:
            time.sleep(0.5)
            if SHUTDOWN_REQUESTED:
                time.sleep(0.25)
                server.shutdown()
                return
            if not no_browser and (time.time() - start_ts > 12) and (time.time() - LAST_HEARTBEAT > 25):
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
