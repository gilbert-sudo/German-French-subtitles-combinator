import html
import json
import math
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SOURCES_DIR = ROOT / "Sources"
OUTPUT_DIR = ROOT / "Output"
WORK_DIR = ROOT / "Work"

MAX_CUES_PER_PART = 350

# ASS BGR hex colors (high contrast on black outline)
SLOT_COLORS = [
    "&H78E6FF&",  # Slot 0: Warm Yellow (#FFE678)
    "&HFFE87C&",  # Slot 1: Soft Cyan   (#7CE8FF)
    "&HB0F59B&",  # Slot 2: Soft Mint   (#9BF5B0)
]
WHITE = "&HFFFFFF&"
SEP_COLOR = "&HB8B8B8&"

DE_MARKERS = {"ich", "nicht", "und", "die", "der", "das", "sie", "wir", "ist", "ein", "eine", "auf", "mit", "zu"}
FR_MARKERS = {"je", "pas", "les", "des", "une", "est", "que", "qui", "vous", "nous", "dans", "pour", "avec", "sur"}


def read_text_smart(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def clean_srt_line(line: str) -> str:
    # Remove basic SRT HTML/ASS inline tags, unescape entities, and normalize spaces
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


def parse_srt(path: Path):
    text = read_text_smart(path).lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    raw_lines = text.split("\n")
    ts_re = re.compile(r"^\s*(\d{1,2}:\d{2}:\d{2}[,.]\d{1,3})\s*-->\s*(\d{1,2}:\d{2}:\d{2}[,.]\d{1,3})")
    ts_positions = []
    for idx, line in enumerate(raw_lines):
        m = ts_re.match(line)
        if m:
            ts_positions.append((idx, normalize_srt_ts(m.group(1)), normalize_srt_ts(m.group(2))))

    cues = []
    seq = 1
    for i, (ts_idx, start_s, end_s) in enumerate(ts_positions):
        next_ts_idx = ts_positions[i + 1][0] if i + 1 < len(ts_positions) else len(raw_lines)
        body_end = next_ts_idx
        if i + 1 < len(ts_positions):
            while body_end > ts_idx + 1 and not raw_lines[body_end - 1].strip():
                body_end -= 1
            if body_end > ts_idx + 1 and re.match(r"^\d+$", raw_lines[body_end - 1].strip()):
                body_end -= 1
        body = [clean_srt_line(l) for l in raw_lines[ts_idx + 1 : body_end]]
        body = [l for l in body if l]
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


def detect_lang(path: Path) -> str:
    name = path.stem.lower()
    if re.search(r"(?:^|[._\-\s\[(])(de|deu|ger|german|deutsch)(?:$|[._\-\s\])])", name):
        return "de"
    if re.search(r"(?:^|[._\-\s\[(])(fr|fra|fre|french|français|francais)(?:$|[._\-\s\])])", name):
        return "fr"
    # Fallback: count common words in first 60 cues
    sample = " ".join(" ".join(c["lines"]) for c in parse_srt(path)[:60]).lower()
    words = re.findall(r"[a-zäöüßéèêàç]+", sample)
    de_score = sum(1 for w in words if w in DE_MARKERS) + sum(1 for ch in sample if ch in "äöüß") * 2
    fr_score = sum(1 for w in words if w in FR_MARKERS) + sum(1 for ch in sample if ch in "éèêàç") * 2
    return "de" if de_score >= fr_score else "fr"


def base_episode_stem(path: Path) -> str:
    stem = path.stem
    stem = re.sub(r"[._\-\s]?(de|deu|ger|german|deutsch|fr|fra|fre|french)$", "", stem, flags=re.IGNORECASE)
    return stem.strip("._- ") or path.stem


def find_source_pair():
    SOURCES_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    srts = sorted(SOURCES_DIR.glob("*.srt"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not srts:
        print(f"No .srt files found in: {SOURCES_DIR}")
        print("Drop your German (and optional French) .srt files into Sources and run again.")
        sys.exit(1)

    de_files = []
    fr_files = []
    for p in srts:
        lang = detect_lang(p)
        if lang == "de":
            de_files.append(p)
        else:
            fr_files.append(p)

    if not de_files:
        print("Could not find a German .srt file in Sources.")
        sys.exit(1)

    # Prefer the newest German file that doesn't already have an output .ass
    chosen_de = None
    for p in de_files:
        out_path = OUTPUT_DIR / f"{base_episode_stem(p)}-de-fr-gloss.ass"
        if not out_path.exists():
            chosen_de = p
            break
    if chosen_de is None:
        chosen_de = de_files[0]

    de_base = base_episode_stem(chosen_de).lower()
    ep_match = re.search(r"s\d{1,2}e\d{1,2}", de_base, flags=re.IGNORECASE)
    ep_tag = ep_match.group(0).lower() if ep_match else None

    chosen_fr = None
    for p in fr_files:
        fr_base = base_episode_stem(p).lower()
        if fr_base == de_base:
            chosen_fr = p
            break
        if ep_tag and ep_tag in p.stem.lower():
            chosen_fr = p
            break
    if chosen_fr is None and len(de_files) == 1 and len(fr_files) == 1:
        chosen_fr = fr_files[0]

    return chosen_de, chosen_fr


def align_french_reference(de_cues, fr_cues):
    if not fr_cues:
        return ["" for _ in de_cues]
    # Fast path: exact 1-to-1 alignment across the entire episode
    if len(de_cues) == len(fr_cues) and all(
        abs(a["start_ms"] - b["start_ms"]) <= 200 for a, b in zip(de_cues, fr_cues)
    ):
        return [" / ".join(c["lines"]) for c in fr_cues]

    # General path: match by maximum timestamp overlap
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
            if ov > 0 or (abs(fr_cues[k]["start_ms"] - ds) <= 350):
                matched.append(" / ".join(fr_cues[k]["lines"]))
            k += 1
        refs.append(" | ".join(matched[:2]))
    return refs


def cmd_prep():
    de_path, fr_path = find_source_pair()
    de_cues = parse_srt(de_path)
    fr_cues = parse_srt(fr_path) if fr_path else []
    fr_refs = align_french_reference(de_cues, fr_cues)
    ep_stem = base_episode_stem(de_path)

    WORK_DIR.mkdir(parents=True, exist_ok=True)
    for old in WORK_DIR.glob("part_*.txt"):
        old.unlink()
    for old in WORK_DIR.glob("reply*.txt"):
        old.unlink()

    n_parts = max(1, math.ceil(len(de_cues) / MAX_CUES_PER_PART))
    part_size = math.ceil(len(de_cues) / n_parts)

    part_files = []
    for p_idx in range(n_parts):
        chunk_de = de_cues[p_idx * part_size : (p_idx + 1) * part_size]
        chunk_fr = fr_refs[p_idx * part_size : (p_idx + 1) * part_size]
        lines = []
        for c, fref in zip(chunk_de, chunk_fr):
            de_txt = " / ".join(c["lines"])
            if fref:
                lines.append(f"{c['id']} | {de_txt} || {fref}")
            else:
                lines.append(f"{c['id']} | {de_txt}")
        p_file = WORK_DIR / f"part_{p_idx + 1}.txt"
        p_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        r_file = WORK_DIR / f"reply_{p_idx + 1}.txt"
        r_file.write_text("", encoding="utf-8")
        part_files.append((p_file, r_file, chunk_de[0]["id"], chunk_de[-1]["id"]))

    job = {
        "episode_stem": ep_stem,
        "de_file": de_path.name,
        "fr_file": fr_path.name if fr_path else None,
        "cues": de_cues,
    }
    (WORK_DIR / "job.json").write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")

    print("=" * 60)
    print(f"Prepared episode : {ep_stem}")
    print(f"German source    : {de_path.name} ({len(de_cues)} cues)")
    print(f"French reference : {fr_path.name if fr_path else 'None (German-only mode)'}")
    print(f"Output folder    : {WORK_DIR}")
    print("-" * 60)
    print("Next steps on gemini.google.com (using your Gem):")
    for idx, (pf, rf, first_id, last_id) in enumerate(part_files, 1):
        print(f"  {idx}. Upload Work\\{pf.name} (cues {first_id}-{last_id})")
        print(f"     -> Paste Gemini's reply into Work\\{rf.name} and save.")
    print("-" * 60)
    print("Then double-click 2_build.bat to generate the .ass file in Output\\")
    print("=" * 60)


def parse_replies():
    reply_files = sorted(WORK_DIR.glob("reply*.txt"))
    if not reply_files:
        print(f"No reply*.txt files found in {WORK_DIR}. Run 1_prepare.bat first.")
        sys.exit(1)

    gloss_map = {}
    parsed_lines = 0
    for rf in reply_files:
        text = read_text_smart(rf)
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
                parsed_lines += 1
    return gloss_map, parsed_lines


def find_span_interval(joined: str, span: str, used: list):
    span = span.strip()
    if not span:
        return None
    parts = re.split(r"\s+", span)
    core = r"\s+".join(re.escape(p) for p in parts)
    prefix = r"(?<!\w)" if re.match(r"^\w", span) else ""
    suffix = r"(?!\w)" if re.search(r"\w$", span) else ""

    # 1. Exact whole-word/phrase match
    # 2. Case-insensitive whole-word/phrase match
    # 3. Inflected German word fallback (e.g. Wachteljäger -> Wachteljägers) if single word len >= 4
    patterns = [
        (re.compile(prefix + core + suffix), 0),
        (re.compile(prefix + core + suffix, re.IGNORECASE), 1),
    ]
    if len(parts) == 1 and len(span) >= 4 and re.match(r"^\w+$", span):
        patterns.append((re.compile(r"(?<!\w)" + re.escape(span) + r"\w*(?!\w)", re.IGNORECASE), 2))

    for pat, _ in patterns:
        for m in pat.finditer(joined):
            s, e = m.start(), m.end()
            if not any(used[s:e]):
                return (s, e)
    return None


def highlight_german(de_lines, glosses):
    joined = "\n".join(de_lines)
    if not glosses:
        return r"\N".join(de_lines), [], 0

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
        return r"\N".join(de_lines), [], skipped

    # Reorder glosses strictly left-to-right by earliest span position
    earliest = {}
    for s, e, g_idx in intervals:
        if g_idx not in earliest or s < earliest[g_idx]:
            earliest[g_idx] = s
    order = sorted(range(len(kept_glosses)), key=lambda i: earliest[i])
    remap = {old_i: new_i for new_i, old_i in enumerate(order)}
    ordered_glosses = [kept_glosses[i] for i in order]
    intervals = sorted(((s, e, remap[g_idx]) for s, e, g_idx in intervals), key=lambda x: x[0])

    out = []
    pos = 0
    for s, e, slot in intervals:
        if s > pos:
            out.append(joined[pos:s].replace("\n", r"\N"))
        color = SLOT_COLORS[slot]
        seg = joined[s:e]
        if "\n" in seg:
            seg_lines = seg.split("\n")
            out.append(r"\N".join(f"{{\\c{color}}}{part}{{\\c{WHITE}}}" for part in seg_lines))
        else:
            out.append(f"{{\\c{color}}}{seg}{{\\c{WHITE}}}")
        pos = e
    if pos < len(joined):
        out.append(joined[pos:].replace("\n", r"\N"))

    return "".join(out), ordered_glosses, skipped


def cmd_build():
    job_path = WORK_DIR / "job.json"
    if not job_path.exists():
        print("No prepared job found. Run 1_prepare.bat first.")
        sys.exit(1)

    job = json.loads(job_path.read_text(encoding="utf-8"))
    ep_stem = job["episode_stem"]
    cues = job["cues"]
    gloss_map, parsed_lines = parse_replies()

    if parsed_lines == 0:
        print(f"No glosses found in Work\\reply*.txt! Paste Gemini's reply into Work\\reply_1.txt (etc.) and save first.")
        sys.exit(1)

    header = f"""[Script Info]
Title: {ep_stem} - German with Fast French Word Glosses
ScriptType: v4.00+
WrapStyle: 0
ScaledBorderAndShadow: yes
PlayResX: 1920
PlayResY: 1080
YCbCr Matrix: None

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: German,Arial,48,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,2.8,1.2,2,80,80,42,1
Style: Gloss,Arial,38,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,2.4,1.0,2,80,80,42,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"""

    lines = [header]
    counts = {0: 0, 1: 0, 2: 0, 3: 0}
    total_skipped = 0

    for c in cues:
        cid = c["id"]
        raw_glosses = gloss_map.get(cid, [])
        hl_de, ordered, skipped = highlight_german(c["lines"], raw_glosses)
        total_skipped += skipped
        counts[len(ordered)] = counts.get(len(ordered), 0) + 1

        start_a = srt_ts_to_ass(c["start"])
        end_a = srt_ts_to_ass(c["end"])

        if ordered:
            gloss_parts = []
            for slot, g in enumerate(ordered):
                fr_txt = g["fr"].replace("{", "｛").replace("}", "｝")
                gloss_parts.append(f"{{\\c{SLOT_COLORS[slot]}}}{fr_txt}")
            sep = f"{{\\c{SEP_COLOR}}}  ·  "
            text = f"{hl_de}\\N{{\\rGloss}}{sep.join(gloss_parts)}"
        else:
            text = hl_de

        lines.append(f"Dialogue: 0,{start_a},{end_a},German,,0,0,0,,{text}")

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    out_path = OUTPUT_DIR / f"{ep_stem}-de-fr-gloss.ass"
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8-sig", newline="\r\n")

    print("=" * 60)
    print(f"SUCCESS! Saved: {out_path}")
    print(f"Total cues : {len(cues)}  (gloss lines read from replies: {parsed_lines})")
    print(f"Breakdown  : 0={counts[0]}  |  1={counts[1]}  |  2={counts[2]}  |  3={counts[3]}")
    if total_skipped:
        print(f"Note       : skipped {total_skipped} minor unmatched span(s) cleanly.")
    print("=" * 60)


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ("prep", "build"):
        print("Usage:")
        print("  python make_subs.py prep    -> Read Sources\\*.srt and create Work\\part_*.txt")
        print("  python make_subs.py build   -> Read Work\\reply_*.txt and create Output\\*-de-fr-gloss.ass")
        sys.exit(1)
    if sys.argv[1] == "prep":
        cmd_prep()
    else:
        cmd_build()


if __name__ == "__main__":
    main()
