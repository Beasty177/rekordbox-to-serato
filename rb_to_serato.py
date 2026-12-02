# -*- coding: utf-8 -*-
"""Copy Rekordbox USB playlists into Serato on the same drive.

Reads PIONEER/rekordbox/exportLibrary.db (OneLibrary). Writes crates to
_Serato_/Subcrates in the Rekordbox playlist order, and writes cue points,
loops and the beat grid into MP3 and FLAC tags. The audio itself is not
re-encoded. Rekordbox ANLZ files are left as they are.

Serato shows this drive as its own library. Crates are not copied onto
another drive, because the paths point at files on this one.

    python rb_to_serato.py D:\\ --dry-run
    python rb_to_serato.py E:
    python rb_to_serato.py E: --playlist "Warmup"
    python rb_to_serato.py --self-test
"""

from __future__ import annotations

import argparse
import ctypes
import string
import struct
import sys
import traceback
from dataclasses import dataclass, field
from pathlib import Path

from pyrekordbox import AnlzFile, OneLibrary
from pyserato.encoders.beatgrid_encoder import BeatgridEncoder
from pyserato.encoders.io import UnsupportedContainerError, tag_io_for
from pyserato.encoders.v2_encoder import V2Encoder
from pyserato.model.hot_cue import HotCue
from pyserato.model.hot_cue_type import HotCueType
from pyserato.model.serato_color import SeratoColor
from pyserato.model.tempo import Tempo
from pyserato.model.track import Track
from pyserato.util import serato_decode

MAX_CUES = 8
MAX_LOOPS = 8
NO_LOOP = 0xFFFFFFFF
BPM_TOL = 0.08

SERATO_BY_INDEX = [
    SeratoColor.RED,
    SeratoColor.ORANGE,
    SeratoColor.YELLOW,
    SeratoColor.GREEN,
    SeratoColor.TEAL,
    SeratoColor.BLUE,
    SeratoColor.PURPLE,
    SeratoColor.MAGENTA,
]


def nearest_serato(red: int, green: int, blue: int) -> SeratoColor:
    def dist(color: SeratoColor) -> int:
        value = color.value
        cr = int(value[0:2], 16)
        cg = int(value[2:4], 16)
        cb = int(value[4:6], 16)
        return (cr - red) ** 2 + (cg - green) ** 2 + (cb - blue) ** 2

    return min(SERATO_BY_INDEX, key=dist)


def color_from_rgb(red: int, green: int, blue: int, index: int) -> SeratoColor:
    if red or green or blue:
        return nearest_serato(red, green, blue)
    return SERATO_BY_INDEX[index % len(SERATO_BY_INDEX)]


def tempos_from_grid(beats, bpms, times) -> list[Tempo]:
    """Turn a Rekordbox beat list into Serato anchors.

    A steady track becomes one marker on the first downbeat. A track whose
    tempo moves gets a marker at each change. Serato stores the beat count
    between markers, and the BPM only on the last one.
    """
    count = len(times)
    if count == 0:
        return []
    bar = 4 if all(int(beat) == 1 for beat in beats) else 1
    anchors = [0]
    for index in range(1, count):
        if abs(float(bpms[index]) - float(bpms[anchors[-1]])) > BPM_TOL:
            anchors.append(index)
    if len(anchors) == 1:
        downbeat = next((index for index, beat in enumerate(beats) if int(beat) == 1), 0)
        anchors = [downbeat]

    markers: list[Tempo] = []
    for place, index in enumerate(anchors):
        position = max(0.0, float(times[index]))
        if place < len(anchors) - 1:
            beats_till = (anchors[place + 1] - index) * bar
            if beats_till < 1:
                continue
            markers.append(Tempo(position=position, beats_till_next=int(beats_till)))
        else:
            bpm = float(bpms[index])
            if bpm <= 0:
                bpm = next((float(bpms[i]) for i in anchors if float(bpms[i]) > 0), 0.0)
            if bpm <= 0:
                return []
            markers.append(Tempo(position=position, bpm=bpm))
    if markers and markers[-1].bpm is None:
        bpm = float(bpms[anchors[-1]])
        markers[-1] = Tempo(position=markers[-1].position, bpm=bpm if bpm > 0 else 120.0)
    return markers


