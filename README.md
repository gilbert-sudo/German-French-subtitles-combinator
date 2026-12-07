# SubGloss — German → French Zero-Pause Dual Subtitles

A lightweight, zero-dependency Windows desktop app for learning German by watching movies and TV shows in **VLC** without pausing.

Instead of flooding the screen with two full subtitle blocks, **SubGloss** keeps the German line intact, highlights only the **1–3 hard words or idioms** in **Yellow / Cyan / Mint**, and displays their ultra-short French meanings directly underneath in the **exact same color**.

```text
Diese [Wunde] sieht nicht [tödlich] aus.
       blessure  ·  mortelle

- [Leg] die [Waffe] [weg]!
  pose  ·  arme
```

- **Zero-pause reading:** Easy A1/A2 lines stay clean white with no French text so your eyes can rest.
- **Split separable verbs stay linked:** Both parts of verbs like `Leg … weg` or `Hören … auf` share the same highlight color.
- **3 subtitle modes included:**
  - **Fast Gloss (AI):** Color-paired hard-word glosses using the free Google AI Studio Gemini Flash tier.
  - **Full Stacked (Instant, No AI):** Complete German (white) + French (warm yellow) stacked cleanly at the bottom.
  - **Top / Bottom Split (Instant, No AI):** German at the bottom, French at the top.
- **Zero installs:** Uses only Python's standard library and launches in a native Edge/Chrome `--app` desktop window with live VLC preview.

---

## Quick Start (Windows)

### Requirements
- **Python 3.10+** (no `pip install` required)
- **Microsoft Edge** or **Google Chrome** (for the standalone desktop window)
- A free **Google AI Studio API key** from [aistudio.google.com/apikey](https://aistudio.google.com/apikey) *(only needed for Fast Gloss mode; no credit card required on the free tier)*

### Run the Desktop App
1. Clone or download this repository.
2. Double-click **`Launch SubGloss.vbs`** (no terminal window).
3. Click **Set Gemini API Key** (top right) → paste your free key → click **Test & Save Key**.  
   The app automatically discovers the best available free Gemini Flash model and saves your key locally in `SubGloss/config.json` (gitignored).
4. Drag & drop your German `.srt` (and optional French `.srt`) into the app—or drop them in `Sources/` and click the episode pill.
5. Click **Generate Fast-Gloss Subtitles** → click **Show in Folder** and drag the resulting `.ass` file from `Output/` onto VLC.

---

## Alternative: Manual `gemini.google.com` Workflow (No API Key)

If you prefer using a Gemini Gem on `gemini.google.com` directly:
1. Create a Gem on `gemini.google.com` using the prompt in [`DUAL_SUBTITLE_RULES.md`](DUAL_SUBTITLE_RULES.md).
2. Put your German + French `.srt` files in `Sources/` and double-click **`1_prepare.bat`** to generate compact chunk files in `Work/`.
3. Upload each `Work/part_X.txt` to your Gem and paste the reply into `Work/reply_X.txt`.
4. Double-click **`2_build.bat`** to build the final `.ass` in `Output/`.

---

## Project Structure

```text
├── Launch SubGloss.vbs      # Silent Windows desktop launcher
├── SubGloss/
│   ├── app.py               # Local Python backend, SRT parser, Gemini API client & ASS builder
│   └── ui.html              # Cinema-dark desktop UI with live 16:9 VLC preview
├── DUAL_SUBTITLE_RULES.md   # Standalone prompt for gemini.google.com Gems
├── make_subs.py             # CLI helper for the manual Gem workflow
├── 1_prepare.bat            # Prepare chunks from Sources/
├── 2_build.bat              # Build .ass from Work/reply_*.txt
├── Sources/                 # Drop input German & French .srt files here (gitignored)
└── Output/                  # Generated VLC .ass subtitles appear here (gitignored)
```
