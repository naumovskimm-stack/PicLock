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
- [comtypes](https://pypi.org/project/comtypes/) (MIT) - reads iZotope RX's clock through Windows UI Automation. Its licence is below.
- [PyWinRT](https://github.com/pywinrt/pywinrt) (winrt-*, MIT) - Windows' text reading, for Pro Tools' Handle length. Its licence is below.
- [typing_extensions](https://pypi.org/project/typing-extensions/) (PSF licence) - used by PyWinRT.
- Python and Tcl/Tk (PSF / BSD-style licences), packed with [PyInstaller](https://pyinstaller.org).

## PyAV and FFmpeg (our own small build)

PicLock draws the stopped picture with [PyAV](https://github.com/PyAV-Org/PyAV) 19.1.0 (BSD-3-Clause) on
[FFmpeg](https://ffmpeg.org) 9.1, **licensed under the LGPL v2.1 or later**. Full licence text:
`vendor/FFMPEG-COPYING.LGPLv2.1.txt` (also packed into PicLock.exe).

This FFmpeg holds only the DNxHD decoder, the .mov reader and file access. It is built without GPL or
non-free parts and without outside libraries (no x264, no x265). The FFmpeg libraries are separate DLLs and
their source is unchanged. The recipe with every setting is `vendor/build_av.sh`; it rebuilds them, so you
can swap in your own build. Source: https://ffmpeg.org/releases/ffmpeg-9.1.tar.xz (also kept with the PyAV source and build script at
https://github.com/naumovskimm-stack/PicLock/releases/tag/ffmpeg-sources). PyAV is changed only in its version name and in packing the DLLs with it.

### PyAV licence

    Copyright retained by original committers. All rights reserved.

    Redistribution and use in source and binary forms, with or without
    modification, are permitted provided that the following conditions are met:
        * Redistributions of source code must retain the above copyright
          notice, this list of conditions and the following disclaimer.
        * Redistributions in binary form must reproduce the above copyright
          notice, this list of conditions and the following disclaimer in the
          documentation and/or other materials provided with the distribution.
        * Neither the name of the project nor the names of its contributors may be
          used to endorse or promote products derived from this software without
          specific prior written permission.

    THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
    AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
    IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
    DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDERS BE LIABLE FOR ANY DIRECT,
    INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING,
    BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
    DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY
    OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING
    NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE,
    EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

## comtypes licence

    Copyright (c) 2006-2013, Thomas Heller.
    Copyright (c) 2014, Comtypes Developers.
    All rights reserved.

    Permission is hereby granted, free of charge, to any person obtaining a copy
    of this software and associated documentation files (the "Software"), to deal
    in the Software without restriction, including without limitation the rights
    to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
    copies of the Software, and to permit persons to whom the Software is
    furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in
    all copies or substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
    IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
    FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
    AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
    LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
    THE SOFTWARE.

## PyWinRT licence

    MIT License

        Copyright (c) Microsoft Corporation. All rights reserved.
        Copyright (c) 2021-2026 David Lechner <david@pybricks.com>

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
        SOFTWARE