def _kind(content) -> str:
    value = getattr(content, "type", None)
    if value is None:
        value = getattr(content, "cue_type", None)
    text = str(value).lower()
    if "hot" in text:
        return "hot"
    if "mem" in text:
        return "memory"
    try:
        return "hot" if int(value) == 1 else "memory"
    except (TypeError, ValueError):
        return "memory"


def _is_loop(entry) -> bool:
    loop_time = getattr(entry, "loop_time", None)
    start = int(getattr(entry, "time", 0) or 0)
    if loop_time is None:
        return False
    loop_time = int(loop_time)
    if loop_time in (-1, NO_LOOP) or loop_time <= start:
        kind = str(getattr(entry, "type", "")).lower()
        return kind in {"2", "loop"}
    return True


def _enabled(entry) -> bool:
    status = getattr(entry, "status", None)
    if status is None:
        return True
    text = str(status).lower()
    if "disabled" in text:
        return False
    try:
        return int(status) != 0
    except (TypeError, ValueError):
        return True


def _clip_name(text: str) -> str:
    cleaned = (text or "").replace("\x00", "").strip()
    return cleaned[:31]


def cues_from_anlz(files: list) -> tuple[list[HotCue], list[HotCue]]:
    hot: list[tuple[int, int, int | None, str, SeratoColor, bool]] = []
    memory: list[tuple[int, int | None, str, SeratoColor, bool]] = []
    detailed = []
    plain = []
    for anlz in files:
        if "PCO2" in anlz:
            detailed.extend(anlz.getall_tags("PCO2"))
        if "PCOB" in anlz:
            plain.extend(anlz.getall_tags("PCOB"))
    for tag in detailed or plain:
        kind = _kind(tag.content)
        for entry in tag.content.entries:
            if not _enabled(entry):
                continue
            start = int(getattr(entry, "time", 0) or 0)
            if start < 0:
                continue
            loop_end = int(entry.loop_time) if _is_loop(entry) else None
            if loop_end is not None and loop_end in (-1, NO_LOOP):
                loop_end = None
            name = _clip_name(getattr(entry, "comment", "") or "")
            red = int(getattr(entry, "color_red", 0) or 0)
            green = int(getattr(entry, "color_green", 0) or 0)
            blue = int(getattr(entry, "color_blue", 0) or 0)
            slot = int(getattr(entry, "hot_cue", 0) or 0)
            if kind == "hot":
                if slot < 1:
                    continue
                hot.append((slot - 1, start, loop_end, name, color_from_rgb(red, green, blue, slot - 1), True))
            else:
                memory.append((start, loop_end, name, color_from_rgb(red, green, blue, len(memory)), False))

    used = {slot for slot, *_ in hot if 0 <= slot < MAX_CUES}
    hot = [item for item in hot if 0 <= item[0] < MAX_CUES]
    hot.sort(key=lambda item: item[0])
    seen = set()
    unique_hot = []
    for item in hot:
        if item[0] in seen:
            continue
        seen.add(item[0])
        unique_hot.append(item)
    for start, loop_end, name, color, _hot in sorted(memory, key=lambda item: item[0]):
        slot = next((index for index in range(MAX_CUES) if index not in used), None)
        if slot is None:
            break
        used.add(slot)
        unique_hot.append((slot, start, loop_end, name or "MEM", color, False))

    cues: list[HotCue] = []
    loops: list[HotCue] = []
    for slot, start, loop_end, name, color, _hot in unique_hot:
        if loop_end is not None and len(loops) < MAX_LOOPS:
            loops.append(
                HotCue(name=name, type=HotCueType.LOOP, start=start, end=loop_end, index=slot, color=color)
            )
        elif len(cues) < MAX_CUES:
            cues.append(HotCue(name=name, type=HotCueType.CUE, start=start, index=slot, color=color))
    return cues, loops


