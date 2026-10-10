# Quran Verse Videos

Renders vertical videos (1080x1920) of Quran passages: the Arabic text over scenic footage, timed to a recitation of the same passage. A daily workflow posts one video to Instagram, Facebook, and YouTube. A second mode renders one-off themed reels that add a verbatim English translation.

The text appears about five words at a time, in step with the recitation. Word timing is measured from the audio with Whisper (`faster-whisper`), and each group of words is placed inside the ayah being recited, using the length of that ayah's audio, so a word Whisper misses cannot carry the text into the next ayah. If Whisper cannot run, the render stops with an error; it never falls back to guessed timing.

## What a frame looks like

The Arabic sits on a navy panel (82% opaque) framed by a double gold hairline, with a small eight-pointed star above it, in the manner of a mushaf page. The surah name in Arabic and English, and the reference, sit in a footer inside the panel, under a gold rule. Planned reels add a second panel with the translation and its credit line.

| Element | Value |
|---|---|
| Panel | navy `#0A0F1C` at alpha 209, x 54 to 1026 |
| Frame and rules | gold `#D4A843`, 3 px outer line, 1 px inner line, square corners |
| Arabic | Amiri 72 px, ivory `#F5F1E8`, centred, wrapped to 884 px |
| Footer | surah name in Amiri 34 px; English name and reference in Open Sans 26 px; gold diamonds between |
| Safe band | all text sits between y 220 and y 1560, clear of the Reels and Shorts interface |

The frame is the same for the whole video: only the words and the translation page change. Its height comes from the tallest line of the whole video, measured with the font itself, so pause signs and other small high marks stay clear of the star above the text. Contrast of the text over the brightest possible footage (white) is 10.1:1 for the ivory and 5.1:1 for the gold, measured from the panel's alpha and colours.

## Arabic text layout

Arabic is drawn from the source text as it is, with Pillow's Raqm layout engine (HarfBuzz for shaping, FriBiDi for ordering), `direction="rtl"` and `language="ar"`. The text is never reshaped or reordered beforehand: pre-shaped text passed through Raqm is shaped a second time and comes out scrambled.

`generate_videos.py` and the daily workflow check for Raqm, FriBiDi, and HarfBuzz at start and stop with an error if any is missing.

| Platform | Requirement |
|---|---|
| Linux | `libfribidi0` (`sudo apt-get install libfribidi0`); the Pillow wheel carries the rest |
| macOS | `brew install fribidi` |
| Windows | use WSL; native Windows needs a `fribidi.dll` on the DLL search path |

## Project structure

```
quran-content/
├── .github/workflows/
│   ├── ci.yml                     # lint, compile, and test on every push and pull request
│   └── daily_post.yml             # daily generate + post
├── docs/
│   └── automation-setup.md        # step-by-step automation setup
├── fonts/                         # Amiri and Open Sans, each with its OFL license text
├── tests/                         # unit tests; network, Whisper, FFmpeg, and mail are mocked
├── output/                        # generated videos land here (gitignored)
├── verses.json                    # 1,282 passages covering the whole Quran
├── themes.json                    # hand-verified themes for planned reels
├── state.json                     # rotation cursors and post history
├── generate_verses_json.py        # regenerates verses.json
├── generate_videos.py             # fetch, time, and render a video
├── overlay.py                     # frame layout and Arabic text drawing
├── captions.py                    # caption, title, and description templates
├── video_record.py                # the JSON record written beside each video
├── auto_post.py                   # daily posting pipeline
├── plan_reel.py                   # planned reels: choose and measure a passage
├── deliver_reel.py                # email a planned reel for review
├── theme_lib.py                   # theme index loading and search
├── setup_meta.py                  # one-time Meta token setup
├── setup_youtube.py               # one-time YouTube OAuth setup
└── .env.example                   # template for environment variables
```

## What you need

- **Python 3.12**
- **FFmpeg** on your PATH (`ffmpeg` and `ffprobe`)
- **FriBiDi**, as in the table above
- **A Pexels API key**, free at https://www.pexels.com/api/
- The Python packages, pinned exactly:
  ```bash
  pip install -r requirements.txt
  ```
- To run the tests and the linter: `pip install -r requirements-dev.txt`
- Optional: set `WHISPER_MODEL` to change the model size (default `large-v3`; the workflow uses `small`)

`av` is held at 18.1.0 on purpose. `faster-whisper` 1.2.1 fails to open audio with `av` 19, which would stop every render at the timing step.

## How to generate videos

1. Set your Pexels key:
   ```bash
   export PEXELS_API_KEY="your_key_here"
   ```

2. Render the first entry as a test:
   ```bash
   python generate_videos.py --test
   ```

3. Render one entry by its position in `verses.json`:
   ```bash
   python generate_videos.py --verse 5
   ```

4. Render without text overlays (footage and audio only, no Whisper):
   ```bash
   python generate_videos.py --verse 5 --no-subtitles
   ```

5. Render everything in rotation, resuming from `state.json`:
   ```bash
   python generate_videos.py
   ```
   The script advances the counter after each video, so you can stop and restart at any time.

