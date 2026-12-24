<p align="center"><img src="assets/PicLock_256.png" width="128" alt="PicLock icon"></p>

# PicLock

**Video sync for Pro Tools.** PicLock is an external video player for Windows
that follows Pro Tools (12.5 and newer) over MIDI Time Code. Pro Tools plays the
audio; PicLock keeps the picture locked to it in VLC.

- Play / stop follow the Pro Tools transport.
- Clicking or scrubbing in the timeline moves the picture to the exact frame (via MMC).
- Small drift during playback is corrected by tiny speed changes; big jumps re-seek.
- 23.976 / 24 / 25 / 29.97 NDF / 29.97 DF / 30 fps.
- **Follow loops** (off until you tick it): the picture loops when Pro Tools loop playback does.
- Finds the session open in Pro Tools and loads its video from the session's `Video Files` folder.
- Makes its own MIDI port, **PicLock MTC**, on Windows 11 with Windows MIDI Services, so no loopMIDI is needed.
- **Convert video…** turns any video into a Pro Tools-ready file: 1920×1080 DNxHD (36 at 23.976/24/25 fps,
  45/75/90 at higher rates), 16-bit 48 kHz PCM, .mov. A pop-up lets you keep the frame rate or change it, and
  stamp a start timecode (and burn it into the picture). It saves next to the session's `Video Files` and
  loads the result. Uses ffmpeg: Shutter Encoder's if installed, otherwise PicLock offers to download it.
- When PicLock opens (or first finds your session), it looks once at the newest video in the session's
  `Video Files` folder (or, with Pro Tools closed, the folder the last video came from), subfolders included. If it's
  an MP4 that has no converted copy yet, it's converted without asking. A .mov is left alone. Videos you copy in
  later are not loaded or converted. The bottom line says what it did or why it didn't; if no folder was found,
  click that line to choose one. Details are in `%APPDATA%\PicLock\log.txt`.
- **Several videos in one session:** drag them onto PicLock (or use **Add video…**). MP4s are converted first.
  With **Follow timecode** ticked, PicLock shows the video with the latest start at or before Pro Tools' position,
  so give each video its own start timecode. Click a video to stay on it. The list is remembered per session, and
  such a session opens from its list instead of the newest file. **Remove** takes a video off the list only.
- Reads the start timecode stored in a .mov and sets *Video starts at TC* by itself.
- Updates itself: when a new release is published here, PicLock offers it on its next start;
  **Check for updates** (bottom right of the main window) checks any time.

## Download

