# Sonos Stream 1.5

Play Windows audio on a Sonos room or stereo pair over Wi-Fi. Pick **System audio**, choose your room and press **Play**. Start with **16-bit WAV** for video. You can also stream **24-bit FLAC** or **320 kbps MP3**, or select a microphone or line input.

[Download ZIP](https://github.com/ggregy8888-ai/SonosStream/archive/refs/heads/main.zip) · [Install or update](#installation) · [Sync Chrome video](#sync-chrome-video) · [Analog presets](#analog-presets)

**Watching YouTube?** Sonos buffers audio, so the picture can arrive first. The optional Chrome extension holds back the picture to match your room. It leaves Windows audio alone. This is useful for watching video, but the speaker delay still matters for games and live monitoring.

**Already using 1.5?** This fix keeps the same version number. After updating the files, click **Reload** in `chrome://extensions` and refresh your video tabs. The updated popup shows status only. Use **Measure delay** in the Windows app.

## What's changed since the first build

| Version | Changes |
| --- | --- |
| [First build](https://github.com/ggregy8888-ai/SonosStream/commit/4e23210) | Windows audio streaming, browser video delay and six vinyl and cassette presets were already available. |
| [1.2](https://github.com/ggregy8888-ai/SonosStream/commit/9547f99) | Improved group coordinator handling, format changes and buffer resets. Restricted audio requests to the selected speaker and coordinator. Updated desktop controls and documented the analog model. |
| [1.4](https://github.com/ggregy8888-ai/SonosStream/commit/fa2a282) | Added microphone calibration from Chrome, refined preset descriptions and improved drift control, video buffering and playback handoff when another source takes over. |
| [1.5](https://github.com/ggregy8888-ai/SonosStream/commit/b431f3a) | Separate measurements and manual adjustments for each room and format. Measure, cancel or undo in the desktop app. The Chrome popup is read-only. Added compact controls, diagnostics and a Windows installer with rollback. |

**Latest 1.5 fix:** Changing a nonzero delay used to clear the video buffer on every adjustment. Chrome now keeps the queued frames. Increasing the delay can briefly hold the picture while the buffer fills. Decreasing it skips ahead. Set the delay to zero to return to the original picture.

Version numbers follow the bundled extension. The first public commit includes extension 1.1.

## Installation

1. Extract the ZIP, close Sonos Stream and run **`install.bat`**. It uses Python 3.10+ or tries to install Python 3.12 via winget. If prompted, run setup again after Python finishes installing.
2. Press **1** to launch **Sonos Stream** or **2** to locate the desktop shortcut. You can also launch it from the Start menu. The PC and speaker need to be on the same local network. If Windows Firewall prompts, allow Python on your trusted private network.
3. Choose the **System audio** device your applications use, a Sonos room and **WAV**. Press **Play**. For audio alone, setup is complete.

**Updating from a portable copy?** Run `install.bat` once to move to a managed installation under `%LOCALAPPDATA%\Programs\SonosStream`. The shortcut now points there. If you use Chrome, switch the extension to the installed folder below before moving or deleting the download. Keeping the portable setup is also possible. Its shortcut depends on the original folder.

**Running setup again** checks the existing installation and refreshes both shortcuts. If the files match and verification passes, setup skips package installation and keeps your rollback version. To force a rebuild, close the app and run `install.bat repair` from the extracted download. Check `%LOCALAPPDATA%\Programs\SonosStream\setup.log` for installer errors.

**Future updates:** Close the app and run `install.bat` from the new download. Setup keeps one previous managed installation. User settings stay under `%APPDATA%\SonosStream`. The app backs up older settings before migrating them and saves changes via a temporary file.

## Sync Chrome video

1. Open `chrome://extensions`, enable **Developer mode** and choose **Load unpacked**. When migrating, remove the old unpacked copy first. Select this folder for managed installations:

   ```text
   %LOCALAPPDATA%\Programs\SonosStream\chrome-extension
   ```

   For manual installs, choose `chrome-extension` inside your project folder. On later updates, click **Reload** on the extension card, check for **1.5** and refresh open video tabs.
2. Start **System audio** playback to Sonos. Pause other audio, place the Windows default microphone near the speaker and select **Measure delay** in the Windows app. Expect three short tones over about 20 seconds. The desktop app uses the microphone for this measurement and keeps the recording in memory. Use **Cancel** in the desktop app to stop the measurement.
3. A successful measurement turns on sync for the selected room and format. A weak, inconsistent or out-of-range result leaves the previous delay in place. If lips move before you hear the words, increase the delay. If the voice comes first, decrease it.
4. For example, **1,240 ms measured + 50 ms adjustment = 1,290 ms applied**. **Undo measurement** restores the previous setting until the next edit. Open **Advanced & diagnostics** for the full slider, automatic buffer reset and a diagnostic report you can copy.

The popup shows the desktop connection, room, format, video sync and extension version. Video delay appears only while the active tab is drawing delayed frames. The desktop app checks for recent audio delivery to the current receiver. This is a network check. Only an acoustic test can tell you when sound reaches your seat.

### If playback looks wrong

- **Back on PC speakers?** Press **Stop** or close the desktop app. The extension releases its delayed picture when it detects the stop or loses contact. Refresh an old video tab if it still shows delayed frames after an extension update.
- **Video looks softer?** The extension limits estimated frame storage to 128 MiB per page frame. Longer delays and higher frame rates can reduce resolution. The popup reports the drawn frame size.
- **Netflix or other protected video?** Video sync requires access to the frames. The extension skips encrypted players, so Netflix video sync is unsupported.
- **Drift after a long session?** Try **Reset buffer**. It briefly reopens the stream. Recheck the delay after changing rooms or formats. Network conditions and device buffering affect the result.
- **Audio works but sync is unavailable?** The extension talks to a local control API on `127.0.0.1`, ports 8765 through 8768. If all four are busy, audio can continue without video sync.

## Analog presets

Choose **None** for clean playback. All six effects are generated in software without recorded noise loops.

| Vinyl | Cassette |
| --- | --- |
| Mint LP · light surface noise | Fresh Type II · low hiss, no dropouts |
| Classic · lightly used LP with more surface noise | Lightly Worn Type I · more hiss and pitch movement |
| Worn & Warped LP · repeating scratch and stronger pitch variation | Worn Lo-Fi Tape · reduced treble and frequent dropouts |

Vinyl processing narrows the stereo image at low frequencies while keeping more of the centered bass. Tape presets use a low-frequency boost, hiss and speed variation. These are listening profiles. Tape type alone does not determine wear. See [the model and measured responses](ANALOG_MODEL.md) for filter settings and physical limitations.

## Rollback, removal and manual setup

Close the app. Run `install.bat rollback` to return to the previous managed version, or `install.bat uninstall` to remove the installation after confirmation. A portable copy is outside the rollback history. If the download is gone, choose one of these PowerShell commands:

```powershell
py -3 "$env:LOCALAPPDATA\Programs\SonosStream\setup_windows.py" rollback
py -3 "$env:LOCALAPPDATA\Programs\SonosStream\setup_windows.py" uninstall
```

Reload the extension and video tabs after rollback. Remove the extension separately after uninstall. Windows keeps your preferences and system Python.

To run directly from the source folder with Python 3.10+:

```powershell
py -3 -m pip install -r requirements.txt
py -3 sonos_stream.pyw
```

Use `python` in place of `py -3` if needed. `check_rates.py` lists native loopback mix rates. `measure_latency.bat` runs a diagnostic measurement through the running app without changing the saved delay.

## CLI usage and tests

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

Run the video sync test with Node.js using `node tests/video_sync.mjs`. It simulates Chrome APIs. Checking real speaker timing still requires a Sonos and a microphone.

## License

MIT License — see [LICENSE](LICENSE).
