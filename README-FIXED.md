# Sonos Stream Fixed 1.6.2

This copy can be tested without replacing Sonos Stream Fixed 1.5.2. Start with
[README.txt](README.txt) for playback or [README.md](README.md) for setup.

## Separate installation

- Start.bat launches the portable copy. A direct launch with Python is also
  supported: `python -B sonos_stream.pyw --format flac --preset pure`.
- Optional managed setup uses `%LOCALAPPDATA%\Programs\SonosStreamFixed160`
  and creates `Sonos Stream Fixed 1.6.2.lnk`. The folder is shared with 1.6.x:
  setup updates it in place and renames its own older 1.6.x shortcuts. Both shortcut locations are
  checked for an ownership stamp before updates or removal.
- Settings and rotating logs live in `%APPDATA%\SonosStreamFixed160`.
  Settings from 1.6.0 and 1.6.1 are kept. Nothing is imported from 1.5.x or earlier.
- The extension and CLI use the ID `SonosStreamFixed160` on loopback ports
  8785-8788. Load the new extension and refresh video tabs. Do not have two
  extensions overlaying the same video or two players controlling one room.
- Use `install.bat repair`, `install.bat rollback` or `install.bat uninstall`
  only for a managed 1.6.2 installation. Rollback requires a previous release
  under this same root. To return to 1.5.2, close this copy and launch the
  old one. Switch back to its extension and refresh affected tabs.

## Audio modes

| Sound mode | Peak limiter | FLAC dither | Small clock corrections |
| --- | --- | --- | --- |
| Pure Digital (`pure`) | Off | Off | Off |
| Clean Protected (`none`, default) | Above about -1 dBFS | Optional, on by default | On |
| 13 analog presets | Optional, after effects | Optional, on by default | On |

Pure Digital passes captured PCM to the output conversion. WAV is 16-bit,
FLAC is 24-bit and MP3 remains lossy at 320 kbps. Samples outside the output
range saturate at its limits. An already playing analog preset fades out for
up to 10 ms on entry to Pure Digital. Start directly in Pure Digital for
sample comparisons. A measurement explicitly adds tones.

Windows mixing, volume processing, the device rate and speaker processing
are outside this bypass. Capture gaps, severe clock drift or network stalls
can still insert silence or lose samples. No claim is made about bit-perfect
delivery from a source file to the physical speaker. If very compressible
FLAC silence stalls a receiver, select WAV or use Clean Protected with
FLAC silence protection enabled.

## Sound Studio and Move 2

