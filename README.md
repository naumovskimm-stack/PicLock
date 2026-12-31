<p align="center"><img src="assets/PicLock_256.png" width="128" alt="PicLock icon"></p>

# PicLock

**Video sync for Pro Tools.** PicLock is an external video player for Windows
that follows Pro Tools (12.5 and newer) over MIDI Time Code. Pro Tools plays the
audio; PicLock keeps the picture locked to it.

- Play / stop follow the Pro Tools transport.
- Clicking or scrubbing in the timeline moves the picture to the exact frame (via MMC).
- Small drift during playback is corrected by tiny speed changes; big jumps re-seek.
- 23.976 / 24 / 25 / 29.97 NDF / 29.97 DF / 30 fps.
- The picture loops when Pro Tools loop playback does.
- Finds the session open in Pro Tools and loads its video from the session's `Video Files` folder.
- Makes its own MIDI port, **PicLock MTC**, on Windows 11 with Windows MIDI Services, so no loopMIDI is needed.
- **PicLock's own player**: DNxHD .mov videos play without VLC; other files still play in VLC, and the window
  says why.
- **Convert video…** turns any video into a Pro Tools-ready file: 1920×1080 DNxHD (36 at 23.976/24/25 fps,
  45/75/90 at higher rates), 16-bit 48 kHz PCM, .mov. A pop-up lets you keep the frame rate or change it, and
  stamp a start timecode (and burn it into the picture). It saves next to the session's `Video Files` and
  loads the result. Uses ffmpeg: Shutter Encoder's if installed, otherwise PicLock offers to download it.
- When PicLock opens (or first finds your session), it looks once at the newest video in the session's
  `Video Files` folder (or, with Pro Tools closed, the folder the last video came from), subfolders included. If it's
  an MP4 that has no converted copy yet, it's converted without asking. A .mov is left alone. Videos you copy in
  later are not loaded or converted. The bottom line says what it did or why it didn't; if no folder was found,
  click that line to choose one. Details are in `%APPDATA%\PicLock\log.txt`.
- **Several videos in one session:** drag them onto PicLock (or use **Add video…**). Anything but a .mov is converted to DNxHD first, by itself.
  PicLock always shows the video with the latest start at or before Pro Tools' position, so give each video its
  own start timecode. Click a video to look at it; it stays until the timecode moves to another video. The list is remembered per session, and
  such a session opens from its list instead of the newest file. **Remove** takes a video off the list only.
- Reads the start timecode stored in a .mov and sets *Video starts at TC* by itself.
- Updates itself: when a new release is published here, PicLock offers it on its next start;
  **Check for updates** (bottom right of the main window) checks any time.

## Download