Get **PicLock.exe** from the [latest release](https://github.com/naumovskimm-stack/PicLock/releases/latest).
It's a single file; put it anywhere and run it. Windows SmartScreen may warn about
a new unsigned app: choose **More info > Run anyway**.

## Install (once)

1. **VLC 3.x, 64-bit** from [videolan.org](https://www.videolan.org) (the 32-bit VLC will not work).
2. **A MIDI port for the timecode**, one of:
   - **PicLock's own port** (Windows 11 25H2 or newer, recommended): install Microsoft's
     *Windows MIDI Services Transports* package from
     [github.com/microsoft/MIDI/releases](https://github.com/microsoft/MIDI/releases)
     (`Windows.MIDI.Services.Transports...-x64.exe`). PicLock then creates "PicLock MTC"
     every time it starts and removes it when it closes. Start PicLock **before** Pro Tools,
     which only looks for MIDI ports when it starts.
   - **loopMIDI** (any Windows) from
     [tobias-erichsen.de](https://www.tobias-erichsen.de/software/loopmidi.html): create a port
     with "+", and tick "Autostart loopMIDI" in its tray menu.

## Pro Tools setup (once)

1. **Setup > Peripherals > Synchronization:** MTC Generator Port = **PicLock MTC** (or your loopMIDI port).
2. **Setup > MIDI > MIDI Input Devices:** **untick** that port, so Pro Tools doesn't receive its own timecode.
3. **Window > Transport:** show the Synchronization buttons and turn on **GEN MTC**.
4. **Setup > Session:** check the timecode rate and session start.
5. So the picture follows clicks and scrubbing while stopped:
   **Setup > Peripherals > Machine Control > MIDI Machine Control:** enable, send to the same port
   (leave MMC Remote off), and in **Preferences > Synchronization** turn on
   *Machine Follows Edit Insertion/Scrub*.
6. Keep Pro Tools **offline** (the clock button must not be blue; Ctrl+J), or play flashes and never starts.

## Follow loops (optional, once)

In loop playback Pro Tools jumps back, but the timecode it sends keeps counting, so the picture runs on. With
**Follow loops** ticked, PicLock also reads Pro Tools' main counter, by posing as a HUI mixing controller.
It only answers Pro Tools' "are you there?"; it never presses a button or moves a fader. It needs PicLock's own
MIDI ports (Windows MIDI Services), or two loopMIDI ports named **PicLock HUI Out** and **PicLock HUI In**.

1. Tick **Follow loops** in PicLock, then restart Pro Tools.
2. **Setup > Peripherals > MIDI Controllers:** Type **HUI**, Receive From **PicLock HUI In**,
   Send To **PicLock HUI Out**.
3. Keep Pro Tools' main counter on **Timecode**.

The bottom line says why when loops aren't being followed. The first jump back shows a moment late, and loops
shorter than about 0.3 s aren't followed.

**Remove it:** untick **Follow loops** and set that row in MIDI Controllers back to none. Until you restart PicLock it still answers Pro Tools,
but ignores the counter. While PicLock is closed,
Pro Tools may say it can't communicate with the HUI; that is harmless.

## Using it

1. Start PicLock, then Pro Tools.
2. MTC input: **PicLock MTC** (or your loopMIDI port), picked automatically.
3. The video of the open session loads by itself; or click **Open video…**.
4. **Video starts at TC:** the session timecode of the video's first frame (for example 01:00:00:00),
   or park Pro Tools on the first frame and click **Use current PT position**. Saved per video.
5. **Video screen**, **Fullscreen** (F11) and the right-click menu on the picture choose where and how big
   the picture is. The video window remembers its position and size.
6. **Picture offset:** calibrate lip-sync once with a 2-pop or clap; + means the picture shows earlier.

Best files for frame-accurate scrubbing: ProRes Proxy/LT, DNxHD/DNxHR LB or MJPEG (every frame is a keyframe).
H.264 plays fine but seeks more slowly.

Settings and `log.txt` are in `%APPDATA%\PicLock\`.

## Troubleshooting

- **"no MTC" while Pro Tools plays:** GEN MTC on, MTC Generator Port = the same port PicLock uses (press Refresh).
- **"PicLock MTC" isn't in Pro Tools:** start PicLock first, then restart Pro Tools. If PicLock doesn't list it
  either, the Windows MIDI Services Transports package isn't installed (or Windows is older than 11 25H2);
  `log.txt` says why ("MIDI port: ...").
- **Play flashes and won't start:** Pro Tools is online (Ctrl+J).
- **Picture stuck on the first frame (BEFORE START):** check *Video starts at TC*.
- **"VLC (64-bit) was not found":** install 64-bit VLC.

## Building from source

Double-click `build_exe.bat`. It downloads [uv](https://docs.astral.sh/uv/) if needed and builds
`PicLock.exe` with PyInstaller (Python 3.12, python-vlc, python-rtmidi, Pillow). No Python install needed.

| File | What it is |
| --- | --- |
| `piclock.py` | the app: windows, VLC, MIDI |
| `piclock_core.py` | timecode, MTC/MMC decoding, sync engine |
| `piclock_glass.py` | the liquid-glass look (drawn with Pillow) |
| `piclock_splash.py` | the splash window; artwork in `splash_*.bin` (`make_splash.py` redraws it) |
| `piclock_pt.py` | finds the video of the open Pro Tools session |
| `piclock_vport.py` | creates PicLock's MIDI ports (Windows MIDI Services) |
| `piclock_hui.py` | Follow loops: reads Pro Tools' counter as a HUI controller |
| `piclock_convert.py` | Convert video (ffmpeg) and reading a .mov's start timecode |
| `piclock_update.py` | update check and install from this repository's releases |
| `Windows.Devices.Midi2.dll` | Microsoft's Windows MIDI Services API (MIT) - see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) |
| `PicLock.spec` | PyInstaller build settings |

## Releasing an update

1. Raise `VERSION` in `piclock.py` (for example `1.2`) and build.
2. Publish a GitHub release tagged `v1.2` with `PicLock.exe` attached; the release notes are what users see.
3. Installed copies check the latest release when they start (or on **Check for updates**) and offer **Update**: it downloads the exe,
   verifies its SHA-256 against the release, swaps it in and restarts PicLock.