See the [listening guide](README.md#analog-presets) for live controls, saved
profiles, meters and speaker status. Presets and unsaved active settings are
local to the new profile. Compare dry temporarily selects Clean Protected.
Analog presets carry a
fixed gain that matches their average loudness to clean sound at default
controls. It is not automatic volume control, so a single track can
still differ by about 1 dB or more. Vinyl, tape and reel noise
continues during pauses until you press Stop. Turn on "Mute noise and crackle
in silence" to fade it out after half a second of digital silence; Lo-Fi: Focus
does so by default. The stereo meter reads the processed signal before encoding. The analog
peak protector rounds peaks above about -1 dBFS towards a -0.3 dBFS sample
ceiling. Intersample peaks can still exceed 0 dBTP.

Battery status follows the selected speaker, even in a group. General
Trueplay status comes from RoomCalibration when the device reports it.
Auto Trueplay and microphone settings stay under Sonos control.

## Stability changes and operating limits

- Windows capture has a 200 ms safety buffer, so a brief stall of the PC no
  longer loses audio. It adds no steady delay. Silence is inserted only once a
  block is 100 ms late, and never while real audio is waiting to be read.
- Small sustained capture-clock errors in processed modes use a windowed
  sinc interpolator with at most one frame of correction per normal block.
  Emergency skips join the first unsent samples to the new block. The input
  driver discontinuity counter and net clock correction appear in diagnostics.
- The MP3 queue holds complete stereo PCM blocks. Every HTTP listener gets
  its own LAME encoder. Trimming happens before encoding, including on slow
  connections. MP3 queue byte counts therefore describe PCM. The sent byte
  count describes encoded data. Each additional listener requires encoding.
- Missing saved room IDs require selection. Reset, format changes and
  automatic recovery verify the current stream URI before replacing playback.
  A source change while preparing a reset may end this local session.
  Network checks and external commands cannot be made atomic across devices.
- The automatic recovery switch also controls quiet-gap resets. When the
  speaker is still PLAYING this URI but delivery is missing, up to three
  retries use backoff of 6, 12 and 24 seconds plus polling and startup grace.
  Five seconds of healthy delivery refreshes the retry budget. Paused and
  stopped speakers are left alone, except when Sonos stops within 20 seconds
  of a delivery stall: that restarts after about 2 seconds, with the same limit. Check the room and use Reset buffer for
  manual recovery, or Stop and Play if an explicit takeover is desired.
- Browser scheduling uses each frame's expected presentation time, with
  no half-frame advance for slow video. Last frame delay is the last
  render timestamp minus the original expected display time. It does not
  measure panel scanout or acoustic latency. Calibration probes run through
  the active DSP, after capture. Windows input buffering is not measured
  separately. Profiles are per room and format. Remeasure after mode changes
  if needed. Advanced controls and slider arrow keys adjust by 5 ms
  (Shift + arrow adjusts by 10 ms).
- Chrome host access, extension authorization and dependency locking have
  not been redesigned in this release.

## Validation

Run `python -B -m pytest -p no:cacheprovider tests` with pytest and the
requirements installed. Use a disposable APPDATA directory for isolated
stream logs. With FFmpeg on PATH, tests also decode raw live FLAC and MP3
streams. Run `node tests/video_sync.mjs` for the simulated Chrome tests.

To check a physical Move 2, compare its charge with the Sonos app, then
remove it from the dock and wait for a refresh. Switch rooms and check
that the old reading clears. Confirm Auto Trueplay in the Sonos app.
Compare a saved analog profile with Clean Protected at a comfortable level.
Keep the source running when comparing because of the speaker buffer.

For a real-room check, start WAV, switch to FLAC, pause the source for
30 seconds and resume it. Repeat in Pure Digital and Clean Protected.
Try a short network interruption, then change source on Sonos and verify
that Reset and Stop preserve it. Check lip sync at normal and low frame
rates in Chrome. Test the installer separately from portable playback.

## Windows playback verification on 20 December 2026

Launching Start.bat from this extracted folder in File Explorer delivered WAV
and FLAC to a physical Sonos Move 2. Selecting Vinyl Warm kept FLAC playback
active. The charge reading was 100%, Full / Dock. The general calibration API
returned unavailable, so Auto Trueplay could not be verified. No firewall rules
were changed. A previous launch from the agent execution environment had failed
to receive the speaker connection. Repeat playback from the normal Windows
launcher before diagnosing firewall settings.

The older installer log belongs to Programs/SonosStreamFixed and version 1.5.1.
Use install.bat from this folder for the separate SonosStreamFixed160 installation.
The installer now displays its source, destination and exact application path,
and checks the source version before installation or repair.

## Auto Trueplay investigation

On the tested Move 2, GetRoomCalibrationStatus returned
RoomCalibrationAvailable=0 and RoomCalibrationEnabled=0. The UPnP service
description and the exposed status pages supplied no confirmed Auto Trueplay
on/off field. The device description only advertised Trueplay SDK version 6.
These observations do not establish that automatic tuning is disabled.

The Move 2 header now says Auto Trueplay / Check Sonos app. This is a direction
to check the setting, not a live on/off reading. No inferred status is displayed.
Use Settings > Your System > Move 2 > Sound > Trueplay in the Sonos mobile app.
Microphones must be enabled for automatic tuning. See
https://support.sonos.com/en-us/article/automatic-trueplay-tm

No microphone, calibration or playback settings were changed for this check.
