# Quran Verse Videos

Renders vertical videos (1080x1920) of Quran passages: the Arabic text over scenic footage, timed to a recitation of the same passage. It can also post one a day to Instagram, Facebook, and YouTube from GitHub Actions. I keep that switched off. Of the first 23, which went up on YouTube on March 9, 2026, 20 are still there.

<p>
<img src="docs/94-5.jpg" width="270" alt="A frame with ayah 94:5 in Arabic on a navy panel with a gold border, over hills at dawn">
<img src="docs/94-6.jpg" width="270" alt="A later frame of the same video, with ayah 94:6 on the panel">
</p>

These are two frames from the video of 94:5-6. The text, the recitation and the timing come from a real render. The hills are a drawing that stands in for the footage, which normally comes from Pexels.

The words come up about five at a time, in step with the reciter, and the words on the screen always belong to one ayah. The timing is measured from the audio with Whisper (`faster-whisper`). Every ayah is a recording of its own, so the words Whisper hears are placed inside the length of the ayah they were heard in, and a word it misses can't push the text into the next one. If Whisper can't run, the render stops with an error.

## Make a video

You need Python 3.12, FFmpeg (`ffmpeg` and `ffprobe`) on your PATH, and a free [Pexels API key](https://www.pexels.com/api/) for the footage. Drawing Arabic also takes FriBiDi. On Linux that's `sudo apt-get install libfribidi0`, on macOS it's `brew install fribidi`, and on Windows the simplest way is WSL.

```bash
git clone https://github.com/Abdalla-Eldoumani/quran-content.git
cd quran-content
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export PEXELS_API_KEY="your_key_here"
python3 generate_videos.py --verse 63
```

That writes `output/verse_0063_94_5.mp4`, the video in the pictures with real footage behind it. 63 is the passage's place in `verses.json`. The first run downloads the Whisper model, which is `large-v3` unless you set `WHISPER_MODEL` to a smaller one like `small`.

With no options, `python3 generate_videos.py` works through the whole list from where `state.json` left off, and you can stop it and start it again. `--no-subtitles` leaves the text out and doesn't need Whisper.

Beside each video there's a small `.json` file that says which passage is in it, who is reciting and whose footage it is. Titles and captions are made from that file, so a video always goes out under the passage it holds.

## The passages

`verses.json` has 1,282 passages and covers all 6,236 ayahs. The first 66 are well known on their own, like Ayat al-Kursi and the supplications of the prophets. The other 1,216 go through the whole Quran, mostly five ayahs at a time and never more than fifteen.

```json
{
  "surah": 94,
  "ayah": 5,
  "ayah_end": 6,
  "name": "With Hardship Comes Ease",
  "reciter": "ar.abdurrahmaansudais",
  "scenery_query": "cliff edge ocean aerial"
}
```

The name goes in the title and the caption and isn't drawn in the video. The scenery query is what Pexels is searched for. Mishary Rashid al-Afasy, Mahmoud Khaleel al-Husary, Muhammad Siddiq al-Minshawi, Muhammad Ayyub and Abdul Rahman As-Sudais each recite about a fifth of the list. When a recording can't be fetched the video uses al-Afasy, and the caption credits him.

`generate_verses_json.py` writes the file, so that's where to change the passages, the reciters or the queries. Its shuffle is seeded, and a run with no edits gives the same file. An edit moves the positions, so check the two cursors in `state.json` after one.

## How the text is drawn

Pillow draws the Arabic from the source text as it is, through its Raqm layout engine, with HarfBuzz for shaping and FriBiDi for direction. The text is never reshaped beforehand, because shaped text that goes through Raqm is shaped a second time and comes out scrambled. The program checks for all three when it starts and stops if one is missing.

The panel keeps its size for the whole video. Its height comes from the tallest line, measured with the font itself, so pause signs and other small high marks stay clear of the star above them. All the text sits between y 220 and y 1560, where the buttons of Reels and Shorts don't cover it.

## Posting

`.github/workflows/daily_post.yml` renders the next passage and posts it to Instagram as a Reel, to a Facebook Page as a video, and to YouTube as a Short. It has no schedule, so it runs only when someone starts it from the Actions tab. [docs/automation-setup.md](docs/automation-setup.md) covers the accounts and keys it needs, the lines that make it run every day, and posting from your own machine.

A Short can't be longer than three minutes. When a recitation would run past that, the workflow skips the passage and takes the next one that fits. The search words for the footage are all from nature, which makes people in it less likely, but nobody looks at a video before the workflow posts it.

## Planned reels

There's a second mode for one reel on a theme, with an English translation under the Arabic. It can't make one yet. It only takes passages marked as verified in `themes.json`, and none of the 33 there is. [docs/planned-reels.md](docs/planned-reels.md) explains how to verify a passage, plan the reel, and have it emailed to you before it's posted.

## Where everything comes from

- The text and the surah names come from the [Quran.com API](https://api.quran.com/api/v4) of Quran Foundation, field `text_uthmani`, with full tashkeel.
- The recitations come from the [AlQuran Cloud API](https://alquran.cloud/api), one MP3 per ayah, joined for a longer passage.
- The translation on planned reels is Saheeh International (resource 20) from the Quran.com API, with the footnote markers removed.
- The footage comes from the [Pexels Videos API](https://www.pexels.com/api/).

There is no Quranic text in this code. It's fetched when a video is made and drawn exactly as it came, apart from spaces at the ends.

Quran Foundation's developer terms treat use of its content in a social-media video as end-user use when Quran Foundation is credited in the video, caption, or description. Every caption and YouTube description ends with "Quran data provided by Quran Foundation." They also name the reciter, the translation when there is one, and the Pexels photographer with a link to the footage.

## Tests

```bash
pip install -r requirements-dev.txt
ruff check .
python3 -m unittest discover -s tests -t .
```

The tests use placeholder words where a passage would be. Every network, Whisper, FFmpeg and mail call in them is faked, so they send nothing. CI runs the same commands on every push to `master` and on pull requests.

## Files

```
generate_videos.py          # fetch, time, and render a video
overlay.py                  # frame layout and Arabic text drawing
auto_post.py                # post a video and keep state.json
captions.py                 # caption, title, and description templates
video_record.py             # the JSON record written beside each video
plan_reel.py                # planned reels: choose and measure a passage
deliver_reel.py             # email a planned reel for review
theme_lib.py                # load and search themes.json
generate_verses_json.py     # writes verses.json
verses.json                 # the 1,282 passages
themes.json                 # themes and candidate passages for planned reels, none verified yet
state.json                  # rotation cursors and post history
setup_meta.py               # one-time Meta token setup
setup_youtube.py            # one-time YouTube sign-in
```

## Licence

The code is under the [MIT](LICENSE) licence. The fonts in `fonts/`, Amiri and Open Sans, are under the SIL Open Font License 1.1, and each has its licence text beside it.