def cues_from_db(rows: list[dict]) -> tuple[list[HotCue], list[HotCue]]:
    points = []
    loops = []
    for row in sorted(rows, key=lambda item: item["ms"]):
        color = SERATO_BY_INDEX[(row["color_index"] if row["color_index"] >= 0 else len(points)) % len(SERATO_BY_INDEX)]
        name = _clip_name(row["name"])
        out_ms = row["out_ms"]
        is_loop = row["kind"] == 4 or (out_ms is not None and out_ms > row["ms"] + 10)
        if is_loop and out_ms is not None and len(loops) < MAX_LOOPS:
            loops.append(
                HotCue(
                    name=name,
                    type=HotCueType.LOOP,
                    start=row["ms"],
                    end=out_ms,
                    index=len(loops),
                    color=color,
                )
            )
        elif len(points) < MAX_CUES:
            points.append(
                HotCue(name=name, type=HotCueType.CUE, start=row["ms"], index=len(points), color=color)
            )
    return points, loops


def read_analysis(directory: Path) -> tuple[list[Tempo], list[HotCue], list[HotCue]]:
    parsed = []
    if directory.is_file():
        directory = directory.parent
    for name in ("ANLZ0000.DAT", "ANLZ0000.EXT", "ANLZ0000.2EX"):
        path = directory / name
        if not path.is_file():
            continue
        try:
            parsed.append(AnlzFile.parse_file(path))
        except Exception:
            continue
    grid: list[Tempo] = []
    for anlz in parsed:
        if "beat_grid" not in anlz and "PQTZ" not in anlz:
            continue
        try:
            tag = anlz.get_tag("PQTZ") if "PQTZ" in anlz else anlz.get_tag("beat_grid")
            beats, bpms, times = tag.get()
            grid = tempos_from_grid(beats, bpms, times)
        except Exception:
            grid = []
        if grid:
            break
    try:
        cues, loops = cues_from_anlz(parsed)
    except Exception:
        cues, loops = [], []
    return grid, cues, loops


def drive_relative(stored: str, drive: Path | None = None) -> str:
    text = (stored or "").replace("\\", "/").strip()
    if len(text) >= 2 and text[1] == ":":
        text = text[2:]
    text = text.lstrip("/")
    if drive is not None:
        root = str(drive).replace("\\", "/").lstrip("/").rstrip("/")
        if root and (text == root or text.lower().startswith(root.lower() + "/")):
            text = text[len(root) :].lstrip("/")
    return text


def safe_part(name: str) -> str:
    text = " ".join((name or "").split())
    for char in '<>:"/\\|?*':
        text = text.replace(char, "-")
    text = text.strip(" .")
    return (text or "playlist")[:80]


def crate_filename(parts: list[str]) -> str:
    return "%%".join(safe_part(part) for part in parts if part) + ".crate"


def crate_bytes(relative_paths: list[str]) -> bytes:
    version = "1.0/Serato ScratchLive Crate".encode("utf-16-be")
    data = b"vrsn" + struct.pack(">I", len(version)) + version
    for relative in relative_paths:
        raw = relative.replace("\\", "/").lstrip("/").encode("utf-16-be")
        ptrk = b"ptrk" + struct.pack(">I", len(raw)) + raw
        data += b"otrk" + struct.pack(">I", len(ptrk)) + ptrk
    return data


def parse_crate_paths(data: bytes) -> list[str]:
    paths = []
    cursor = 0
    while True:
        index = data.find(b"ptrk", cursor)
        if index < 0:
            break
        length = int.from_bytes(data[index + 4 : index + 8], "big")
        paths.append(serato_decode(data[index + 8 : index + 8 + length]))
        cursor = index + 8 + length
    return paths


def has_serato_tags(path: Path) -> bool:
    try:
        reader = tag_io_for(path)
    except UnsupportedContainerError:
        return False
    return reader.read("Serato Markers2") is not None or reader.read("Serato BeatGrid") is not None


def write_tags(path: Path, grid: list[Tempo], cues: list[HotCue], loops: list[HotCue]) -> None:
    track = Track(path=path)
    track.beatgrid = grid
    track.hot_cues = cues
    track.cue_loops = loops
    if cues or loops:
        V2Encoder().write(track)
    if grid:
        BeatgridEncoder().write(track)


