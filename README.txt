SONOS STREAM 1.5 | WINDOWS QUICK START

1. Extract the ZIP, close the app and run install.bat. If setup installs
   Python first, run install.bat again. Launch from the desktop shortcut.
2. Keep the PC and Sonos on the same network. Select System audio, the
   room and WAV, then press Play. FLAC and MP3 are also available.
3. For optional video sync, open chrome://extensions in Developer mode.
   Remove the old portable extension when migrating. Load unpacked from
   %LOCALAPPDATA%\Programs\SonosStream\chrome-extension
   Manual installs use the chrome-extension folder in the source tree.
4. Once Sonos is receiving the stream, pause other audio, place the default
   microphone near the speaker and select Measure delay on PC. Expect three tones.
   Cancel on PC. Chrome shows status only. Adjust by 50 ms or use Undo measurement.
   Settings are saved separately for each room and format.
5. Press Stop to return to normal video. If needed, refresh the video tab.

UPDATES AND RECOVERY
Run install.bat from the new download with the app closed. Reload the
extension in Chrome, check for version 1.5 and refresh open video tabs.
Managed installs run from %LOCALAPPDATA%\Programs\SonosStream.
After switching the shortcut and extension, you can move the download.
Portable installs still depend on the source folder.

install.bat rollback   Restore the previous managed installation.
install.bat uninstall  Remove the app after confirmation. Settings remain.
Remove the unpacked extension separately in Chrome.

See README.md for calibration, troubleshooting, manual setup and commands.
See ANALOG_MODEL.md for the six vinyl and cassette profiles.
https://github.com/ggregy8888-ai/SonosStream
