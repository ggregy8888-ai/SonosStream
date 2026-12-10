# Reddit Post Draft

## Suggested Titles
- **r/sonos:** `I built a free Windows app to stream PC audio to Sonos in lossless WAV (~0.75s latency), auto-sync Chrome video lip-sync, and emulate Vinyl & Cassette in real time`
- **r/audiophile / r/python:** `Sonos Stream: Low-latency Windows-to-Sonos WAV/FLAC streamer with Chrome video lip-sync and a sample-free procedural Vinyl/Cassette DSP engine in NumPy/SciPy`

---

## Post Body (Copy & Paste)

Hey everyone! I built **Sonos Stream**, a lightweight open-source Windows desktop app (+ Chrome extension) that turns your PC into a low-latency local audio broadcaster for Sonos speakers — and includes a real-time procedural **Vinyl & Cassette** analog emulation engine built purely in NumPy/SciPy (zero WAV samples).

---

### Why I Built It
Windows still doesn't have an easy built-in way to route arbitrary system audio to Sonos speakers over Wi-Fi without extra hardware or clunky virtual cables. And whenever you try generic HTTP MP3 streamers:
1. **Huge buffer lag (4+ seconds)** makes watching YouTube or Twitch unbearable because the video is seconds ahead of the audio.
2. **Clock drift** between your PC's soundcard crystal and your Sonos speaker slowly bloats the buffer over 20–30 minutes.
3. **Sometimes you just want warm analog character** on digital streams — without spinning up a DAW or downloading static crackle loops.

---

### What's Inside
* **`sonos_stream.pyw`** — Tkinter GUI, WASAPI native-rate loopback capture, multi-format HTTP server (`WAV 16-bit`, `FLAC 24-bit`, `MP3 320`), Sonos discovery/playback control via `soco`, and live format/preset switching.
* **`analog_presets.py` & `analog_artifacts.py`** — Pure `float64` real-time + offline DSP engine with 6 analog presets (`vinyl_new`, `vinyl_classic`, `vinyl_old`, `cassette_type2`, `cassette_type1`, `cassette_lofi`) plus clean bypass.
* **`chrome-extension/`** — Lightweight Manifest V3 extension that delays browser `<video>` frames on an overlay canvas so lip-sync matches your Sonos speaker delay.
* **`measure_latency.py` & `check_rates.py`** — Diagnostic tools to measure exact acoustic PC-to-speaker latency with a mic and inspect native WASAPI mix rates.

---

### How It Works Under the Hood

**1. Low-Latency Streaming & Drift Control (~0.75–1.5 s on WAV)**
* Captures Windows loopback audio at its **native hardware mix rate** (`44.1` or `48 kHz` via `GetMixFormat`) so Windows doesn't resample behind your back.
* Streams **16-bit PCM WAV** by default (or live-switch to **24-bit FLAC** with subtle `±8 LSB` TPDF dither so Sonos never stalls on digital silence, or **320 kbps MP3** for weaker Wi-Fi).
* Uses `TCP_NODELAY`, a tiny `8 KB` `SO_SNDBUF`, a clock-lead drift limiter (with 64-frame crossfading), and **silent auto-resync during >1.5 s pauses** — when you pause a video or between tracks, it quietly flushes accumulated buffer drift back to minimum latency.

**2. Chrome Video Lip-Sync**
* The extension polls `http://127.0.0.1:8765..8768/api/state` from the desktop app.
* Using `requestVideoFrameCallback()` + `createImageBitmap`, it buffers frames at native 30/60 fps and renders them onto a transparent `<canvas>` overlay delayed by `0.00–5.00 s` (saved per stream format). Hit **Stop** and the video snaps right back to normal. *(DRM-protected video like Netflix is skipped due to browser `SecurityError` restrictions.)*

**3. Sample-Free Procedural Vinyl & Cassette DSP (`float64`)**
Instead of looping pre-recorded crackle WAVs, everything is generated deterministically from a `seed` and runs comfortably under ~1 ms per 1024-sample block:
* **4× Oversampled Saturation (`scipy.signal.resample_poly`):** Asymmetric tube/vinyl waveshaping (`tanh` + bias + 5 Hz DC-blocker, plus `>4 kHz` inner-groove saturation on `vinyl_old`) and symmetric tape saturation with HF pre-emphasis/de-emphasis and 3rd-harmonic punch. Includes RMS auto-matching (capped at `+6 dB`).
* **IIR SOS Filtering:** Sub-HPFs, vinyl elliptical EQ (gradually narrowing stereo bass with Side cutoffs of `120–180 Hz`), cassette head-bump peaking EQ (`55–95 Hz`), and high-cut LPFs.
* **Catmull-Rom Fractional Delay Wow/Flutter:** Modulated by periodic LFOs (`0.555 Hz` for 33⅓ RPM vinyl, `1.25 Hz` + `6.0–8.5 Hz` flutter for cassette), LPF motor drift, and `0.25 Hz` L/R azimuth drift (`0.05–0.22 ms`).
* **Procedural Defects:** Discrete single-groove vinyl clicks & warm pops convolved with bipolar stylus-inspired clicks and low-mid pop pulses, `15%` crossfeed on defects, an optional `1.800 s` cyclic scratch, and cassette contact-loss effects (`12 ms` attack / `55 ms` release, a gain dip and `1.5 kHz` low-pass blend with `±8 ms` L/R skew).

---

### How to Install & Use
1. Download/extract the `SonosStream` folder somewhere permanent (e.g., `C:\SonosStream`).
2. Double-click **`install.bat`** (auto-installs Python 3.12 via `winget` if needed, installs `soco`, `soundcard`, `numpy`, `scipy`, `lameenc`, `soundfile`, and puts a **Sonos Stream** shortcut on your Desktop).
3. Run **Sonos Stream**, allow Python through **Windows Firewall (Private networks)** when prompted, pick your audio source and Sonos room, and hit **Play**.
4. *(Optional Chrome lip-sync)* Go to `chrome://extensions` → enable **Developer mode** → **Load unpacked** → pick the `chrome-extension` folder.
5. *(Optional offline WAV CLI)*
   ```bash
   python analog_presets.py input.wav output.wav --preset vinyl_classic --seed 42
   ```

---

### Links
* **GitHub Repository:** https://github.com/ggregy8888-ai/SonosStream
* **Direct ZIP Download:** https://github.com/ggregy8888-ai/SonosStream/archive/refs/heads/main.zip

Happy to answer questions about the Sonos HTTP buffering quirks, WASAPI capture, or the DSP chain!