def load_playlists(db_path: Path, with_history: bool) -> list[dict]:
    db = OneLibrary(db_path)
    playlists = []
    try:
        rows = list(db.get_playlist())
        rows.sort(key=lambda item: (item.sequenceNo or 0, item.playlist_id or 0))
        for playlist in rows:
            names = []
            node = playlist
            seen = set()
            while node is not None and node.playlist_id not in seen:
                seen.add(node.playlist_id)
                names.append(node.name or "")
                node = node.parent
            names.reverse()
            songs = sorted(playlist.songs, key=lambda item: (item.sequenceNo or 0, item.content_id or 0))
            tracks = [_track_row(song.content) for song in songs if song.content is not None]
            playlists.append({"names": names, "tracks": tracks, "history": False})
        if with_history:
            histories = list(db.get_history())
            histories.sort(key=lambda item: (item.sequenceNo or 0, item.history_id or 0))
            for history in histories:
                songs = sorted(history.songs, key=lambda item: item.content_id or 0)
                tracks = [_track_row(song.content) for song in songs if song.content is not None]
                playlists.append(
                    {"names": ["HISTORY", history.name or str(history.history_id)], "tracks": tracks, "history": True}
                )
    finally:
        db.close()
    return playlists


def _track_row(content) -> dict:
    cues = []
    for cue in content.cues or []:
        out_us = cue.outUsec
        cues.append(
            {
                "kind": int(cue.kind or 0),
                "ms": int((cue.inUsec or 0) / 1000),
                "out_ms": int(out_us / 1000) if out_us else None,
                "name": cue.cueComment or "",
                "color_index": int(cue.colorTableIndex) if cue.colorTableIndex is not None else -1,
            }
        )
    return {
        "path": content.path or "",
        "title": content.title or "",
        "anlz": content.analysisDataFilePath or "",
        "bpm": (content.bpmx100 or 0) / 100,
        "db_cues": cues,
    }


def resolve_anlz(drive: Path, stored: str, cache: dict[str, Path]) -> Path | None:
    relative = drive_relative(stored, drive)
    if relative:
        candidate = drive / relative
        if candidate.is_dir() or candidate.is_file():
            return candidate if candidate.is_dir() else candidate.parent
    if cache:
        return None
    root = drive / "PIONEER" / "USBANLZ"
    if not root.is_dir():
        return None
    for dat in root.rglob("ANLZ0000.DAT"):
        try:
            anlz = AnlzFile.parse_file(dat)
            if "PPTH" in anlz:
                cache[drive_relative(anlz.get_tag("PPTH").path, drive).lower()] = dat.parent
        except Exception:
            continue
    return None


def anlz_for_track(drive: Path, track: dict, cache: dict[str, Path]) -> Path | None:
    found = resolve_anlz(drive, track["anlz"], cache)
    if found is not None:
        return found
    if not cache and (drive / "PIONEER" / "USBANLZ").is_dir():
        resolve_anlz(drive, "", cache)
    return cache.get(drive_relative(track["path"], drive).lower())


@dataclass
class TrackView:
    relative: str
    exists: bool
    cues: list
    loops: list
    grid: list
    note: str
    has_serato: bool
    taggable: bool

    @property
    def bpm_text(self) -> str:
        if self.grid and self.grid[-1].bpm:
            return f"{self.grid[-1].bpm:.2f}"
        return "-"


@dataclass
class PlaylistView:
    names: list[str]
    tracks: list[TrackView]
    filename: str
    crate_exists: bool = False
    same_order: bool | None = None
    same_set: bool | None = None

    @property
    def label(self) -> str:
        return " / ".join(part for part in self.names if part) or "playlist"


@dataclass
class CommitResult:
    crates: int = 0
    tagged: int = 0
    skipped_tags: int = 0
    missing: int = 0
    unsupported: int = 0
    left_crates: int = 0
    errors: list[str] = field(default_factory=list)


def library_drives() -> list[Path]:
    """Disks that contain a Rekordbox OneLibrary export."""
    if sys.platform == "darwin":
        return _mac_volumes()
    if sys.platform != "win32":
        return []
    kernel = ctypes.windll.kernel32
    previous_mode = kernel.SetErrorMode(0x0001)
    found: list[Path] = []
    try:
        mask = kernel.GetLogicalDrives()
        free = ctypes.c_ulonglong()
        for index, letter in enumerate(string.ascii_uppercase):
            if not mask & (1 << index):
                continue
            root = f"{letter}:\\"
            kind = kernel.GetDriveTypeW(root)
            if kind not in (2, 3):
                continue
            if not kernel.GetDiskFreeSpaceExW(root, None, None, ctypes.byref(free)):
                continue
            drive = Path(root)
            try:
                if (drive / "PIONEER" / "rekordbox" / "exportLibrary.db").is_file():
                    found.append(drive)
            except OSError:
                continue
    finally:
        kernel.SetErrorMode(previous_mode)
    return found


