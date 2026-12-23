SONOS STREAM FIXED 1.6.1 | WINDOWS QUICK START

1. Close the older player. Run Start.bat in this folder for portable use.
   It uses your existing Python 3.10+ and audio packages. Leave the console
   open until you quit the app. No installation or update is performed.
   For an optional separate managed install, run install.bat and choose 1.
2. Select System audio, the correct Sonos room and WAV (video) or FLAC
   (24-bit music). Select Pure Digital in Sound Studio for no limiter,
   no vinyl/tape effects and no FLAC dither. Press Play.
   Clean Protected is the default. MP3 always uses lossy compression.
3. If FLAC stalls on silent passages, try WAV or select Clean Protected
   and check FLAC silence protection under Advanced & diagnostics.
4. For video, disable the older extension at chrome://extensions, turn on
   Developer mode, choose Load unpacked and select chrome-extension here.
   For the managed installation choose
   %LOCALAPPDATA%\Programs\SonosStreamFixed160\chrome-extension
   Confirm 1.6.1 and refresh your video tabs.
5. With system audio playing to Sonos, pause other audio, put the Windows
   microphone near the speaker and select Measure delay. Expect three
   test tones over about 20 seconds. Fine sync offers 5 and 10 ms steps.
6. Stop releases the selected stream. If you have started a different
   source on Sonos, Stop and then Play explicitly to take control again.

7. Pick Vinyl: Warm, Cassette: Studio or Reel-to-Reel to try the controls.
   Compare dry switches to Clean Protected. Return to mix restores the sound.
   Save as stores your own profile. Double-click a slider for its default.
8. The meter shows the signal sent to the encoder. Click to reset True Peak.
   If OVER or CLIP appears, lower Output trim or the source level.
9. Select your Move 2 to read battery level and general Trueplay status.
   A dash means no reading. Use Auto Trueplay guide for the phone settings.

Settings and logs: %APPDATA%\SonosStreamFixed160
Portable and managed 1.6.1 share this new profile. Older builds are separate.
For recovery, testing and known limits, read README-FIXED.md.