Videos are written to `output/` as `verse_0005_94_5.mp4`: the 4-digit position in `verses.json`, then the surah and first ayah. Beside each video is a `.json` record naming the passage it contains, the reciter actually heard, the translation credit, and the footage credit. Titles, captions, and the posting cursor all come from that record, so a video is always posted under the passage inside it.

Output is encoded as H.264 (4:2:0, 30 fps) with AAC at 128 kbps and the `moov` atom at the front of the file, which is what Instagram Reels asks for.

## About verses.json

The file holds **1,282 entries covering all 6,236 verses** of the Quran:

- **66 famous standalone verses** come first: Ayat al-Kursi, supplications of the prophets, and other well-known verses.
- **1,216 passages** cover the rest, mostly five ayahs long and never more than fifteen. Major surahs have curated breakpoints; surahs of 15 ayahs or fewer are kept whole.

At one video per day, the rotation lasts about 3.5 years. A passage's running time follows its recitation, and a daily video must fit the three-minute length limit for YouTube Shorts. When a recitation plus the 4.5 seconds of lead-in and outro would run past 180 seconds, that day's render stops before any encoding, the pipeline moves on to the next passage that fits, and the rotation cursor moves past the skipped one. Skipped passages are not posted.

Five reciters are spread evenly across the entries:

| Reciter | AlQuran Cloud ID |
|---|---|
| Mishary Rashid al-Afasy | `ar.alafasy` |
| Mahmoud Khaleel al-Husary | `ar.husary` |
| Muhammad Siddiq al-Minshawi | `ar.minshawi` |
| Muhammad Ayyub | `ar.muhammadayyoub` |
| Abdul Rahman As-Sudais | `ar.abdurrahmaansudais` |

If a reciter's audio is unavailable, the render retries with al-Afasy and the caption credits al-Afasy.

Each entry looks like this:

```json
{
  "surah": 94,
  "ayah": 5,
  "ayah_end": 6,
  "name": "With Hardship Comes Ease",
  "reciter": "ar.minshawi",
  "scenery_query": "spring cherry blossom close up"
}
```

| Field | What it does |
|---|---|
| `surah`, `ayah` | Starting verse reference |
| `ayah_end` | Last ayah in the range (equal to `ayah` for a single verse) |
| `name` | Passage label used in the caption and the YouTube title; not drawn in the video |
| `reciter` | Reciter ID from the AlQuran Cloud API |
| `scenery_query` | Pexels search query for the background footage |

## Customizing verses.json

Edit `generate_verses_json.py` and run it:

```bash
python generate_verses_json.py
```

Inside the script you can:
- Add or remove reciters in `RECITERS`
- Change scenery queries in `SCENERY_QUERIES`
- Add curated breakpoints for a surah in `CURATED_PASSAGES`
- Add famous standalone verses in `FAMOUS_VERSES`
- Change the auto-chunk size (default 5 verses)

The shuffle is seeded, so a rerun with no edits reproduces the same file. Changing the entries reorders the rotation, which moves the positions saved in `state.json`; check the cursors after a regeneration.

For scenery queries, stick to nature terms and add "aerial", "drone", "timelapse", or "close up" to make footage with people less likely. Pexels footage is not reviewed before it is posted.

## Where the data comes from

