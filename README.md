# Rekordbox to Serato

A Windows and macOS program that copies Rekordbox playlists into Serato on the same drive. Playlist order, cue points, loops and the beatgrid come with the tracks. The audio files stay where they are and are not re-encoded.

The Desktop `.exe` is the Windows build. On a Mac the same window runs from source, or as an app built on that Mac. A Mac app cannot be compiled on Windows.

## Что это

Программа для Windows и macOS. Берёт плейлисты с флешки (или диска), которую записал rekordbox, и делает из них крейты Serato на этом же диске. Порядок треков, точки, петли и сетка сохраняются. Файлы музыки не двигаются и не перекодируются.

Файл `.exe` на рабочем столе — это сборка для Windows. На Mac то же окно запускается из исходников. Собрать `.app` можно только на самом Mac.

## How to use it

Rekordbox has to have exported the device library onto the drive. The program looks for `PIONEER/rekordbox/exportLibrary.db`.

1. Plug in the drive and open **Rekordbox to Serato**.
2. Pick the drive. **Refresh** looks again if you plugged the stick in later.
3. Playlists are on the left, tracks in playlist order on the right. Each row shows cues, loops, BPM, and what will be written.
4. Clear the playlists you do not want.
5. Press **Transfer** and confirm.

Serato then sees that drive as its own library. Crates are written to `_Serato_/Subcrates` on the same drive. They are not copied onto another disk, because the paths point at files on this one.

## What it will not overwrite

- A Serato crate that already exists stays as it is. If the Rekordbox order is different, tick **replace the order in this crate** on that playlist.
- A file that already has Serato cue points or a beatgrid is left alone, unless you tick **Replace cue points and beatgrids Serato already wrote**.

Nothing is written until you press Transfer and confirm.

## Limits

- The drive needs `exportLibrary.db`. A stick that only has `export.pdb` is not read.
- Cue points and the beatgrid are written into MP3 and FLAC. WAV, AIFF and M4A are still added to the crate, without those tags.
- Serato has eight cue pads. Extra Rekordbox memory cues fill pads that are still free.
- Rekordbox history lists are not copied.
- Where Rekordbox has no cue points, only the beatgrid is copied. The program does not invent cues.

## Run from source

Python 3.11 or newer. The Windows build used 3.14. On a Mac, use `python3`.

```text
pip install -r requirements.txt
python app.py
```

On macOS the program looks in `/Volumes` for a drive that contains `PIONEER/rekordbox/exportLibrary.db`, and writes crates to `/Volumes/<name>/_Serato_/Subcrates`.

## Build the exe (Windows)

```text
pip install -r requirements-build.txt
python build_exe.py
```

`build_exe.py` writes `Rekordbox to Serato.exe` to the Desktop. The window icon is the Beasty Sound System mark in `assets/`.

## Build the app (macOS)

Run this on the Mac, from the project folder:

```text
pip install -r requirements-build.txt
sh build_mac.sh
```

The app is `dist/Rekordbox to Serato.app`. Drag it to Applications or the Desktop. The script also makes the Beasty icon if `sips` and `iconutil` are available.