def _mac_volumes() -> list[Path]:
    root = Path("/Volumes")
    found: list[Path] = []
    if not root.is_dir():
        return found
    for child in sorted(root.iterdir(), key=lambda item: item.name.casefold()):
        if child.name.startswith("."):
            continue
        try:
            if (child / "PIONEER" / "rekordbox" / "exportLibrary.db").is_file():
                found.append(child)
        except OSError:
            continue
    return found


def is_removable(drive: Path) -> bool:
    if sys.platform != "win32":
        return True
    return ctypes.windll.kernel32.GetDriveTypeW(str(drive)) == 2


def volume_label(drive: Path) -> str:
    if sys.platform != "win32":
        return drive.name
    buf = ctypes.create_unicode_buffer(261)
    ok = ctypes.windll.kernel32.GetVolumeInformationW(str(drive), buf, 261, None, None, None, None, 0)
    return buf.value.strip() if ok and buf.value else ""


def drive_title(drive: Path) -> str:
    label = volume_label(drive)
    if sys.platform == "win32":
        letter = drive.drive or str(drive)
        return f"{letter}  {label}".strip()
    return label or str(drive)


def _unique_filename(filename: str, used: set[str]) -> str:
    if filename not in used:
        return filename
    stem = filename[:-6] if filename.lower().endswith(".crate") else filename
    number = 2
    while f"{stem} {number}.crate" in used:
        number += 1
    return f"{stem} {number}.crate"


def _crate_match(drive: Path, filename: str, paths: list[str]) -> tuple[bool, bool | None, bool | None]:
    target = drive / "_Serato_" / "Subcrates" / filename
    if not target.is_file():
        return False, None, None
    try:
        current = parse_crate_paths(target.read_bytes())
    except Exception:
        return True, None, None
    return True, current == paths, set(current) == set(paths)


def inspect_drive(drive: Path, *, with_history: bool = False, playlist_filter: str = "", progress=None) -> list[PlaylistView]:
    db_path = drive / "PIONEER" / "rekordbox" / "exportLibrary.db"
    if not db_path.is_file():
        raise FileNotFoundError(db_path)
    playlists = load_playlists(db_path, with_history)
    if playlist_filter:
        needle = playlist_filter.casefold()
        playlists = [item for item in playlists if needle in " / ".join(item["names"]).casefold()]
    playlists = [item for item in playlists if item["tracks"]]

    order: list[tuple[str, str, dict]] = []
    position: dict[str, int] = {}
    for playlist in playlists:
        for track in playlist["tracks"]:
            relative = drive_relative(track["path"], drive)
            key = str(drive / relative).lower()
            if key not in position:
                position[key] = len(order)
                order.append((key, relative, track))

    cache: dict[str, Path] = {}
    analyzed: dict[str, TrackView] = {}
    total = len(order)
    for done, (key, relative, track) in enumerate(order, start=1):
        audio = drive / relative
        grid: list[Tempo] = []
        cues: list[HotCue] = []
        loops: list[HotCue] = []
        note = ""
        exists = audio.is_file()
        if exists:
            anlz_dir = anlz_for_track(drive, track, cache)
            if anlz_dir is not None:
                grid, cues, loops = read_analysis(anlz_dir)
            if not cues and not loops and track["db_cues"]:
                cues, loops = cues_from_db(track["db_cues"])
                note = "cues from the database"
            if not grid and track["bpm"] > 0:
                grid = [Tempo(position=0.0, bpm=float(track["bpm"]))]
                note = (note + ", " if note else "") + "beatgrid starts at zero, phase unknown"
        else:
            note = "file missing"
        taggable = Path(relative).suffix.lower() in {".mp3", ".flac"}
        has_tags = has_serato_tags(audio) if exists and taggable else False
        analyzed[key] = TrackView(relative, exists, cues, loops, grid, note, has_tags, taggable)
        if progress is not None:
            progress(done, total, relative)

    prepared: list[PlaylistView] = []
    used_names: set[str] = set()
    for playlist in playlists:
        rows = []
        for track in playlist["tracks"]:
            relative = drive_relative(track["path"], drive)
            rows.append(analyzed[str(drive / relative).lower()])
        filename = _unique_filename(crate_filename(playlist["names"]), used_names)
        used_names.add(filename)
        paths = [row.relative for row in rows if row.exists]
        exists, same_order, same_set = _crate_match(drive, filename, paths)
        prepared.append(PlaylistView(playlist["names"], rows, filename, exists, same_order, same_set))
    return prepared


