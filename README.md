# Sonos Stream

**Stream any Windows audio to Sonos speakers over Wi-Fi — with low-latency lossless WAV/FLAC streaming, automatic Chrome lip-sync delay, and sample-free procedural Vinyl & Cassette analog emulation.**

---

## Why This Exists

Windows has no native "play system audio to Sonos" output. Existing workarounds usually suffer from one or more problems:

1. **Multi-second lag & drifting buffers:** Sonos buffers HTTP MP3 streams heavily (~4+ seconds), and over 20–30 minutes PC/Sonos sample-clock drift slowly inflates latency even further.
2. **Video out of sync:** Watching YouTube, Twitch, or browser streams with 0.75–2 s audio delay ruins lip-sync.
3. **No real-time tone/character shaping:** Sometimes you want pure lossless audio; other times you want authentic vinyl or cassette warmth without loading external sample packs or heavyweight DAW plugins.

**Sonos Stream** solves all three in a lightweight, self-contained Windows Python app + Chrome extension.

---

## What's Inside

| File / Folder | Purpose |
| :--- | :--- |
| `sonos_stream.pyw` | Main Tkinter desktop app, WASAPI loopback capture, drift-controlled HTTP streamer (`WAV` / `FLAC` / `MP3`), SoCo Sonos discovery & playback control, and CLI flags (`--format`, `--preset`, `--seed`). |
| `analog_presets.py` | Procedural `float64` DSP engine (`float32` output): 4× oversampled saturation, SOS Butterworth/biquad EQ, Catmull-Rom cubic wow/flutter/azimuth drift, RMS matching, `apply_analog_preset()`, `AnalogPresetStreamProcessor`, and offline WAV CLI. |
| `analog_artifacts.py` | Sample-free, seed-deterministic procedural noise & defect generators: Paul Kellet pink noise, 1–12 kHz tape hiss, Poisson-timed vinyl dust and pops with shaped stylus pulses, a 33⅓ RPM cyclic scratch, 15% crossfeed on defects, and tape contact-loss effects. |
| `chrome-extension/` | Manifest V3 extension (`manifest.json`, `background.js`, `content.js`) that polls `http://127.0.0.1:8765..8768/api/state` and delays `<video>` frames on a canvas overlay for accurate lip-sync. |
| `install.bat` | One-click Windows installer (installs Python 3.12 via `winget` if missing, installs `requirements.txt`, creates a Desktop shortcut). |
| `measure_latency.py` / `measure_latency.bat` | Command-line acoustic latency measurement through the running desktop app. Writes the result to a log without changing the saved Chrome delay. |
| `check_rates.py` | Read-only WASAPI loopback diagnostic showing each output device's native mix sample rate (`44100` / `48000 Hz`). |
| `tests/test_analog_presets.py` | Comprehensive `pytest` suite (DSP accuracy, anti-aliasing, spectral curves, streaming continuity, drift limiter, resync, and CLI). |

---

## How It Works Under the Hood

### 1. Native-Rate WASAPI Capture & Low-Latency HTTP Streaming
- Captures Windows loopback audio at the device's native mix rate (`44.1` or `48 kHz`) via `soundcard` + `GetMixFormat`, avoiding Windows resampler artifacts.
- Streams **uncompressed 16-bit WAV** by default (typically **~0.75–1.5 s** total delay on solid Wi-Fi), with live switching to **24-bit FLAC** (with subtle `±8 LSB` TPDF dither so Sonos never stalls on digital silence) or **320 kbps MP3**.
- Enforces `TCP_NODELAY`, an `8 KB` socket send buffer (`SO_SNDBUF`), a `25 ms` silence timeout, a **clock-lead drift limiter** (drops surplus frames cleanly with a 64-frame crossfade if capture bursts run ahead of real time), and **silent auto-resync during >1.5 s pauses** to eliminate long-term clock drift.

The audio server listens on the network interface used to reach Sonos and accepts audio requests from the selected speaker and its group coordinator.

### 2. Browser Video Lip-Sync (Chrome Extension)
- `content.js` hooks `video.requestVideoFrameCallback()` and captures frames at native 30/60 fps via `createImageBitmap` into a timestamped buffer. It lowers frame resolution as needed and bounds the estimated RGBA size of buffered frames and pending captures.
- The extension draws delayed frames on a canvas and releases its buffer in hidden tabs. In each visible page frame, the pixel buffer is capped at 128 MiB. Longer delays and higher frame rates can reduce the buffered resolution.
- Audio remains untouched in Windows; as soon as you click **Stop**, the overlay detaches and normal playback resumes. *(Note: DRM-protected streams block canvas capture at the browser level.)*

