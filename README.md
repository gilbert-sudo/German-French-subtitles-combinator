<p align="center">
  <img src="KinoKlar/assets/kinoklar_logo.png" width="116" alt="KinoKlar Logo" />
</p>

<h1 align="center">KinoKlar</h1>

<p align="center">
  <strong>Zero-pause German → French dual subtitles for VLC</strong><br />
  <em>Crafted by <strong>Gilbert</strong> (<a href="https://github.com/gilbert-sudo">@gilbert-sudo</a>)</em>
</p>

---

**KinoKlar** (*« cinéma clair »*) is a lightweight, zero-dependency Windows desktop application for learning German while watching movies and TV shows in **VLC**—without ever having to pause.

Instead of flooding the screen with two full subtitle blocks, **KinoKlar** keeps the German sentence intact, highlights only the **1–3 hard words or idioms** in **Yellow / Cyan / Mint**, and displays their ultra-short French meanings directly underneath in the **exact same color**.

```text
Diese [Wunde] sieht nicht [tödlich] aus.
       blessure  ·  mortelle

- [Leg] die [Waffe] [weg]!
  pose  ·  arme
```

### Key Features
- **Zero-pause reading:** Easy A1/A2 lines stay clean white with no French text so your eyes can rest.
- **Color-paired split verbs:** Separated German verbs like `Leg … weg` or `Hören … auf` share the exact same highlight color.
- **3 subtitle modes included:**
  - **Fast Gloss (AI):** Color-paired hard-word glosses using the free Google AI Studio Gemini Flash tier.
  - **Full Stacked (Instant, No AI):** Complete German (white) + French (warm yellow) stacked cleanly at the bottom.
  - **Top / Bottom Split (Instant, No AI):** German at the bottom, French at the top.
- **Zero installs:** Built with Python's standard library only—opens in its own native desktop window with a custom taskbar icon and live 16:9 VLC preview.

---

## Quick Start (Windows)

### Requirements
- **Python 3.10+** (no `pip install` needed)
- **Microsoft Edge** or **Google Chrome** (for the standalone desktop app window)
- A free **Google AI Studio API key** from [aistudio.google.com/apikey](https://aistudio.google.com/apikey) *(only needed for Fast Gloss mode; no credit card required on the free tier)*

### Launch KinoKlar
1. Clone or download this repository.
2. Double-click **`Launch KinoKlar.vbs`** (opens silently with no terminal window).
3. Click **Set Gemini API Key** (top right) → paste your free key → click **Test & Save Key**.  
   KinoKlar automatically detects the best available free Gemini Flash model and saves your key locally in `KinoKlar/config.json` (gitignored).
4. Drag & drop your German `.srt` (and optional French `.srt`) onto the app—or place them in `Sources/` and click the episode pill.
5. Click **Generate Fast-Gloss Subtitles** → click **Show in Folder** and drag the generated `.ass` file from `Output/` straight onto VLC.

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
├── Launch KinoKlar.vbs      # Silent Windows desktop launcher
├── KinoKlar/
│   ├── app.py               # Local Python backend, SRT parser, Gemini API client, Win32 taskbar icon & ASS builder
│   ├── ui.html              # Cinema-dark desktop UI with live 16:9 VLC preview
│   └── assets/
│       ├── kinoklar.ico     # Multi-resolution Windows app & taskbar icon (16–256px)
│       ├── kinoklar_256.png # App header & favicon PNG
│       └── kinoklar_logo.png# High-resolution 512px transparent logo
├── DUAL_SUBTITLE_RULES.md   # Standalone prompt for gemini.google.com Gems
├── make_subs.py             # CLI helper for the manual Gem workflow
├── 1_prepare.bat            # Prepare chunks from Sources/
├── 2_build.bat              # Build .ass from Work/reply_*.txt
├── Sources/                 # Drop input German & French .srt files here (gitignored)
└── Output/                  # Generated VLC .ass subtitles appear here (gitignored)
```

---

<p align="center">
  Created &amp; signed by <strong>Gilbert</strong> · <a href="https://github.com/gilbert-sudo">github.com/gilbert-sudo</a>
</p>
