# File Converter for Linux & macOS

Linux and macOS port of [File Converter](https://github.com/Tichau/FileConverter) by Tichau. Right-click files in your file manager, pick a format, convert.

## Support the project :D

If you find this useful, you can [buy me a coffee](https://paypal.me/alextrysh).

## Quick Start

### Linux — download the release tarball

1. Grab `fileconverter-vX.Y.Z-linux-x86_64.tar.gz` from the [Releases page](https://github.com/AlexDevFlow/Media-Converter/releases).
2. Open a terminal in your downloads folder and run:

```bash
tar -xzf fileconverter-v*-linux-x86_64.tar.gz
cd fileconverter-v*/
./install.sh
```

The installer detects your file manager and sets up the right-click "File Converter" submenu. The bare `fileconverter` binary is also attached to each release for power users who want to manage placement themselves (`chmod +x fileconverter && ./fileconverter`).

### Linux — run from source

```bash
git clone https://github.com/AlexDevFlow/Media-Converter.git
cd Media-Converter
./install.sh
```

Requires Python 3.9+ and PyYAML (`python3-yaml` on most distros).

### macOS (beta)

macOS support is new as of v1.4.0. It's tested and CI runs the full suite on a
macOS runner, but it hasn't seen nearly as much real-world use as the Linux
side yet, so treat it as beta and please report anything odd.

```bash
git clone https://github.com/AlexDevFlow/Media-Converter.git
cd Media-Converter
./install.sh
```

The installer puts the tool in `~/.local/share/fileconverter` in its own venv
(no PyInstaller binary, so no Gatekeeper headaches), installs the media tools
with [Homebrew](https://brew.sh) if you don't have them, and builds a Finder
Sync extension that adds a real submenu to the right-click menu, just like the
Dolphin/Nemo submenu on Linux:

```
Right-click video.mkv >
  File Converter
  ├── To Mp4
  ├── To Mp4 (low quality)
  ├── To Gif
  ├── To Mp3
  ├── ...
  └── Configure presets...
```

The submenu only shows presets that work for every file you selected. If you
don't have the Swift toolchain, it falls back to one Quick Action per preset
instead (same conversions, just a flatter menu).

Conversions open a native progress window (per-file progress, ETA, cancel),
built by the installer with a tkinter fallback. Settings are native too:
double-click **File Converter.app** in `~/Applications`, or run
`fileconverter --settings`. Video encoding can use Apple's VideoToolbox
hardware acceleration if you turn on "Auto-detect" under GPU accel.

**Folder permissions.** The submenu hands your files to *File Converter.app*,
which opens them from an ordinary child process, so macOS asks for access the
first time you convert something on the Desktop, in Documents or in Downloads —
once per folder, in File Converter's name. Say yes and it stops asking. Leave
the prompt unanswered and the conversion doesn't fail, it *waits*: ffmpeg and
ImageMagick block inside `open()` until someone answers, and the progress
window sits there looking stuck. To skip the prompts altogether, add
**File Converter.app** — it lives in `~/Applications`, not `/Applications` — to
System Settings → Privacy & Security → Full Disk Access, which covers external
drives and iCloud Drive as well. Quick Actions are unaffected: they run inside
Apple's Services runner, which already has the access.

You'll need macOS 13 or newer, the Xcode Command Line Tools
(`xcode-select --install`, which give you Python 3.9+ and the Swift compiler),
and Homebrew for the media tools. If the submenu doesn't show up right away,
restart Finder with `killall Finder`, or check that the extension is enabled in
System Settings → General → Login Items & Extensions. One gotcha with the
tkinter fallback: the Tk that ships with macOS is ancient and draws blank
windows, so `brew install python-tk` if you end up needing it. Uninstall with
`fileconverter --uninstall`.

## How It Works

Right-click files in your file manager. A **File Converter** submenu shows conversion options filtered to the selected file types.

```
Right-click video.mkv >
  File Converter
  ├── To Mp4
  ├── To Mp4 (low quality)
  ├── To Mkv
  ├── To Webm
  ├── To Gif
  ├── To Mp3
  ├── To Ogg
  ├── ...
  └── Configure presets...
```

A progress window shows conversion status with estimated time remaining. Multiple files convert in parallel.

## Supported Formats

### Input (85 formats)

| Category | Formats |
|----------|---------|
| **Video** | 3gp, 3gpp, avi, bik, f4v, flv, m2ts, m4v, mkv, mov, mp4, mts, mxf, mpg, mpeg, ogv, qt, rm, ts, vob, webm, wmv |
| **Audio** | aac, aif, aiff, ape, dff, dsf, flac, m4a, m4b, mka, mp3, mpc, oga, ogg, opus, wav, wma, wv |
| **Image** | arw, avif, bmp, cr2, dds, dng, exr, gif, heic, ico, jfif, jp2, jpg, jpeg, nef, pbm, pgm, png, ppm, psd, raf, svg, tga, tif, tiff, webp, xcf |
| **Document** | csv, doc, docx, epub, html, key, numbers, odp, ods, odt, pages, pdf, ppt, pptx, rtf, txt, xls, xlsx |

### Output (38 formats)

| Category | Formats |
|----------|---------|
| **Video** | MP4, MKV, MOV, WebM, OGV, AVI |
| **Video codecs** | H.264 (default), H.265/HEVC, AV1, ProRes — selectable per preset for MP4/MKV/MOV (see [Video codecs](#video-codecs)) |
| **Audio** | MP3, AAC, M4A (AAC or ALAC), AIFF, OGG, OPUS, FLAC, WAV, WMA, AC3 |
| **Image** | PNG, JPG, WebP, AVIF, JP2, TIFF, BMP, TGA, ICO, GIF |
| **Document** | PDF, DOCX, ODT, RTF, TXT, HTML, EPUB, XLSX, ODS, CSV, PPTX, ODP |

> Note: not every input/output combination is meaningful (e.g. `csv → pptx`),
> and exotic codecs depend on what your local `ffmpeg`/`imagemagick` build
> supports. If a conversion fails, please open an issue with the source file
> type and target format.

## Dependencies

The installer checks for these and tells you what to install.

| Tool | Used for | Required? |
|------|----------|-----------|
| **FFmpeg** | Video and audio conversion | Yes |
| **ImageMagick** | Image conversion, PDF to image | Yes |
| **Ghostscript** | PDF processing | Recommended |
| **LibreOffice** | Office documents (docx, xlsx, pptx) | Optional |

### Install commands by platform

**macOS (Homebrew):**
```bash
brew install ffmpeg imagemagick ghostscript
brew install --cask libreoffice   # optional, for document presets
```

**Ubuntu / Debian:**
```bash
sudo apt install ffmpeg imagemagick ghostscript libreoffice
```

**Fedora:**
```bash
# ffmpeg-free lacks H.264/H.265 encoders. For video presets, install the full
# ffmpeg from RPM Fusion (https://rpmfusion.org/Configuration) instead:
sudo dnf install ffmpeg ImageMagick ghostscript libreoffice-writer libreoffice-calc libreoffice-impress
```

**Arch Linux:**
```bash
sudo pacman -S ffmpeg imagemagick ghostscript libreoffice-still
```

**openSUSE:**
```bash
sudo zypper install ffmpeg ImageMagick ghostscript libreoffice
```

For the Nautilus right-click menu (GNOME/Ubuntu), you also need:

```bash
# Ubuntu/Debian
sudo apt install python3-nautilus

# Fedora
sudo dnf install nautilus-python

# Arch
sudo pacman -S python-nautilus
```

## Usage

### Context menu

Right-click files in your file manager. The submenu only shows presets compatible with the selected files.

Supported file managers:
- **Nautilus** (GNOME/Ubuntu)
- **Nemo** (Cinnamon/Linux Mint)
- **Dolphin** (KDE)
- **Thunar** (XFCE)
- **PCManFM** (LXDE/LXQt)

### Terminal

```bash
# Convert a single file
fileconverter --conversion-preset "To Mp4" video.mkv

# Preset names are matched ignoring case, so this is the same thing
fileconverter --conversion-preset "to mp4" video.mkv

# Convert multiple files
fileconverter --conversion-preset "To Mp3" *.wav

# Use a file list
fileconverter --conversion-preset "To Jpg" --input-files list.txt

# No window: print the results, exit non-zero if anything failed
fileconverter --no-gui --conversion-preset "To Mp3" *.wav

# Open settings
fileconverter --settings

# Re-run setup
fileconverter --install

# Remove everything
fileconverter --uninstall

# Open the compression dialog (target size, resolution cap, audio bitrate)
fileconverter --compress big-video.mkv

# Share your presets with someone else
fileconverter --export-presets my-presets.yaml

# Merge someone's presets into yours (also accepts a whole settings.yaml)
fileconverter --import-presets their-presets.yaml
```

The exported file carries presets and nothing else — no paths, no language, no
window preferences. Importing merges by name and reports what actually changed,
so the presets that differ aren't buried under the ones that didn't.

`--conversion-preset` matches the name ignoring case, so `"To Mp4"`, `"To MP4"`
and `"to mp4"` all work. An exact match still wins, so if you have deliberately
made both `"My Preset"` and `"MY PRESET"` you get the one you typed; ask for a
spelling that matches both and it lists them rather than guessing. Ask for a
name that does not exist and it prints all of them, which is the quickest way
to see the list.

## Default Presets

| Preset | Output | Notes |
|--------|--------|-------|
| To Mp4 | MP4 | H.264, quality 30, AAC audio |
| To Mp4 (low quality) | MP4 | H.264, quality 20, lower bitrate |
| To Mkv | MKV | H.264, quality 30, AAC audio |
| To Mov | MOV | H.264, quality 30, AAC audio |
| To Webm | WebM | VP9 codec |
| To Ogv | OGV | Theora codec |
| To Avi | AVI | MPEG-4/XviD |
| To Mp4 (H.265) | MP4 | H.265/HEVC, ~half the size of H.264 |
| To Mkv (H.265) | MKV | H.265/HEVC |
| To Mp4 (AV1) | MP4 | AV1 via SVT-AV1, royalty-free |
| To Mov (ProRes) | MOV | ProRes HQ, edit-friendly mezzanine |
| To Gif | GIF | 15fps, palette-optimized |
| To Gif (low quality) | GIF | 10fps, 75% scale |
| To Mp3 | MP3 | VBR ~190kbps |
| To Mp3 (low quality) | MP3 | VBR ~100kbps |
| To Aac | AAC | VBR ~155kbps |
| To M4a | M4A | AAC in MP4 container, ~155kbps |
| To Ogg | OGG | Vorbis ~160kbps |
| To Opus | Opus | ~128kbps |
| To Flac | FLAC | Lossless, max compression |
| To Wav | WAV | 16-bit PCM |
| To Aiff | AIFF | Lossless 16-bit PCM (big-endian) |
| To M4a (Apple Lossless) | M4A | ALAC lossless, Apple ecosystem |
| To Wma | WMA | Windows Media Audio, ~160kbps |
| To Ac3 | AC3 | Dolby Digital, ~192kbps |
| To Png | PNG | Lossless |
| To Jpg | JPG | Quality 85 |
| To Webp | WebP | Quality 85 |
| To Avif | AVIF | Quality 80 |
| To Tiff | TIFF | LZW lossless |
| To Bmp | BMP | Uncompressed |
| To Ico | ICO | Windows icon |
| To Jp2 | JP2 | JPEG 2000, quality 85 |
| To Tga | TGA | Truevision Targa |
| To Pdf | PDF | From images or documents |
| To Docx | DOCX | Word format via LibreOffice |
| To Odt | ODT | OpenDocument Text |
| To Xlsx | XLSX | Excel format via LibreOffice |
| To Ods | ODS | OpenDocument Spreadsheet |
| To Pptx | PPTX | PowerPoint format via LibreOffice |
| To Odp | ODP | OpenDocument Presentation |
| To Epub | EPUB | Ebook (EPUB) via LibreOffice |
| To Rtf | RTF | Rich Text Format via LibreOffice |
| To Txt | TXT | Plain text via LibreOffice |
| To Html | HTML | HTML via LibreOffice |
| To Csv | CSV | From spreadsheets via LibreOffice |

### Preset families

Eight groups that apply a transformation and then convert. Each one covers the
outputs that make sense for it — the two scale-to-height families are video only.

| Family | Members | What it does |
|--------|---------|--------------|
| Rotate left | Mkv, Mp4, Mp4 (low quality), Webm, Ogv, Avi, Png, Webp, Jpg | Rotates 90° counter-clockwise |
| Rotate right | Mkv, Mp4, Mp4 (low quality), Webm, Ogv, Avi, Png, Webp, Jpg | Rotates 90° clockwise |
| Scale 25% | Mkv, Mp4, Webm, Ogv, Avi, Png, Webp, Jpg | Quarter size |
| Scale 75% | Mkv, Mp4, Webm, Ogv, Avi, Png, Webp, Jpg | Three-quarter size |
| Scale 720p | Mkv, Mp4, Webm, Ogv, Avi | Height 720, width follows the source aspect ratio |
| Scale 1080p | Mkv, Mp4, Webm, Ogv, Avi | Height 1080, width follows the source aspect ratio |
| Tempo - Pitch | Mp3 (25% slower / faster, pitched ±1 semitone) | Speed without pitch, or pitch without speed |
| Compress | Light, Balanced, Strong | Same format, smaller file — video, images and audio |

The two scale-to-height families never upscale: a source already at or below the
target is converted unchanged.

**Compress** hands back a smaller file *of the same kind* — an .mkv stays an
.mkv. The three levels name a quality, not a size, so they behave the same on a
3-second clip and a 3-hour one. For a size, see below.

Menus that can nest — GNOME's Nautilus, the macOS Finder submenu — show these as
eight folders. Nemo and Dolphin can't nest, so they list the top-level presets
plus a **More presets...** entry that opens the picker.

All presets are customizable in the settings window or directly in `~/.config/fileconverter/settings.yaml`. When upgrading from an older version, missing default presets are added automatically on next launch (your customisations are preserved).

`--no-gui` (or `FILECONVERTER_NO_GUI=1` in the environment) converts without
opening the progress window. Each finished file is printed as
`Done: name → path`, each failure as `FAILED: name` with the reason on stderr,
and the exit code is 1 if any file failed. Use it in scripts, cron jobs and
over SSH.

## Compressing

Two ways in, for two different questions.

**"Just make it smaller."** Right-click → **File Converter → Compress → Light /
Balanced / Strong**. Each level re-encodes at a fixed quality and keeps the
format, so an .mkv comes back an .mkv. Works on video, images and audio.

**"It has to fit in 25 MB."** Right-click → **File Converter → Compress
(custom)...**, or `fileconverter --compress file.mkv`. Choose a target size in
megabytes (per file, not for the batch), optionally cap the resolution and the
audio bitrate, and the dialog tells you what that will actually cost before you
commit:

```
Video about 1829 kbps, audio 128 kbps.
```

or, when the target is tight for the picture:

```
At that size the picture needs to be about 240p to stay watchable —
pick it above, or leave it and accept a soft image.
```

A target size uses two-pass encoding, which is why it takes roughly twice as
long as the quality levels. It stays on the software encoder even with GPU
acceleration turned on: NVENC and VideoToolbox rate control is tuned for
latency rather than for landing on a size.

The result is weighed, not assumed. If the file comes out over the size you
asked for, it is encoded again at a lower bitrate until it fits. If it cannot
fit at its resolution, the conversion says so, tells you the smallest size it
reached and keeps that file, instead of reporting a success you find out about
when the upload is refused.

The quality levels never hand back a bigger file. If a file is already smaller
than the level would make it (a JPEG saved at low quality, a video already
squeezed hard), it is left as it is and the conversion says why.

On a Mac without a working tkinter (Apple's own Python ships a Tk that opens
blank windows, and Homebrew's Python has none unless `python-tk` is
installed), Compress (custom)... asks through two plain system dialogs: how
hard to compress, and for a target size how many megabytes.

Lossless and uncompressed formats (wav, aiff, flac, bmp, tga) are deliberately
not offered — re-encoding PCM as PCM saves nothing.

## Settings

```bash
fileconverter --settings
```

Or from the context menu: **File Converter > Configure presets...**

### What you can configure

**Global:** max simultaneous conversions, auto-close window, run at low priority, hardware acceleration (Off / Auto / NVENC / VAAPI / VideoToolbox on macOS), UI language.

**Per-preset:** output format, video codec (H.264/H.265/AV1/ProRes), input file types, video quality/encoding speed/scale/rotation, audio bitrate/VBR/CBR/channels, image quality/scale/rotation, output filename template, post-conversion action, custom FFmpeg command override.

### Config file

Settings are stored in YAML at `~/.config/fileconverter/settings.yaml`. The
global keys:

```yaml
max_simultaneous_conversions: 2   # 1-16
exit_when_done: true
exit_delay_seconds: 3
hardware_acceleration: off        # off | auto | nvenc | vaapi | videotoolbox
language: auto                    # auto, or a locale code like it_IT
conversion_niceness: 0            # 0 = normal. 1-19 yields CPU to everything
                                  # else; the settings checkbox writes 10.
```

Example preset:

```yaml
presets:
  - name: "Video/To Mp4 (720p)"
    output_type: mp4
    input_types: [avi, mkv, mov, mp4, webm, wmv]
    output_template: "(p)(f)"
    input_post_action: none
    settings:
      enable_audio: true
      video_quality: 28
      video_encoding_speed: medium
      video_scale: 0.5
      audio_bitrate: 128
```

### Output filename templates

| Variable | Meaning |
|----------|---------|
| `(p)` or `(path)` | Parent directory of input file |
| `(f)` or `(filename)` | Input filename without extension |
| `(F)` | Input filename uppercase |
| `(o)` or `(outputext)` | Output extension |
| `(i)` or `(inputext)` | Input extension |
| `(p:d)` | ~/Documents/ |
| `(p:m)` | ~/Music/ |
| `(p:v)` | ~/Videos/ |
| `(p:p)` | ~/Pictures/ |
| `(d0)`, `(d1)` | Directory hierarchy levels |
| `(n:i)` | File number in batch |
| `(n:c)` | Total files in batch |
| `(d:FORMAT)` | Current date/time |

Default template is `(p)(f)` (same folder, same name, new extension). If the output file already exists, a number is appended automatically: `file (2).mp4`.

## Languages

The UI ships catalogues for 29 languages. On first launch it picks your system language automatically; you can override it from **Settings → Language** (the setting is saved in `~/.config/fileconverter/settings.yaml` and the window rebuilds instantly in the new language).

Coverage varies as of v1.5.0: Italian and English are complete, the other 28 are around 58% and fall back to English for the rest — mostly the compression dialog, which is new. Contributions very welcome.

Shipped locales: Arabic, Chinese (Simplified & Traditional), Czech, Dutch, English, French, German, Greek, Hebrew, Hindi, Hungarian, Indonesian, Italian, Japanese, Korean, Persian, Polish, Portuguese (Brazil & Portugal), Romanian, Russian, Serbian (Cyrillic & Latin), Spanish, Swedish, Thai, Turkish, Ukrainian, Vietnamese.

To add or update a translation, edit the `.po` file for your language in
[fileconverter/locales/](fileconverter/locales/) — fill in the empty `msgstr`
entries — then compile it:

```bash
msgfmt -o fileconverter/locales/<lang>/LC_MESSAGES/fileconverter.mo \
          fileconverter/locales/<lang>/LC_MESSAGES/fileconverter.po
```

Placeholders in curly braces (`{path}`, `{count}`, …) must survive verbatim:
they are substituted at runtime with `str.format`.

If you have changed user-facing strings in the code, refresh the template and
merge it into every language first:

```bash
find fileconverter -name '*.py' | sort > /tmp/pyfiles
xgettext --from-code=UTF-8 --language=Python --keyword=_ \
         --output=fileconverter/locales/fileconverter.pot --files-from=/tmp/pyfiles
for po in fileconverter/locales/*/LC_MESSAGES/fileconverter.po; do
    msgmerge --quiet --update --backup=none --no-fuzzy-matching "$po" \
             fileconverter/locales/fileconverter.pot
done
```

## Video codecs

MP4, MKV and MOV are containers — the codec inside is chosen per preset via the
`video_codec` setting (or the **Video Codec** dropdown in settings):

| Codec | Setting | Notes |
|-------|---------|-------|
| **H.264** | `h264` (default) | Universal compatibility, hardware-accelerated |
| **H.265 / HEVC** | `hevc` | ~half the size at similar quality; hardware-accelerated; tagged `hvc1` in MP4/MOV for Apple/QuickTime playback |
| **AV1** | `av1` | Royalty-free, smallest files; CPU-only (SVT-AV1) |
| **ProRes** | `prores` | Intra-frame editing mezzanine; keeps 10-bit 4:2:2; CPU-only. `prores_profile` 0–5 (3 = HQ) |

```yaml
presets:
  - name: "To Mp4 (H.265)"
    output_type: mp4
    settings:
      video_codec: hevc
      video_quality: 28
```

H.264 and H.265 use the GPU when hardware acceleration is enabled; AV1 and
ProRes always encode on the CPU.

## Hardware Acceleration

GPU-accelerated video encoding for MP4 and MKV output:

| Mode | GPU | Notes |
|------|-----|-------|
| **Off** | None | Software encoding (default, always works) |
| **Auto** | Auto-detect | Probes your system, picks the best available |
| **NVENC** | NVIDIA | Requires NVIDIA GPU + drivers |
| **VAAPI** | AMD / Intel | Works with Mesa drivers on most Linux systems |
| **VideoToolbox** | Apple silicon / Intel Mac | macOS only |

```yaml
hardware_acceleration: auto  # off | auto | nvenc | vaapi | videotoolbox
```

If hardware encoding fails, the app falls back to software encoding automatically.

## Building From Source

```bash
git clone https://github.com/AlexDevFlow/Media-Converter.git
cd Media-Converter
./install.sh
```

To build the standalone binary:

```bash
./build.sh
```

Produces `dist/fileconverter`, a standalone executable that bundles Python and all dependencies.

## Uninstalling

```bash
fileconverter --uninstall
```

Removes context menu entries, desktop entry, launcher scripts, and config directory. Does not remove the binary itself.

## Troubleshooting

**The context menu doesn't appear after install.**
Restart your file manager: `nautilus -q` (for GNOME). Then reopen it.

**"No compatible presets" when right-clicking.**
The file extension isn't in any preset's input list. Open settings and add it, or use the terminal.

**Custom FFmpeg commands.**
In a preset's settings, set `enable_ffmpeg_custom_command: true` and `ffmpeg_custom_command: "<your args>"`. The command is inserted between `-i input` and the output path.

**Preset folders in the context menu.**
Use `/` in the preset name. `Video/To Mp4` creates a "Video" submenu containing "To Mp4".

**Wayland support.**
Yes. GTK 4 supports Wayland natively.

**macOS: a conversion starts and the progress window never moves.**
macOS is waiting for an answer to a folder-permission prompt that you may not
have noticed — the converter is blocked until you give one. Answer it, or add
**File Converter.app** (in `~/Applications`) to System Settings → Privacy &
Security → Full Disk Access and it won't ask again.

## Release notes

Per-version notes live in [docs/releases/](docs/releases/).

## Credits

- Original [File Converter](https://github.com/Tichau/FileConverter) by Adrien Allard (Tichau)
- [FFmpeg](https://ffmpeg.org/), [ImageMagick](https://imagemagick.org/), [Ghostscript](https://ghostscript.com/), [LibreOffice](https://www.libreoffice.org/)

## License

GPLv3. Same as the original File Converter.
