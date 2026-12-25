# Sonos Stream Fixed 1.6.2

Play Windows audio on a Sonos room or stereo pair over Wi-Fi. Pick **System audio**, choose your room and press **Play**. Start with **16-bit WAV** for video. You can also stream **24-bit FLAC** or **320 kbps MP3**, or select a microphone or line input.

[Fixed launch and recovery](README-FIXED.md) · [Install or update](#installation) · [Sync Chrome video](#sync-chrome-video) · [Analog presets](#analog-presets)

**Watching YouTube?** Sonos buffers audio, so the picture can arrive first. The optional Chrome extension holds back the picture to match your room. It leaves Windows audio alone. This is useful for watching video, but the speaker delay still matters for games and live monitoring.

**Version 1.6.2 updates 1.6.0 and 1.6.1 in place and runs separately from older builds.** Use **Start.bat** for portable playback with existing Python packages. No setup is performed. Settings, logs, shortcuts, installed files and the Chrome connection are independent from 1.5.2. Use only one controller per room and only one video extension per tab. Disable the older extension before loading this one.

**For transparent PCM** select **Pure Digital** in **Sound Studio** and WAV or FLAC. Clean Protected remains the default. See [audio details and limits](README-FIXED.md).

## What's changed since the first build

| Version | Changes |
| --- | --- |
| [First build](https://github.com/ggregy8888-ai/SonosStream/commit/4e23210) | Windows audio streaming, browser video delay and six vinyl and cassette presets were already available. |
| [1.2](https://github.com/ggregy8888-ai/SonosStream/commit/9547f99) | Improved group coordinator handling, format changes and buffer resets. Restricted audio requests to the selected speaker and coordinator. Updated desktop controls and documented the analog model. |
| [1.4](https://github.com/ggregy8888-ai/SonosStream/commit/fa2a282) | Added microphone calibration from Chrome, refined preset descriptions and improved drift control, video buffering and playback handoff when another source takes over. |
| [1.5](https://github.com/ggregy8888-ai/SonosStream/commit/b431f3a) | Separate measurements and manual adjustments for each room and format. Measure, cancel or undo in the desktop app. The Chrome popup is read-only. Added compact controls, diagnostics and a Windows installer with rollback. |

**1.6.2** restarts playback by itself when Sonos stops within 20 seconds of a network stall. Previously the app treated this as a pause and stayed silent until **Reset buffer**. Ordinary pauses and stops are still left alone, retries stay bounded, and **Auto-reconnect** must be on.

**1.6.1** fixes audio lost during brief PC stalls: capture has a 200 ms safety buffer, late blocks are no longer replaced with silence, and silence invented by the capture library is rejected. It adds **Lo-Fi: Focus**, a muffled profile for background listening, and matches the average loudness of every analog profile to clean sound. Vinyl, tape and reel noise continues during pauses. Settings and calibration from 1.6.0 are kept.

**1.6.0** added Sound Studio with eight live controls, seven new analog profiles, saved sounds and stereo meters. The header shows battery and Trueplay information when available. The window uses one column on smaller screens.

**1.5.2** added Pure Digital, smooth clock correction and gap joins in processed modes, one MP3 encoder per connection, checks before restarting Sonos, bounded reconnection, exact frame scheduling and 5/10 ms adjustments.

**Earlier 1.5.1 fixes:** Low/VFR frame-rate adaptation, stale Chrome overlay release, acknowledged encoder resync, persistent legacy-name ambiguity markers, transactional shortcut stamps, short-block preset crossfades, stable audio source IDs, and rotating/rate-limited diagnostics. Delay tuning still retains queued frames; increasing the delay can briefly hold the picture and decreasing it skips ahead.

Version numbers follow the bundled extension. The first public commit includes extension 1.1.

## Installation

1. Extract the ZIP, close Sonos Stream Fixed and run **`install.bat`**. It uses Python 3.10+ or tries to install Python 3.12 via winget. If prompted, run setup again after Python finishes installing.
2. Press **1** to launch **Sonos Stream Fixed 1.6.2** or **2** to locate the desktop shortcut. You can also launch it from the Start menu. The PC and speaker need to be on the same local network. If Windows Firewall prompts, allow Python on your trusted private network.
3. Choose the **System audio** device your applications use, a Sonos room and **WAV**. Press **Play**. For audio alone, setup is complete.

**Updating from a portable copy?** Run `install.bat` once to move to a managed installation under `%LOCALAPPDATA%\Programs\SonosStreamFixed160`. The shortcut now points there. If you use Chrome, switch the extension to the installed folder below before moving or deleting the download. Keeping the portable setup is also possible. Its shortcut depends on the original folder.

**Running setup again** checks the existing installation and refreshes both shortcuts. If the files match and verification passes, setup skips package installation and keeps your rollback version. To force a rebuild, close the app and run `install.bat repair` from the extracted download. Check `%LOCALAPPDATA%\Programs\SonosStreamFixed160\setup.log` for installer errors.

**Future updates:** Close the app and run `install.bat` from the new download. Setup keeps one previous managed installation. User settings stay under `%APPDATA%\SonosStreamFixed160`. The app backs up older settings before migrating them and saves changes via a temporary file.

## Sync Chrome video

1. Open `chrome://extensions`, enable **Developer mode** and choose **Load unpacked**. When migrating, disable the old unpacked copy first. Select this folder for managed installations:

   ```text
   %LOCALAPPDATA%\Programs\SonosStreamFixed160\chrome-extension
   ```

   For manual installs, choose `chrome-extension` inside your project folder. On later updates, click **Reload** on the extension card, check for **1.6.2** and refresh open video tabs.
2. Start **System audio** playback to Sonos. Pause other audio, place the Windows default microphone near the speaker and select **Measure delay** in the Windows app. Expect three short tones over about 20 seconds. The desktop app uses the microphone for this measurement and keeps the recording in memory. Use **Cancel** in the desktop app to stop the measurement.
3. A successful measurement turns on sync for the selected room and format. A weak, inconsistent or out-of-range result leaves the previous delay in place. If lips move before you hear the words, increase the delay. If the voice comes first, decrease it.
4. For example, **1,240 ms measured + 50 ms adjustment = 1,290 ms applied**. **Undo measurement** restores the previous setting until the next edit. Open **Advanced & diagnostics** for the slider, fine adjustments of 5 or 10 ms, automatic recovery and a report you can copy. Remeasure after changing sound mode if needed. Profiles are shared across modes for each room and format.

The popup shows the desktop connection, room, format, video sync and extension version. Video delay appears only while the active tab is drawing delayed frames. The desktop app checks for recent audio delivery to the current receiver. This is a network check. Only an acoustic test can tell you when sound reaches your seat.

### If playback looks wrong

- **Back on PC speakers?** Press **Stop** or close the desktop app. The extension releases its delayed picture when it detects the stop or loses contact. Refresh an old video tab if it still shows delayed frames after an extension update.
- **Video looks softer?** The extension limits estimated frame storage to 128 MiB per page frame. Longer delays and higher frame rates can reduce resolution. The popup reports the drawn frame size.
- **Netflix or other protected video?** Video sync requires access to the frames. The extension skips encrypted players, so Netflix video sync is unsupported.
- **Drift after a long session?** Try **Reset buffer**. It briefly reopens the stream. Recheck the delay after changing rooms or formats. Network conditions and device buffering affect the result.
- **Audio works but sync is unavailable?** The extension talks to a local control API on `127.0.0.1`, ports 8785 through 8788. If all four are busy, audio can continue without video sync.

## Analog presets

Use **Clean Protected** for peak protection or **Pure Digital** for an unprocessed signal. Choose one of 14 analog profiles in **Sound Studio**. The app generates the effects without recorded noise loops.

| Vinyl | Cassette |
| --- | --- |
| Mint LP · light surface noise | Fresh Type II · low hiss, no dropouts |
| Classic · lightly used LP with more surface noise | Lightly Worn Type I · more hiss and pitch movement |
| Worn & Warped LP · repeating scratch and stronger pitch variation | Worn Lo-Fi Tape · reduced treble and frequent dropouts |
| Audiophile | Metal Type IV |
| Warm | Studio |
| Vintage | Walkman |

**Lo-Fi: Focus (muffled)** is background sound for work. It removes most of the treble, holds drum hits close to the music's average level and adds a quiet crackle, so even drum and bass stays in the background. Lower **Effect mix** for a clearer sound, or lower **Warmth** for less bass. Speech is muffled too.

**Reel-to-Reel** adds smooth tape compression, a broad bass lift and slow pitch drift. For a subtle starting point, choose **Vinyl: Warm**, set **Effect mix** to 50% and reduce **Surface noise** and **Crackle** to taste.

Vinyl processing narrows the stereo image at low frequencies while keeping more of the centered bass. Tape presets use a low-frequency boost, hiss and speed variation. These are listening profiles. Tape type alone does not determine wear. See [the model and measured responses](ANALOG_MODEL.md) for filter settings and physical limitations.

### Adjust and save a sound

- **Effect mix** blends the preset into a delay-aligned dry signal. **Warmth** adjusts the low end by up to 6 dB in either direction. **Saturation** adjusts coloration. **Match saturation level** compensates for gain changes in the saturation stage.
- Adjust **Surface noise** separately from **Crackle** on vinyl. Tape profiles have **Tape hiss** and, where modeled, **Dropouts**. **Wow / flutter** changes the pitch movement. Vinyl, tape and reel noise continues during pauses, as on real media. Enable **Mute noise and crackle in silence** to fade it out instead. **Lo-Fi: Focus** has this on by default.
- **Stereo width** runs from mono through normal (100%) to wide (150%). **Output trim** adjusts the outgoing signal from -12 to +3 dB. Width, trim and peak protection still apply at zero effect mix. **Protect peaks** is on by default.
- **Compare dry** temporarily switches to Clean Protected. **Return to mix** brings back your settings. Allow for the Sonos playback delay. Double-click a slider for its factory value. **Reset** reloads the selected profile.
- Use **Save as** before moving to another preset to keep your edits. Saved sounds appear at the end of the selector. **Delete** removes only the selected user preset.

### Reading the meters

The bars show sample peaks in dBFS for left and right. The white marks show RMS with 300 ms smoothing. **True Peak** holds the largest estimated peak across both channels in dBTP. Click the meter to reset. **OVER** indicates an estimated intersample overshoot and **CLIP** indicates samples outside the encoding range. Lower Output trim or the source level and check again. The meter measures PCM before encoding, so it cannot show MP3 decoding peaks, speaker processing or room volume.

### Move 2 and Auto Trueplay

Select the room to see the physical speaker's battery percentage and power source when reported. The app refreshes about every 30 seconds. A dash means no reading. A dock or USB connection alone does not confirm active charging.

The Trueplay indicator reflects the general calibration state when available. To check **Auto Trueplay**, enable the microphone on your Move 2 and open the Sonos mobile app. Go to **Settings**, choose the speaker under **Your System**, then open **Sound > Trueplay**. The desktop **Auto Trueplay guide** opens instructions and a link to [Sonos support](https://support.sonos.com/en/article/automatic-trueplay-tm).

## Rollback, removal and manual setup

Close the app. Run `install.bat rollback` to return to the previous managed version, or `install.bat uninstall` to remove the installation after confirmation. A portable copy is outside the rollback history. If the download is gone, choose one of these PowerShell commands:

```powershell
py -3 "$env:LOCALAPPDATA\Programs\SonosStreamFixed160\setup_windows.py" rollback
py -3 "$env:LOCALAPPDATA\Programs\SonosStreamFixed160\setup_windows.py" uninstall
```

Reload the extension and video tabs after rollback. Remove the extension separately after uninstall. Windows keeps your preferences and system Python.

To run directly from the source folder with Python 3.10+:

```powershell
py -3 -m pip install -r requirements.txt
py -3 sonos_stream.pyw
```

Use `python` in place of `py -3` if needed. `check_rates.py` lists native loopback mix rates. `measure_latency.bat` runs a diagnostic measurement through the running app without changing the saved delay.

## CLI usage and tests

Launch the desktop app with sound mode and format preselected:
```powershell
py -3 sonos_stream.pyw --format flac --preset pure
py -3 sonos_stream.pyw --format wav --preset vinyl_classic --seed 42
```

Process a standalone WAV file offline with any preset:
```powershell
py -3 analog_presets.py input.wav output.wav --preset cassette_type1 --seed 42
```

Run the test suite:
```powershell
py -3 -m pip install pytest
py -3 -m pytest tests -v -p no:cacheprovider
```

---

Run the video sync test with Node.js using `node tests/video_sync.mjs`. It simulates Chrome APIs. Checking real speaker timing still requires a Sonos and a microphone.

## License

MIT License — see [LICENSE](LICENSE).
