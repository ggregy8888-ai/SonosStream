SONOS STREAM — Stream Windows Audio to Sonos Over Wi-Fi

OVERVIEW
Sonos Stream captures your Windows system audio (or microphone/line-in),
optionally applies real-time procedural Vinyl or Cassette analog emulation,
streams it over your local HTTP network as uncompressed 16-bit WAV (default,
~0.75-1.5 s latency), 24-bit FLAC (~3.5 s), or 320 kbps MP3 (~4 s), and
commands your Sonos speaker or stereo pair to play it.

It also includes a companion Chrome extension that delays browser video frames
in real time so YouTube/Twitch/web video stays in lip-sync with Sonos audio.

QUICK INSTALLATION (One-Time)
1. Extract the download and close any running copy.
2. Double-click install.bat.
   - If Python 3 is missing, install.bat installs Python 3.12 via winget.
     Close the window and run install.bat a second time to install packages.
   - Installs dependencies from requirements.txt (soco, soundcard, numpy,
     scipy, lameenc, soundfile) and creates a "Sonos Stream" Desktop shortcut.
   - Installed files use %LOCALAPPDATA%\Programs\SonosStream.
     Setup keeps the previous managed release for install.bat rollback.
     Use install.bat uninstall to remove installed files. Preferences are kept.
     See README.md for maintenance commands after deleting the download.
3. Optional manual install:
   py -3 -m pip install -r requirements.txt
   py -3 sonos_stream.pyw

   If the launcher cannot find the interpreter, use python in place of py -3.

LAUNCH & BASIC USAGE
1. Open "Sonos Stream" from your Desktop shortcut (or run sonos_stream.pyw).
2. On first launch, allow Python through Windows Firewall for Private networks.
   Without this, Sonos cannot pull the local HTTP audio stream.
3. Audio Source: usually "System audio -> ... (default)".
4. Target Speaker (Sonos): select your room or stereo pair (appears as one room).
5. Stream Format: WAV 16-bit (recommended for lowest latency), FLAC 24-bit, or MP3 320.
6. Click Play. Audio starts on Sonos in ~1-2 seconds.

STREAM FORMATS & LATENCY CONTROL
- WAV 16-bit (default): lossless, lowest latency (~0.75-1.5 s), ~1.5 Mbps Wi-Fi.
- FLAC 24-bit: lossless, slightly larger Sonos internal buffer (~3.5 s).
- MP3 320 kbps: fallback for congested Wi-Fi (~4 s).
- Auto-reset latency during pauses (enabled by default): if Wi-Fi jitter or
  PC/Sonos crystal clock drift builds extra buffer lag, Sonos Stream silently
  reopens the stream during a >1.5 s pause and snaps latency back to minimum.
- "Reset buffer" button: manual instant buffer flush without changing format.
- Measure actual acoustic latency: run measure_latency.bat while playing with
  other audio paused and a microphone near your Sonos speaker. The utility
  logs the result without changing Chrome's saved delay.

ANALOG MEDIA EMULATION (Vinyl & Cassette Presets)
Switchable live in the GUI or at launch via CLI (--preset, --seed):
- none: Off (No analog emulation)
- vinyl_new: Vinyl: Mint LP
- vinyl_classic: Vinyl: Classic (Lightly Used LP)
- vinyl_old: Vinyl: Worn & Warped LP
- cassette_type2: Cassette: Fresh Type II
- cassette_type1: Cassette: Lightly Worn Type I
- cassette_lofi: Cassette: Worn Lo-Fi Tape

Off bypasses analog effects. Live playback still limits loud peaks.
Cassette types describe the tape. The wear profiles combine hiss, pitch
variation and dropouts at playback. See ANALOG_MODEL.md for the physical
models and the calculated bass-filter response.

CLI examples:
  py -3 sonos_stream.pyw --format wav --preset vinyl_classic --seed 42
  py -3 analog_presets.py input.wav output.wav --preset cassette_type1 --seed 42

CHROME VIDEO DELAY EXTENSION (Lip-Sync for Browser Video)
One-time setup:
1. Open chrome://extensions in Chrome.
2. Enable "Developer mode" in the top-right corner.
3. Remove any previous portable copy. Click "Load unpacked" and select
   %LOCALAPPDATA%\Programs\SonosStream\chrome-extension (managed install)
   or chrome-extension inside your source folder (manual install).
4. After updates click Reload and refresh your video tabs. Check version 1.5.
5. Measure delay is available on desktop and in Chrome for System audio.
   Pause other sound and place the Windows microphone near Sonos.
   Cancel stops a measurement. Undo measurement restores the previous delay.
Usage:
- Controlled directly from the Sonos Stream app (per-room and per-format delay memory,
  0.00-5.00 s slider + +/-0.05 s / +/-0.1 s nudge buttons).
- Note: DRM-protected streams (Netflix, paid protected movies) block canvas
  frame capture by browser security design.

DIAGNOSTICS & TROUBLESHOOTING
- Native sample-rate check: py -3 check_rates.py (writes check_rates.txt).
- PC and Sonos must be on the same Wi-Fi/LAN, and Windows network set to Private.
- "Sonos is not pulling the stream": Windows Defender Firewall -> Allow an app
  through Windows Firewall -> check Private for Python.
- Sound also plays from laptop speakers: mute or lower laptop speakers, or if
  that controls loopback capture volume on your driver, keep Windows at 100%
  and adjust volume using the Sonos Volume slider inside Sonos Stream.
