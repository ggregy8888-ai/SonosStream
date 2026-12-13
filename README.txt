SONOS STREAM 1.5 | WINDOWS QUICK START

1. Extract the ZIP, close the app and run install.bat. If setup installs
   Python first, run install.bat again. Press 1 to launch or 2 to find
   the desktop shortcut. Sonos Stream is also in the Start menu.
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
   Changing the delay keeps buffered frames. The picture may briefly hold
   when you increase the delay or skip ahead when you decrease it.
   Netflix and other DRM-protected video are unsupported for video sync.
5. Press Stop to return to normal video. If needed, refresh the video tab.

UPDATES AND RECOVERY
This slider fix keeps version 1.5. Reload Chrome's extension even if you
already see 1.5 after updating the files.
Run install.bat from the new download with the app closed. Reload the
extension in Chrome, check for version 1.5 and refresh open video tabs.
Managed installs run from %LOCALAPPDATA%\Programs\SonosStream.
After switching the shortcut and extension, you can move the download.
Portable installs still depend on the source folder.

Run setup again to refresh shortcuts without reinstalling a healthy,
unchanged copy. Setup errors are logged in the installed folder (setup.log).
install.bat repair     Rebuild from the extracted download.
install.bat rollback   Restore the previous managed installation.
install.bat uninstall  Remove the app after confirmation. Settings remain.
Remove the unpacked extension separately in Chrome.

See README.md for calibration, troubleshooting, manual setup and commands.
See ANALOG_MODEL.md for the six vinyl and cassette profiles.
https://github.com/ggregy8888-ai/SonosStream