Get **PicLock.exe** from the [latest release](https://github.com/naumovskimm-stack/PicLock/releases/latest).
It's a single file; put it anywhere and run it. Windows SmartScreen may warn about
a new unsigned app: choose **More info > Run anyway**.

## Setup (once)

Pick your Windows:

- **[Windows 11](#windows-11)** 25H2 or newer: PicLock makes its own MIDI ports.
- **[Windows 10](#windows-10)** (and older Windows 11): you make the MIDI ports in loopMIDI.

The [latest release](https://github.com/naumovskimm-stack/PicLock/releases/latest) has a setup file for each:
`PicLock-Setup-...-Windows11.exe` and `PicLock-Setup-...-Windows10.exe`. (`PicLock.exe` on its own also still works.)

Both need **VLC 3.x, 64-bit** from [videolan.org](https://www.videolan.org) (the 32-bit VLC will not work).

## Windows 11

**Install**

1. Install VLC (64-bit).
2. Install Microsoft's *Windows MIDI Services Transports* package
   (`Windows.MIDI.Services.Transports...-x64.exe`) from
   [github.com/microsoft/MIDI/releases](https://github.com/microsoft/MIDI/releases).
3. Start PicLock **before** Pro Tools. It creates **PicLock MTC**, **PicLock HUI In** and **PicLock HUI Out**,
   and Pro Tools only looks for MIDI ports when it starts.

**Set up Pro Tools**

1. **Setup > Peripherals > Synchronization:** MTC Generator Port = **PicLock MTC**.
2. **Setup > MIDI > MIDI Input Devices:** **untick** PicLock MTC, so Pro Tools doesn't receive its own timecode.
3. **Setup > Peripherals > Machine Control > MIDI Machine Control:** enable, send to **PicLock MTC**
   (leave MMC Remote off).
4. **Preferences > Synchronization:** turn on *Machine Follows Edit Insertion/Scrub*.
5. **Setup > Peripherals > MIDI Controllers** (for loop playback): Type **HUI**,
   Receive From **PicLock HUI In**, Send To **PicLock HUI Out**.
6. **Window > Transport:** show the Synchronization buttons and turn on **GEN MTC**.
7. **Setup > Session:** check the timecode rate and session start.
8. Keep the main counter on **Timecode**, and Pro Tools **offline** (the clock button must not be blue; Ctrl+J).

## Windows 10

**Install**

1. Install VLC (64-bit).
2. Install **loopMIDI** from
   [tobias-erichsen.de](https://www.tobias-erichsen.de/software/loopmidi.html).
3. In loopMIDI, create three ports: type each name in **New port-name** and click **+**.
   - `loopMIDI Port` (may already be there), for the timecode
   - `PicLock HUI In`, for loop playback
   - `PicLock HUI Out`, for loop playback

   Type the two HUI names exactly like that; PicLock looks for exactly these names. The two HUI ports
   carry the loop counter, not timecode: Pro Tools sends the timecode to `loopMIDI Port`, and PicLock
   picks that port by itself. A port name saved from an earlier loopMIDI setup (for example
   `loopMIDI Port 33`) is only a leftover: when that port is gone, PicLock falls back to `loopMIDI Port`.
4. In loopMIDI's tray menu, tick **Autostart loopMIDI**.
5. Start PicLock, then Pro Tools. If Pro Tools was already open, restart it so it sees the new ports.

**Set up Pro Tools**

1. **Setup > Peripherals > Synchronization:** MTC Generator Port = **loopMIDI Port**.
2. **Setup > MIDI > MIDI Input Devices:** **untick** loopMIDI Port, so Pro Tools doesn't receive its own timecode.
3. **Setup > Peripherals > Machine Control > MIDI Machine Control:** enable, send to **loopMIDI Port**
   (leave MMC Remote off).
4. **Preferences > Synchronization:** turn on *Machine Follows Edit Insertion/Scrub*.
5. **Setup > Peripherals > MIDI Controllers** (for loop playback): Type **HUI**,
   Receive From **PicLock HUI In**, Send To **PicLock HUI Out**.
6. **Window > Transport:** show the Synchronization buttons and turn on **GEN MTC**.
7. **Setup > Session:** check the timecode rate and session start.
8. Keep the main counter on **Timecode**, and Pro Tools **offline** (the clock button must not be blue; Ctrl+J).

## Loop playback

In loop playback Pro Tools jumps back, but the timecode it sends keeps counting. So that the picture loops too,
PicLock also reads Pro Tools' main counter — the HUI counter over the `PicLock HUI In` / `PicLock HUI Out`
ports, not the MTC, which stays the playback clock — by posing as a HUI mixing controller. It only answers
Pro Tools' "are you there?"; it never presses a button or moves a fader.

The bottom line says why when loops aren't being followed. *"add a HUI in Pro Tools"* means Pro Tools is not
pinging the HUI: check **Setup > Peripherals > MIDI Controllers** (Type HUI, Receive From **PicLock HUI In**,
Send To **PicLock HUI Out**) and **GEN MTC**, then restart Pro Tools so the session picks the controller up.

On Windows 10, the log line *"MIDI port: unavailable - Windows MIDI Services isn't running"* is normal: that
is about PicLock's own MTC port, which Windows 10 cannot create, and loopMIDI replaces it. A *Loops* line
saying *"Windows MIDI Services isn't running"* (bottom line: *"not working: ..."*) instead means loopMIDI
isn't running or the two HUI ports are missing there.

The first jump back shows a moment late, and loops shorter than about 0.3 s aren't followed. While PicLock is
closed, Pro Tools may say it can't communicate with the HUI; that is harmless.

**Open PicLock after Pro Tools (Windows 11):** leave the start-up box ticked in the setup file. At each login
PicLock then sets up its MIDI ports without showing anything, and quits. Without the setup file, make a shortcut
to `PicLock.exe` in the Startup folder (Win+R, `shell:startup`) and add ` --ports-only` to the end of its Target.

## iZotope RX

Send a clip from Pro Tools with **RX Connect**, play it in the RX Audio Editor, and PicLock shows the matching
picture. Click, play or loop in RX and the picture follows; as soon as Pro Tools plays or moves, PicLock follows
Pro Tools again. PicLock only reads RX (its clock, Play button and the sent file's time stamp). It never clicks
or changes anything in it.

**Handles:** you don't enter them. When a clip arrives, PicLock reads the Handle length from Pro Tools'
AudioSuite window with one picture of that window, kept in memory only. Leave the window open and not
minimised (other windows may cover it). If it can't be read, the bottom line says so.

There is nothing to switch on or set up in PicLock.

- If PicLock can't follow RX, the bottom line says why.
- Set RX's time format to **h:m:s.ms**, counted from the start of the file.
- **Send one clip at a time.** A file you open in RX yourself has no place in the session, so it isn't followed.
- With 29.97 video and *Timecode rate* on Auto, press Play in Pro Tools once first: until then PicLock can't tell
  drop from non-drop, and it doesn't follow RX.
- If you delete, insert or stretch time in RX, the picture after that point is off until you send the clip again.
  PicLock can't see such an edit.
- If there is less audio before the selection than the Handle length, the picture may be off for that clip.
- *Picture offset* applies to Pro Tools only. RX Monitor and ASIO add their own delay, which PicLock doesn't correct.
- Not tried yet: Reference mode, a second RX Connect tab, ASIO, RX Monitor, and frame rates other than 25.

## Using it

1. Start PicLock, then Pro Tools.
2. MTC input: **PicLock MTC** (or your loopMIDI port), picked automatically.
3. The video of the open session loads by itself; or click **Open video…**.
4. **Video starts at TC:** the session timecode of the video's first frame (for example 01:00:00:00),
   or park Pro Tools on the first frame and click **Use current PT position**. Saved per video.
5. **Video screen**, **Fullscreen** (F11), a double-click on the picture and the right-click menu on the picture choose where and how big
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
| `piclock_hui.py` | loop playback: reads Pro Tools' counter as a HUI controller |
| `piclock_rx.py` | follows a clip playing in iZotope RX |
| `piclock_convert.py` | Convert video (ffmpeg) and reading a .mov's start timecode |
| `piclock_update.py` | update check and install from this repository's releases |
| `Windows.Devices.Midi2.dll` | Microsoft's Windows MIDI Services API (MIT) - see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) |
| `PicLock.spec` | PyInstaller build settings |

## Releasing an update

1. Raise `VERSION` in `piclock.py` (for example `1.2`), run `make_splash.py` and build.
   While PicLock contains FFmpeg (`vendor/`), every release also needs `PicLock.exe.sha256` and notes that say it
   uses FFmpeg under LGPL 2.1 and link to `THIRD_PARTY_NOTICES.md` and the `ffmpeg-sources` release (update that one
   when the FFmpeg or PyAV build changes).
2. Build both setup files (see the top of `installer/PicLock.iss`), then publish a GitHub release tagged `v1.2` with
   `PicLock.exe` (the **Update** button needs it) and the setup files attached; the release notes are what users see.
3. Installed copies check the latest release when they start (or on **Check for updates**) and offer **Update**: it downloads the exe,
   verifies its SHA-256 against the release, swaps it in and restarts PicLock.

## Checks

Scripts in `checks/`: `check_rx.py` (RX following, no RX or Pro Tools needed), `check_settings.py` (an older
install's settings are kept) and `check_rx_live.py <video.mov> <out folder>` (against a running RX).