def commit(
    drive: Path,
    playlists: list[PlaylistView],
    *,
    overwrite: set[str],
    replace_tags: bool,
    progress=None,
) -> CommitResult:
    result = CommitResult()
    crate_dir = drive / "_Serato_" / "Subcrates"
    crate_dir.mkdir(parents=True, exist_ok=True)
    decided: set[str] = set()
    steps = sum(len(playlist.tracks) for playlist in playlists) or 1
    done = 0
    for playlist in playlists:
        target = crate_dir / playlist.filename
        rewrite = (not playlist.crate_exists) or (playlist.filename in overwrite)
        paths = []
        for track in playlist.tracks:
            done += 1
            if progress is not None and (done % 8 == 0 or done == steps):
                progress(done, steps, track.relative)
            if not track.exists:
                result.missing += 1
                continue
            paths.append(track.relative)
            key = track.relative.lower()
            if key in decided:
                continue
            decided.add(key)
            if not track.taggable:
                result.unsupported += 1
                continue
            if track.has_serato and not replace_tags:
                result.skipped_tags += 1
                continue
            if not track.grid and not track.cues and not track.loops:
                continue
            try:
                write_tags(drive / track.relative, track.grid, track.cues, track.loops)
                track.has_serato = True
                result.tagged += 1
            except UnsupportedContainerError:
                result.unsupported += 1
            except Exception as exc:
                result.errors.append(f"{track.relative}: {exc}")
        if rewrite:
            target.write_bytes(crate_bytes(paths))
            playlist.crate_exists = True
            playlist.same_order = True
            playlist.same_set = True
            result.crates += 1
        else:
            result.left_crates += 1
    return result


def convert(drive: Path, dry_run: bool, playlist_filter: str, with_history: bool, replace_tags: bool, overwrite: bool) -> int:
    db_path = drive / "PIONEER" / "rekordbox" / "exportLibrary.db"
    if not db_path.is_file():
        print(f"На {drive} нет OneLibrary: {db_path}")
        print("Нужна флешка, которую rekordbox записал с exportLibrary.db.")
        return 1
    prepared = inspect_drive(drive, with_history=with_history, playlist_filter=playlist_filter)
    if not prepared:
        print("Плейлистов с треками не нашлось.")
        return 1

    print(f"Диск {drive}")
    print(f"Плейлистов: {len(prepared)}")
    for playlist in prepared:
        print(f"\n{playlist.label}  ({len(playlist.tracks)})")
        for track in playlist.tracks:
            extra = f"  [{track.note}]" if track.note else ""
            print(f"  {len(track.cues)} точ.  {len(track.loops)} пет.  bpm {track.bpm_text:>7}  {track.relative}{extra}")

    if dry_run:
        print("\nЭто просмотр. Файлы и крейты не менялись.")
        return 0

    names = {playlist.filename for playlist in prepared} if overwrite else set()
    for playlist in prepared:
        if playlist.crate_exists and playlist.filename not in names:
            print(f"Крейт уже есть, не трогаю: {playlist.filename}")
    result = commit(drive, prepared, overwrite=names, replace_tags=replace_tags)
    for error in result.errors:
        print(f"Не записал теги {error}")
    print(
        f"\nГотово. Крейтов: {result.crates}. Теги записаны: {result.tagged}. "
        f"Уже были точки Serato, пропущены: {result.skipped_tags}. "
        f"Нет файла: {result.missing}. Формат без тегов Serato (wav/aiff): {result.unsupported}."
    )
    print("Открой этот диск в Serato. Крейты лежат в _Serato_\\Subcrates.")
    print("Повторная запись поверх уже готовых тегов: добавь --replace-tags. Поверх крейта: --overwrite.")
    return 0