- Verse text and surah names: [Quran.com API v4](https://api.quran.com/api/v4) from Quran Foundation, the `text_uthmani` field with full tashkeel
- Recitation audio: [AlQuran Cloud API](https://alquran.cloud/api), one MP3 per ayah, joined for multi-ayah passages
- Translation (planned reels): Saheeh International (resource 20) from the Quran.com API, with the inline footnote markers removed, credited on screen and in captions with the name the API reports. Open Sans has no glyph for the ayn sign or the salla Allahu alayhi wa sallam ligature that about 100 ayahs of this text use, so a planned reel refuses a translation containing them instead of drawing blanks; none of the 33 listed passages does
- Word timing: [faster-whisper](https://github.com/SYSTRAN/faster-whisper), measured from the audio file itself
- Background footage: [Pexels Videos API](https://www.pexels.com/api/); the footage id, page, and photographer are kept in each video's record

No Quranic text is stored in this code. Text, translation, and audio are fetched from the sources above at run time, and the Arabic is drawn exactly as returned, apart from trimming outer whitespace. This source does not prepend the basmala to any ayah, which matches the per-ayah recitation.

Quran Foundation's developer terms treat use of its content in a social-media video as end-user use when Quran Foundation is credited in the video, caption, or description. Every caption and YouTube description therefore ends its credit block with "Quran data provided by Quran Foundation." It also names the reciter, the translation when one is shown, and the Pexels photographer with a link to the footage.

## Tests and CI

```bash
pip install -r requirements-dev.txt
ruff check .
python -m unittest discover -s tests -t .
```

The tests cover frame layout and the safe band, text wrapping and pause marks, the text and translation fetch, the Shorts length limit, the video record, captions, posting identity, read-only dry runs, and the mail settings. Every network, Whisper, FFmpeg, and SMTP boundary is mocked, so the suite uploads and sends nothing.

`.github/workflows/ci.yml` runs the linter, a compile check, and the tests on every push to `master` and on pull requests.

## Automated daily posting

The `Daily Quran Post` workflow renders one video per day and posts it to:

- **Instagram**, as a Reel through the Meta Graph API
- **Facebook**, as a native video on your Page
- **YouTube**, as a Short through the YouTube Data API v3

See [docs/automation-setup.md](docs/automation-setup.md) for the full setup.

### Quick start

1. Meta credentials:
   ```bash
   # Fill in META_SHORT_TOKEN, META_APP_ID, META_APP_SECRET in .env
   python3 setup_meta.py
   ```

2. YouTube credentials:
   ```bash
   # Fill in YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET in .env
   python3 setup_youtube.py
   ```

3. Add the tokens as GitHub repository secrets (Settings > Secrets and variables > Actions):
   - `PEXELS_API_KEY`, `META_ACCESS_TOKEN`, `IG_USER_ID`, `FB_PAGE_ID`
   - `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN`

4. The workflow runs daily at 14:00 UTC (8 AM in Calgary during daylight time). To run it by hand: Actions > Daily Quran Post > Run workflow.

5. Try it locally:
   ```bash
   python3 auto_post.py --dry-run          # read-only: shows what would be rendered and posted
   python3 auto_post.py --generate-only    # render one video, post nothing
   python3 auto_post.py --post-only        # post the latest rendered video
   python3 auto_post.py --post-all         # post every unposted video in output/
   python3 auto_post.py --platform meta    # Meta only
   python3 auto_post.py --platform youtube # YouTube only
   ```
   `--dry-run` renders nothing, calls no platform API, and writes neither `state.json` nor a log file.

The workflow takes one run at a time (a concurrency group), pushes its `state.json` update with a rebase first, and uses actions pinned to commit SHAs. A failed platform does not block the state update, so a post that went out is never repeated.

**YouTube note:** videos from an API project created after 28 July 2020 that has not passed Google's audit upload as private. Request the audit with the [YouTube API Services Audit and Quota Extension Form](https://support.google.com/youtube/contact/yt_api_form). While the OAuth consent screen is in Testing status, refresh tokens last seven days, so publish the consent screen to production for a token that keeps working.

`state.json` holds two cursors: `next_index` (which entry to render next) and `next_post_index` (which entry to post next). This lets you render in a batch with `generate_videos.py` and drip-post with `--post-all`.

## Planned reels

Beside the daily rotation there is a mode for a one-off themed reel. You name a theme or a current moment, pick a verified passage, and render a short video with the Arabic and a verbatim English translation. The file is emailed to you for review first, and posting is a separate, explicit step. This mode never reads or advances the `state.json` cursors.

Themes and their passages live in `themes.json`, a hand-maintained index. A passage renders only when its `verified` flag is true, which you set yourself after confirming the range reads as a complete thought on its own. Until then the planner lists it as `UNVERIFIED` and the renderer refuses it. Matching is plain keyword search; the choice of passage is yours.

Every planned reel finishes under 60 seconds. The planner measures the real recitation length for the chosen reciter before you commit, so a passage that would run long shows as `OVER BUDGET` and cannot be picked. The translation appears in a panel under the Arabic that switches as each ayah is recited, with the translation's credit beneath it.

1. Plan. Match a theme or a topic and see the measured duration of each candidate:
   ```bash
   python3 plan_reel.py --topic "flood relief" --reciter ar.minshawi
   python3 plan_reel.py --theme hardship-and-relief --pick 1
   ```
   `--pick N` writes `output/reels/<slug>/reel_plan.json`. Translation is on by default; pass `--no-translation` to omit it. If you pass `--scenery`, keep it to nature terms so the footage stays free of people and text.

2. Render the plan into its own directory:
   ```bash
   python3 generate_videos.py --plan output/reels/<slug>/reel_plan.json
   ```
   This writes the mp4, its record, and the caption files beside it. It checks the duration budget again before encoding and never touches `state.json`.

3. Email the reel and caption to yourself for review:
   ```bash
   python3 deliver_reel.py output/reels/<slug>
   ```
   Set `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, and `DELIVER_TO` in the environment. Port 465 uses implicit TLS and any other port is upgraded with STARTTLS; the server certificate is always verified. A file at or over 22 MB arrives as the caption plus a local path.

4. Post one file when you are ready, with a dry run first:
   ```bash
   python3 auto_post.py --video output/reels/<slug>/<file>.mp4 --dry-run
   python3 auto_post.py --video output/reels/<slug>/<file>.mp4
   ```
   Direct posting records nothing in `state.json`. The caption, title, and description come from the files beside the video.

## Manual posting

You can also upload the videos yourself:

- **Instagram and Facebook**: Meta Business Suite (business.facebook.com) can schedule Reels ahead of time
- **TikTok**: TikTok Studio (tiktok.com/tiktokstudio)
- **YouTube Shorts**: YouTube Studio

## License

MIT for the code. The fonts in `fonts/` are under the SIL Open Font License 1.1; each license text sits beside its font.
