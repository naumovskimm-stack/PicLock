# Third-party notices

## Windows.Devices.Midi2.dll

`Windows.Devices.Midi2.dll` is Microsoft's Windows MIDI Services API, taken
unchanged from the [Windows.Devices.Midi2](https://www.nuget.org/packages/Windows.Devices.Midi2)
NuGet package (version 0.99.107-preview.15). It is bundled into PicLock.exe and
used to create the "PicLock MTC" MIDI port.

    MIT License

    Copyright (c) Microsoft Corporation.

    Permission is hereby granted, free of charge, to any person obtaining a copy
    of this software and associated documentation files (the "Software"), to deal
    in the Software without restriction, including without limitation the rights
    to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
    copies of the Software, and to permit persons to whom the Software is
    furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in all
    copies or substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
    IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
    FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
    AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
    LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
    SOFTWARE.

## ffmpeg (not bundled)

Convert video runs ffmpeg as a separate program. PicLock does not include it: it uses one already
installed (for example Shutter Encoder's), or downloads the LGPL build from
https://github.com/FFmpeg-Builds/FFmpeg-Builds into `%LOCALAPPDATA%\PicLock\ffmpeg` when you agree to it.
FFmpeg is licensed under the LGPL v2.1 or later: https://ffmpeg.org/legal.html

## Python packages bundled into PicLock.exe

- [python-vlc](https://pypi.org/project/python-vlc/) (LGPL-2.1+) - VLC bindings; VLC itself is not bundled.
- [python-rtmidi](https://pypi.org/project/python-rtmidi/) (MIT) - MIDI input.
- [tkinterdnd2](https://pypi.org/project/tkinterdnd2/) (MIT) with [tkdnd](https://github.com/petasis/tkdnd)
  (BSD-style) - drag and drop.
- [Pillow](https://pypi.org/project/pillow/) (MIT-CMU) - draws the glass look.
- Python and Tcl/Tk (PSF / BSD-style licences), packed with [PyInstaller](https://pyinstaller.org).

## PyAV (test builds only, licence not settled)

`av` draws the stopped picture. PyAV is BSD-3-Clause, but its Windows files hold FFmpeg libraries that include
x264 and x265, normally GPL. Settle this before a release.