def self_test() -> int:
    beats = [1, 2, 3, 4, 1, 2, 3, 4]
    bpms = [120.0] * 8
    times = [0.5 + index * 0.5 for index in range(8)]
    steady = tempos_from_grid(beats, bpms, times)
    assert len(steady) == 1 and abs(steady[0].position - 0.5) < 1e-6 and abs(steady[0].bpm - 120) < 1e-6

    drift_bpm = [100.0, 100.0, 100.0, 100.0, 140.0, 140.0]
    drift = tempos_from_grid([1, 2, 3, 4, 1, 2], drift_bpm, [0.0, 0.6, 1.2, 1.8, 2.4, 2.83])
    assert len(drift) == 2 and drift[0].beats_till_next == 4 and abs(drift[1].bpm - 140) < 1e-6

    blob = crate_bytes(["MUSIC/A.mp3", "MUSIC/B.mp3"])
    assert parse_crate_paths(blob) == ["MUSIC/A.mp3", "MUSIC/B.mp3"]
    assert blob.startswith(b"vrsn")
    assert drive_relative(r"D:\MUSIC\a.mp3", Path("D:/")) == "MUSIC/a.mp3"
    assert drive_relative("/MUSIC/a.mp3", Path("/Volumes/STICK")) == "MUSIC/a.mp3"
    assert drive_relative("/Volumes/STICK/MUSIC/a.mp3", Path("/Volumes/STICK")) == "MUSIC/a.mp3"

    import shutil
    import subprocess
    import tempfile

    ffmpeg = shutil.which("ffmpeg") or r"C:\ffmpeg\ffmpeg-8.0.1-essentials_build\bin\ffmpeg.exe"
    if not Path(ffmpeg).is_file():
        print("self-test: сетка и крейт сходятся, mp3 пропущен, ffmpeg не найден")
        return 0
    with tempfile.TemporaryDirectory() as folder:
        mp3 = Path(folder) / "tone.mp3"
        subprocess.run(
            [ffmpeg, "-y", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "2", "-c:a", "libmp3lame", "-b:a", "128k", str(mp3)],
            check=True,
        )
        cues = [HotCue(name="Drop", type=HotCueType.CUE, start=1500, index=0, color=SeratoColor.RED)]
        loops = [HotCue(name="Loop", type=HotCueType.LOOP, start=100, end=600, index=1, color=SeratoColor.BLUE)]
        grid = [Tempo(position=0.25, bpm=128.0)]
        write_tags(mp3, grid, cues, loops)
        track = Track(path=mp3)
        got_cues = V2Encoder().read_cues(track)
        got_grid = BeatgridEncoder().read_beatgrid(track)
        kinds = {(item.type, item.index, item.start, item.name) for item in got_cues}
        assert (HotCueType.CUE, 0, 1500, "Drop") in kinds
        assert (HotCueType.LOOP, 1, 100, "Loop") in kinds
        assert len(got_grid) == 1 and abs(got_grid[0].position - 0.25) < 0.001 and abs(got_grid[0].bpm - 128) < 0.01
    print("self-test ok")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Плейлисты rekordbox с диска в крейты Serato, с точками и сеткой.")
    parser.add_argument("drive", nargs="?", help="Буква диска, например E: или D:\\")
    parser.add_argument("--dry-run", action="store_true", help="Только показать порядок, точки и сетку")
    parser.add_argument("--playlist", default="", help="Только плейлисты, в имени которых есть этот текст")
    parser.add_argument("--history", action="store_true", help="Добавить плейлисты HISTORY")
    parser.add_argument("--replace-tags", action="store_true", help="Перезаписать точки и сетку, если Serato уже записал свои")
    parser.add_argument("--overwrite", action="store_true", help="Перезаписать крейт с тем же именем")
    parser.add_argument("--self-test", action="store_true", help="Проверить сетку, крейт и запись тегов")
    args = parser.parse_args()
    try:
        if args.self_test:
            return self_test()
        if not args.drive:
            parser.print_help()
            return 1
        drive = Path(args.drive)
        if not drive.exists():
            print(f"Диска нет: {drive}")
            return 1
        return convert(drive, args.dry_run, args.playlist, args.history, args.replace_tags, args.overwrite)
    except Exception:
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