The extension uses a separate loopback-only API on ports 8765 through 8768. If all four ports are unavailable, audio can still play and the app reports that video sync is unavailable.

With a **System audio** source playing on Sonos, open the Chrome extension and select **Measure delay**. Pause other audio and place the Windows default microphone near the Sonos speaker. The desktop app sends three short tones through the active Sonos audio stream and measures their arrival over about 20 seconds. The measurement starts at the app's audio encoder, so Windows capture and microphone buffering can leave a small offset. The microphone closes after the measurement and the recording stays in memory.

A successful calibration enables Chrome video sync and saves the measured delay for the chosen Sonos room and WAV, FLAC or MP3 format. The existing delay stays in effect if the tones are hard to hear, the measurement is inconsistent or the delay exceeds the 5-second video buffer. The popup shows the outcome even if you close and reopen it during measurement. Run `measure_latency.bat` to measure and log the delay without changing the Chrome setting.

### 3. Procedural Vinyl & Cassette Emulation (`float64` DSP, Zero WAV Samples)

The presets describe playback condition. **Vinyl Mint** represents a clean new record. **Vinyl Classic** represents a well-kept older record with light wear. **Vinyl Worn & Warped** adds heavier wear, stronger pitch drift, and a recurring scratch.

The cassette presets combine tape character with a degree of wear. **Fresh Type II** is the cleanest profile. **Lightly Worn Type I** adds hiss and occasional dropouts. **Worn Lo-Fi** adds stronger filtering, drift, and dropouts. Type I and Type II describe tape types. The dropout settings control how often and how deeply playback dips.

**Off** bypasses analog effects. Live streaming still applies peak protection above approximately -1 dBFS.

See [How the analog presets relate to the physical media](ANALOG_MODEL.md) for the calculated filter responses, differences between vinyl, cassette and CD, and the limits of the emulation.

The artifact generators use the `--seed` value.
- **4× Oversampled Saturation (`resample_poly`):** Asymmetric tube/vinyl waveshaping (`tanh(drive * (x + bias)) - tanh(drive * bias)` + 1st-order `5 Hz` DC-blocker, plus `>4 kHz` inner-groove saturation on `vinyl_old`), and symmetric tape saturation with HF pre-emphasis (`+2..+4 dB`), odd-harmonic coloration, and inverse HF de-emphasis.
- **RMS Auto-Compensation:** Matches post-saturation RMS to pre-saturation RMS (capped at `+6 dB`) before the `-1 dBFS` soft-knee peak limiter so presets never slam the output stage.
- **SOS IIR Filtering:** All sub-HPFs, elliptical EQ that narrows stereo bass (`120–180 Hz`), tape head-bump peaking EQ (`55–95 Hz`), and high-cut LPFs use `scipy.signal.butter(..., output="sos")` / RBJ biquads and `sosfilt`.
- **Organic Wow, Flutter & Azimuth Drift:** Fractional delay line using 4-point Catmull-Rom cubic interpolation modulated by periodic LFOs (`0.555 Hz` for 33⅓ RPM vinyl; `1.25 Hz` + `6.0–8.5 Hz` flutter for cassette) plus LPF random motor drift and `0.25 Hz` L/R azimuth skew (`0.05–0.22 ms`).
- **Procedural Artifacts:**
  - *Vinyl clicks & pops:* Discrete single-groove Poisson events convolved (`fftconvolve`) against smooth, non-ringing bipolar stylus-inspired clicks and phono-inspired low-mid pulses, per-click body variation, `15%` L/R cartridge crosstalk, Campbell-theorem analytical RMS scaling, and an optional `1.800 s` (`±12` samples jitter) panned 33⅓ RPM scratch.
  - *Cassette dropouts:* Poisson-timed contact-loss approximations with raised-cosine envelopes (`12 ms` attack / `55 ms` release), a depth-dependent gain dip, a `1.5 kHz` low-pass blend, and `±8 ms` L/R stereo skew.

