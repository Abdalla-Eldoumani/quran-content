# Quran Verse Videos

Renders vertical videos (1080x1920) of Quran passages. The ayah stands on footage of the land in the letters of the Madinah mushaf, and each word lights up as it's recited. It can also post one a day to Instagram, Facebook, and YouTube from GitHub Actions. I keep that switched off. Of the first 23, which went up on YouTube on March 9, 2026, 20 are still there, in the look it had back then.

<p>
<img src="docs/94-5.jpg" width="270" alt="Ayah 94:5 in large white Arabic letters over a dark canyon at sunrise. The first two words are bright and the rest are waiting in grey">
<img src="docs/94-6.jpg" width="270" alt="A later frame of the same video, with every word of ayah 94:6 bright and more of the canyon in the sun">
</p>

These are two frames from [the video of 94:5-6](docs/94-5-6.mp4?raw=true), which is 9 seconds long. The canyon stands in for the footage that normally comes from Pexels. It's a winter sunrise over the Grand Canyon, [filmed by the National Park Service](https://www.nps.gov/grca/learn/photosmultimedia/b-roll_hd02.htm) and in the public domain.

The words on the screen always belong to one ayah, and a page turns where the mushaf has a pause sign. For four of the five reciters the words follow the times that Quran.com publishes for the same recording. It has none for Muhammad Ayyub, so Whisper (`faster-whisper`) listens to him. An ayah that neither of them can time is shown whole instead of word by word.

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

That writes `output/verse_0063_94_5.mp4`, the video in the pictures with real footage behind it. 63 is the passage's place in `verses.json`. The first passage that needs Whisper downloads its model, which is `large-v3` unless you set `WHISPER_MODEL` to a smaller one like `small`.

With no options, `python3 generate_videos.py` works through the whole list from where `state.json` left off, and you can stop it and start it again. `--no-subtitles` leaves the text out.

Beside each video there's a small `.json` file that says which passage is in it, who is reciting, what each ayah was timed with and whose footage it is. Titles and captions are made from that file, so a video always goes out under the passage it holds.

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

## How it looks

The font is the Hafs font of the King Fahd Complex, which prints the Madinah mushaf, and the text is the field that Quran.com keeps for that font. In 6,203 of the 6,236 ayahs it's the same, character for character, as the text in the document that comes with the font. The other 33 only have an extra stretch mark in one word. Nothing in the text is changed before it's drawn.

A page holds what the mushaf writes between two pause signs. Something that's over in a moment shares the page of what comes before it. The letters of a video are as large as they can be with each of these phrases whole on one page, from 210 pixels high down to 130, where a page has five lines.

Some phrases are too long even for that, and those have to be cut. In the whole Quran that makes 306 of 10,937 pages end inside a phrase. None of them ends on a little word like "from" or on "they said", and none begins with "except", because a page that says "there is no god" can't leave "except Allah" for the next one. If the reciter breathes somewhere in a phrase like that, the page ends there.

Every word is drawn once, at its place in the line. It waits at 45% white and goes to full white as it's recited, so no word moves. The only other thing on the screen is a small line near the bottom with the surah and the ayahs.

There's no box behind the letters. The footage is darkened evenly instead, by as much as its brightest spot behind the letters needs for a contrast of 7 to 1. A clip that's dark enough is left as it is. When a clip is shorter than the recitation, its end dissolves into its beginning and it runs again.

Pillow draws the Arabic through its Raqm layout engine, with HarfBuzz for shaping and FriBiDi for direction. The text is never reshaped beforehand, because shaped text that goes through Raqm is shaped a second time and comes out scrambled. The program checks for all three when it starts and stops if one is missing.

All the text sits between y 220 and y 1560, where the buttons of Reels and Shorts don't cover it.

## How the words are timed

The times from Quran.com are used for an ayah when there is one for each word on the screen and its file is as long as the recording in the video, to a tenth of a second. If the site doesn't answer, it's asked once more and then left alone, so a video never waits long for it.

Everything else goes to Whisper. It writes everyday spelling, splits words and adds numbers, so what it heard is compared with the ayah letter by letter. That only gives the times, and the text on the screen is always the one from Quran.com. The words of an ayah are lit one by one if Whisper heard at least 80% of them in the part of the recording where the ayah is. Otherwise the ayah is white from the start.

Whisper is the weaker of the two. In a test on 45 ayahs that have published times too, its `small` model could time 43 of them. 83% of the words in those came within half a second of the published time, and the worst one was 2.6 seconds off.

The log and the last lines of a run say how many ayahs followed which clock, and name the ones that were shown whole.

## Posting

`.github/workflows/daily_post.yml` renders the next passage and posts it to Instagram as a Reel, to a Facebook Page as a video, and to YouTube as a Short. It has no schedule, so it runs only when someone starts it from the Actions tab. [docs/automation-setup.md](docs/automation-setup.md) covers the accounts and keys it needs, the lines that make it run every day, and posting from your own machine.

A Short can't be longer than three minutes. When a recitation would run past that, the workflow skips the passage and takes the next one that fits. The search words for the footage are all from nature, and a clip whose title names people, animals, crosses, idols, graves or a brand is passed over. A title doesn't say everything that's in a clip, though, and nobody looks at a video before the workflow posts it.

## Planned reels

There's a second mode for one reel on a theme, with an English translation under the Arabic. It can't make one yet. It only takes passages marked as verified in `themes.json`, and none of the 33 there is. [docs/planned-reels.md](docs/planned-reels.md) explains how to verify a passage, plan the reel, and have it emailed to you before it's posted.

## Where everything comes from

- The text and the surah names come from the [Quran.com API](https://api.quran.com/api/v4) of Quran Foundation, field `text_qpc_hafs`, with full tashkeel, the pause signs and the number of each ayah.
- The word times come from the same API, field `segments` of a recitation.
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

The tests use placeholder words where a passage would be. Every network, Whisper and mail call in them is faked, so they send nothing. FFmpeg is faked too, except for one video of less than half a second that is made for real to check its colours. CI runs the same commands on every push to `master` and on pull requests.

## Files

```
generate_videos.py          # fetch, time, and render a video
overlay.py                  # the text on the screen: lines, places, light, darkening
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

The code is under the [MIT](LICENSE) licence. The two fonts in `fonts/` have licences of their own, and the texts are beside them. The King Fahd Complex's Hafs font can be used, copied and passed on for free, but not sold or changed. Gentium Book is under the SIL Open Font License 1.1.