| Preset | Media | HPF | LPF / Shelf | Sat Drive | Wow / Flutter / Azimuth | Noise / Artifacts |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `none` | Analog emulation off | — | — | — | — | — |
| `vinyl_new` | Clean new LP | `22 Hz` | `17.5 kHz` | `1.25` / bias `0.03` | `0.08%` | Pink `-68 dBFS`, Clicks `-59 dBFS` |
| `vinyl_classic` | Well-kept older LP | `28 Hz` | `14.5 kHz`, `-1.5 dB @ 9 kHz` | `1.75` / bias `0.06` | `0.18%` | Pink `-60 dBFS`, Clicks `-50.5 dBFS` |
| `vinyl_old` | Heavily played, warped LP | `45 Hz` | `11.0 kHz`, `-2.5 dB @ 6 kHz` | `2.30` / bias `0.10` + `>4 kHz` | `0.38%` | Pink `-52 dBFS`, Clicks `-43.5 dBFS` + cyclic scratch |
| `cassette_type2` | Good-condition Type II tape | `30 Hz` | `15.5 kHz` (+2 dB @ 55 Hz) | `1.45` / pre `+2 dB @ 4.5 kHz` | `0.10%` / `0.03%` / `0.05 ms` | Hiss `-62 dBFS`, Dropouts `0.0` |
| `cassette_type1` | Lightly worn ferric Type I tape | `40 Hz` | `13.0 kHz` (+3.5 dB @ 65 Hz) | `2.00` / pre `+3 dB @ 4.0 kHz` | `0.24%` / `0.08%` / `0.12 ms` | Hiss `-54 dBFS`, Dropouts `0.15` |
| `cassette_lofi` | Heavily worn tape | `75 Hz` | `8.5 kHz` (+3 dB @ 95 Hz) | `2.70` / pre `+4 dB @ 3.2 kHz` | `0.45%` / `0.16%` / `0.22 ms` | Hiss `-46 dBFS`, Dropouts `0.65` |

The vinyl presets schedule dust and pop events at nominal rates of 0.77, 2.35, and 5.30 per second, from Mint to Worn. For cassette playback, the model schedules approximately 0, 0.31, and 1.21 dropout events per second, from Fresh Type II to Worn Lo-Fi.

---

## Installation

### Option A: One-Click Windows Setup

1. Extract the download and close any running copy before starting `install.bat`. It locates Python 3.10+ or offers the Python 3.12 installation via winget. If prompted, reopen the installer after Python is installed.
2. Setup builds an isolated Python environment under `%LOCALAPPDATA%\Programs\SonosStream`, checks dependencies and switches the desktop shortcut. The original download can then be moved. Launch **Sonos Stream** from the shortcut. Allow Python on private networks if Windows Firewall prompts.
3. For an update, run setup from the new extracted download. One previous managed release is retained. Close the app before using `install.bat rollback` or `install.bat uninstall`. If you deleted the download, run the maintenance script from PowerShell with Python 3.10+:

```powershell
py -3 "$env:LOCALAPPDATA\Programs\SonosStream\setup_windows.py" rollback
py -3 "$env:LOCALAPPDATA\Programs\SonosStream\setup_windows.py" uninstall
```

Choose one command. Uninstall asks for confirmation and preserves the system Python and user preferences in `%APPDATA%\SonosStream`. Remove the unpacked extension separately in Chrome. Rollback applies to managed releases only. For the original portable version, retain its folder and launch its Python script directly.

### Option B: Manual Python Setup (Python 3.10+)
```powershell
cd C:\path\to\SonosStream
py -3 -m pip install -r requirements.txt
py -3 sonos_stream.pyw
```

If the Python launcher cannot find the interpreter, substitute `python` for `py -3`.

### Chrome Video Sync Extension (Optional)
1. Open `chrome://extensions` in Google Chrome (or Edge/Brave).
2. Enable **Developer mode** (top right).
3. For managed installs, remove any old portable extension and choose **Load unpacked** with `%LOCALAPPDATA%\Programs\SonosStream\chrome-extension`. Manual installs use the source checkout's `chrome-extension` folder.
4. Start playback with a **System audio** source. The popup identifies the active room, stream format and video state. A delayed image is reported after the first frame is drawn. Zero delay, loss of the audio receiver and hidden tabs release the overlay.
5. Use **Measure delay** in the extension or desktop window. Cancel from either window. **Undo measurement** restores the prior setting for the current room and format until another edit. The slider and automatic reset are in **Advanced & diagnostics**. Left/right arrows adjust volume by 1 or delay by 50 ms. Hold Shift for 5 or 100 ms. **Reset buffer** briefly reopens the audio stream.

After an extension update, reload its card in `chrome://extensions`. The card shows the new version once Chrome has loaded it. Reload any video tabs to pick up the new content script. Increment the manifest version with every extension update.

---

## CLI Usage & Tests

Launch desktop app with preset and format preselected:
```powershell
py -3 sonos_stream.pyw --format wav --preset vinyl_classic --seed 42
```

Process a standalone WAV file offline with any preset:
```powershell
py -3 analog_presets.py input.wav output.wav --preset cassette_type1 --seed 42
```

Run the test suite:
```powershell
py -3 -m pip install pytest
py -3 -m pytest tests -v
```

---

## License

MIT License — see [LICENSE](LICENSE).
