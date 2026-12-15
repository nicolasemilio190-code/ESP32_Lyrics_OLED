#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
=============================================================================
 LETRAS OLED - programa del PC
=============================================================================
Detecta la cancion que esta sonando en el ordenador, busca su letra
sincronizada en LRCLIB (https://lrclib.net, gratis y sin API key) y envia
la linea actual al ESP32 por el puerto USB/serie.

Uso rapido:
    python3 lyrics_bridge.py                 # puerto automatico
    python3 lyrics_bridge.py --list-ports    # ver puertos disponibles
    python3 lyrics_bridge.py --demo          # probar sin reproductor
    python3 lyrics_bridge.py --simulate      # probar sin ESP32

Reproductores soportados:
    - Linux:   cualquier reproductor MPRIS (Spotify, VLC, Firefox, Rhythmbox,
               Celluloid, mpv con plugin, etc.) mediante `playerctl`.
    - Windows: sesiones multimedia del sistema (requiere `pip install winsdk`).
    - macOS:   Spotify y Apple Music (mediante osascript).

Autor: proyecto Letras OLED
Licencia: MIT
=============================================================================
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import platform
import re
import subprocess
import sys
import threading
import time
from bisect import bisect_right
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from assistant import AsistenteBotones, Mostrador, WeatherService, tarjeta_datetime

try:
    import serial
    from serial.tools import list_ports
except ImportError:  # se avisa al intentar abrir el puerto
    serial = None
    list_ports = None

try:
    import requests
except ImportError:
    requests = None

# ---------------------------------------------------------------------------
#  Limites de texto (el firmware tiene buffers de 96/64/260 bytes)
# ---------------------------------------------------------------------------
MAX_TITLE_CHARS = 90
MAX_ARTIST_CHARS = 60
MAX_LYRIC_CHARS = 230

CACHE_DIR = Path(
    os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")
) / "letras-oled"

USER_AGENT = "LetrasOLED/1.0 (ESP32 + SSD1306)"

# ---------------------------------------------------------------------------
#  Modelo de datos
# ---------------------------------------------------------------------------


@dataclass
class Track:
    artist: str
    title: str
    album: str = ""
    duration: float = 0.0     # segundos
    position: float = 0.0     # segundos
    playing: bool = True

    @property
    def key(self) -> Tuple[str, str]:
        return (self.artist.strip().lower(), self.title.strip().lower())

    def __str__(self) -> str:
        if self.artist and self.title:
            return f"{self.artist} - {self.title}"
        return self.title or self.artist or "(desconocido)"


@dataclass
class Lyrics:
    synced: bool
    lines: List[Tuple[float, str]]   # (segundo, texto)
    source: str = ""


def clip(text: str, max_chars: int) -> str:
    text = " ".join(text.split())
    if len(text) > max_chars:
        text = text[: max_chars - 3].rstrip() + "..."
    return text


# ---------------------------------------------------------------------------
#  Reproductores
# ---------------------------------------------------------------------------


class Player:
    name = "base"

    def poll(self) -> Optional[Track]:
        raise NotImplementedError


def _run(cmd: List[str], timeout: float = 2.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd, capture_output=True, text=True, timeout=timeout, check=False
    )


class PlayerctlPlayer(Player):
    """Linux: cualquier reproductor que exponga MPRIS (via playerctl)."""

    name = "playerctl"

    def __init__(self, player: Optional[str] = None):
        self.player = player

    def _cmd(self, *args: str) -> List[str]:
        cmd = ["playerctl"]
        if self.player:
            cmd += ["--player", self.player]
        return cmd + list(args)

    def poll(self) -> Optional[Track]:
        fmt = (
            "{{status}}\t{{artist}}\t{{title}}\t{{album}}\t"
            "{{mpris:length}}\t{{position}}"
        )
        try:
            res = _run(self._cmd("metadata", "--format", fmt))
        except (FileNotFoundError, subprocess.TimeoutExpired):
            return None
        if res.returncode != 0 or not res.stdout.strip():
            return None

        parts = res.stdout.rstrip("\n").split("\t")
        while len(parts) < 6:
            parts.append("")

        status, artist, title, album, length, position = parts[:6]
        title = title.strip()
        if not title:
            return None

        def _num(value: str) -> float:
            try:
                return float(value)
            except (TypeError, ValueError):
                return 0.0

        duration = _num(length) / 1_000_000.0
        pos = _num(position) / 1_000_000.0
        if pos <= 0 and status in ("Playing", "Paused"):
            # algunos reproductores no exponen position en metadata
            try:
                r2 = _run(self._cmd("position"), timeout=1.0)
                if r2.returncode == 0:
                    pos = _num(r2.stdout.strip())
            except Exception:
                pass

        return Track(
            artist=artist.strip(),
            title=title,
            album=album.strip(),
            duration=duration,
            position=max(0.0, pos),
            playing=(status == "Playing"),
        )


class MacPlayer(Player):
    """macOS: Spotify o Apple Music mediante osascript."""

    name = "macos"

    SCRIPT = """
on run argv
    set appName to item 1 of argv
    tell application "System Events"
        if not (exists process appName) then return ""
    end tell
    tell application appName
        if player state is stopped then return ""
        set st to player state as text
        set t to name of current track
        set a to artist of current track
        set al to album of current track
        set d to duration of current track
        set p to player position
        return st & "\\t" & a & "\\t" & t & "\\t" & al & "\\t" & d & "\\t" & p
    end tell
end run
"""

    def poll(self) -> Optional[Track]:
        for app in ("Spotify", "Music"):
            try:
                res = _run(["osascript", "-e", self.SCRIPT, app], timeout=3.0)
            except (FileNotFoundError, subprocess.TimeoutExpired):
                return None
            out = res.stdout.strip()
            if not out:
                continue
            parts = out.split("\t")
            if len(parts) < 6:
                continue
            status, artist, title, album, duration, pos = parts[:6]

            def _num(v: str) -> float:
                try:
                    return float(v.replace(",", "."))
                except ValueError:
                    return 0.0

            return Track(
                artist=artist.strip(),
                title=title.strip(),
                album=album.strip(),
                duration=max(0.0, _num(duration)),
                position=max(0.0, _num(pos)),
                playing=(status.lower() == "playing"),
            )
        return None


class WindowsPlayer(Player):
    """Windows: requiere `pip install winsdk`."""

    name = "windows"

    def __init__(self):
        import asyncio
        from winsdk.windows.media.control import (
            GlobalSystemMediaTransportControlsSessionManager as Manager,
        )

        self._asyncio = asyncio
        self._Manager = Manager

    async def _poll_async(self) -> Optional[Track]:
        manager = await self._Manager.request_async()
        session = manager.get_current_session()
        if session is None:
            return None
        props = await session.try_get_media_properties_async()
        timeline = session.get_timeline_properties()
        status = int(session.get_playback_info().playback_status)

        def secs(td) -> float:
            return td.total_seconds() if td is not None else 0.0

        title = (props.title or "").strip()
        if not title:
            return None
        return Track(
            artist=(props.artist or "").strip(),
            title=title,
            album=(props.album_title or "").strip(),
            duration=max(0.0, secs(timeline.end_time)),
            position=max(0.0, secs(timeline.position)),
            playing=(status == 4),  # PLAYING
        )

    def poll(self) -> Optional[Track]:
        try:
            return self._asyncio.run(self._poll_async())
        except Exception:
            return None


class DemoPlayer(Player):
    """Reloj simulado: usa el LRC indicado y avanza el tiempo solo."""

    name = "demo"

    def __init__(self, title: str, artist: str, duration: float):
        self.title = title
        self.artist = artist
        self.duration = max(5.0, duration)
        self.started = time.monotonic()

    def poll(self) -> Track:
        pos = (time.monotonic() - self.started) % self.duration
        return Track(
            artist=self.artist,
            title=self.title,
            duration=self.duration,
            position=pos,
            playing=True,
        )


def make_player(args) -> Player:
    system = platform.system()
    if args.demo:
        meta, lines = parse_lrc_file(args.lrc or default_demo_path())
        duration = (lines[-1][0] + 15.0) if lines else 60.0
        return DemoPlayer(
            title=meta.get("ti") or "Cancion de prueba",
            artist=meta.get("ar") or "Demo",
            duration=duration,
        )
    if system == "Linux":
        if not shutil_which("playerctl"):
            die(
                "No encuentro 'playerctl'. Instalalo con:\n"
                "    sudo apt install playerctl"
            )
        return PlayerctlPlayer(args.player)
    if system == "Darwin":
        return MacPlayer()
    if system == "Windows":
        try:
            return WindowsPlayer()
        except ImportError:
            die(
                "En Windows hace falta el paquete 'winsdk':\n"
                "    pip install winsdk"
            )
    die(f"Sistema no soportado: {system}. Usa --demo para probar igualmente.")


def shutil_which(name: str) -> Optional[str]:
    from shutil import which

    return which(name)


def die(msg: str) -> None:
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


# ---------------------------------------------------------------------------
#  Letras: parser LRC
# ---------------------------------------------------------------------------

TIME_RE = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
WORD_TIME_RE = re.compile(r"<\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?>")
META_RE = re.compile(r"^\[(ti|ar|al|by|offset|length|re|ve):(.*)\]$", re.I)


def _fraction(frac: str) -> float:
    if not frac:
        return 0.0
    if len(frac) == 1:
        return int(frac) / 10.0
    if len(frac) == 2:
        return int(frac) / 100.0
    return int(frac[:3]) / 1000.0


def parse_lrc_text(text: str) -> Tuple[Dict[str, str], List[Tuple[float, str]]]:
    """Devuelve (metadatos, [(segundo, linea), ...]) ordenado por tiempo."""
    meta: Dict[str, str] = {}
    entries: List[Tuple[float, str]] = []
    offset = 0.0

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue

        m = META_RE.match(line)
        if m:
            key = m.group(1).lower()
            value = m.group(2).strip()
            meta[key] = value
            if key == "offset":
                try:
                    offset = float(value) / 1000.0
                except ValueError:
                    offset = 0.0
            continue

        stamps = TIME_RE.findall(line)
        if not stamps:
            continue

        lyrics = TIME_RE.sub("", line)
        lyrics = WORD_TIME_RE.sub("", lyrics).strip()
        lyrics = " ".join(lyrics.split())

        for minutes, seconds, frac in stamps:
            t = int(minutes) * 60 + int(seconds) + _fraction(frac) + offset
            entries.append((max(0.0, t), lyrics))

    entries.sort(key=lambda item: item[0])
    return meta, entries


def parse_lrc_file(path: Path) -> Tuple[Dict[str, str], List[Tuple[float, str]]]:
    return parse_lrc_text(Path(path).read_text(encoding="utf-8", errors="replace"))


def default_demo_path() -> Path:
    return Path(__file__).resolve().parent.parent / "tools" / "demo.lrc"


def plain_lyrics_to_lines(plain: str, duration: float) -> List[Tuple[float, str]]:
    """Reparte una letra sin tiempos a lo largo de la cancion."""
    lines = []
    for raw in plain.splitlines():
        line = raw.strip()
        if not line:
            continue
        # quita marcas tipo [Estribillo], (x2), etc.
        line = re.sub(r"^\[[^\]]*\]\s*", "", line)
        line = re.sub(r"^\([^)]*\)\s*", "", line)
        line = re.sub(r"\s*\((?:x\d+|bis)\)\s*$", "", line, flags=re.I)
        if line:
            lines.append(line)
    if not lines:
        return []
    step = (duration / len(lines)) if duration > 0 else 6.0
    step = max(2.0, step)
    return [(i * step, line) for i, line in enumerate(lines)]


# ---------------------------------------------------------------------------
#  Letras: cliente LRCLIB
# ---------------------------------------------------------------------------


class FileLyrics:
    """Usa siempre un archivo .lrc local (util para calibrar o para --demo)."""

    def __init__(self, path: Path):
        meta, self.lines = parse_lrc_file(path)
        self.lyrics = Lyrics(True, self.lines, str(path))
        self.description = f"archivo {Path(path).name} ({len(self.lines)} lineas)"

    def fetch(self, track: Track) -> Lyrics:
        return self.lyrics


# -- limpieza de metadatos de YouTube / navegadores -------------------------

_JUNK_WORDS = (
    "official", "video", "audio", "lyric", "lyrics", "letra", "hd", "hq",
    "4k", "8k", "remaster", "remastered", "live", "en vivo", "visualizer",
    "m/v", "audio only", "video oficial",
)
_BRACKETS_RE = re.compile(r"[\(\[][^\)\]]*[\)\]]")


def _limpiar_titulo(texto: str) -> str:
    """Quita '(Official Video)', '[HD]', '| Lyric Video', etc."""
    def repl(match: "re.Match[str]") -> str:
        interior = match.group(0).lower()
        return "" if any(p in interior for p in _JUNK_WORDS) else match.group(0)

    limpio = _BRACKETS_RE.sub(repl, texto)
    limpio = re.sub(r"\s*[|•]\s*.*$", "", limpio)
    limpio = re.sub(
        r"\s*[-–—]\s*(official|video|audio|lyric|lyrics|letra|hd|hq|4k).*$",
        "", limpio, flags=re.I,
    )
    return " ".join(limpio.split()).strip(" -–—")


def _limpiar_artista(texto: str) -> str:
    """Quita 'VEVO', '- Topic', 'Official', etc."""
    limpio = re.sub(r"\s*-\s*topic\s*$", "", texto, flags=re.I)
    limpio = re.sub(r"vevo\s*$", "", limpio, flags=re.I)
    limpio = re.sub(r"\s*(official|music)\s*$", "", limpio, flags=re.I)
    return " ".join(limpio.split()).strip(" -–—")


def _variantes_busqueda(track: Track) -> List[Tuple[str, str]]:
    """Combinaciones (artista, titulo) para probar en LRCLIB, de mas a menos fiel."""
    artista = track.artist.strip()
    titulo = track.title.strip()
    vistos = set()
    variantes: List[Tuple[str, str]] = []

    def agregar(a: str, t: str) -> None:
        a = " ".join(a.split()).strip(" -–—")
        t = " ".join(t.split()).strip(" -–—")
        if not t:
            return
        clave = (a.lower(), t.lower())
        if clave in vistos:
            return
        vistos.add(clave)
        variantes.append((a, t))

    agregar(artista, titulo)
    agregar(_limpiar_artista(artista), _limpiar_titulo(titulo))

    # "Artista - Tema" dentro del titulo (muy comun en YouTube)
    partes = re.split(r"\s+[-–—]\s+", titulo, maxsplit=1)
    if len(partes) == 2:
        posible_artista, posible_tema = partes
        agregar(posible_artista, _limpiar_titulo(posible_tema))
        agregar(_limpiar_artista(artista), _limpiar_titulo(posible_tema))
        agregar(_limpiar_artista(posible_artista), _limpiar_titulo(posible_tema))

    return variantes[:4]


def _solo_letras(texto: str) -> str:
    return re.sub(r"[^0-9a-záéíóúüñ]+", "", texto.lower())


def _metadatos_visibles(track: Track) -> Tuple[str, str]:
    """
    Devuelve (artista, titulo) presentables en la OLED.

    YouTube entrega casos como "BobbyPulidoVEVO" / "Bobby Pulido - Desvelado
    (Audio)"; se limpian los adornos y, si el titulo trae "Artista - Tema", se
    usa esa parte como titulo y el artista del prefijo.
    """
    artista = _limpiar_artista(track.artist) or track.artist.strip()
    titulo = _limpiar_titulo(track.title) or track.title.strip()

    partes = re.split(r"\s+[-–—]\s+", titulo, maxsplit=1)
    if len(partes) == 2:
        posible_artista, posible_tema = partes[0].strip(), partes[1].strip()
        a_cmp, t_cmp = _solo_letras(posible_artista), _solo_letras(artista)
        if posible_tema and a_cmp and (not t_cmp or a_cmp in t_cmp or t_cmp in a_cmp):
            return posible_artista, posible_tema

    return artista, titulo


class LrcLibClient:
    BASE = "https://lrclib.net/api"

    def __init__(self, allow_plain: bool = True, timeout: float = 8.0):
        self.allow_plain = allow_plain
        self.timeout = timeout
        self.session = requests.Session() if requests else None
        CACHE_DIR.mkdir(parents=True, exist_ok=True)

    # -- cache ---------------------------------------------------------
    def _cache_file(self, track: Track) -> Path:
        # v3: invalida caches vacias guardadas antes de limpiar titulos de YouTube
        key = f"v3|{track.artist}|{track.title}|{int(track.duration)}"
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
        return CACHE_DIR / f"{digest}.json"

    def _load_cache(self, path: Path) -> Optional[dict]:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _save_cache(self, path: Path, data: dict) -> None:
        try:
            path.write_text(json.dumps(data), encoding="utf-8")
        except OSError:
            pass

    # -- API -----------------------------------------------------------
    def _get(self, endpoint: str, params: dict) -> Optional[dict]:
        if self.session is None:
            raise RuntimeError("Falta el paquete 'requests': pip install requests")
        url = f"{self.BASE}/{endpoint}"
        res = self.session.get(
            url,
            params=params,
            headers={"User-Agent": USER_AGENT},
            timeout=self.timeout,
        )
        if res.status_code in (400, 404):
            return None
        res.raise_for_status()
        return res.json()

    def _fetch_data(self, track: Track, artist: str, title: str) -> Optional[dict]:
        """Busca (artist, title) en LRCLIB; devuelve el mejor resultado o None."""
        params = {"track_name": title}
        if artist:
            params["artist_name"] = artist
        if track.duration > 0:
            params["duration"] = int(track.duration)
        if track.album:
            params["album_name"] = track.album

        data = self._get("get", params)
        if data and (data.get("syncedLyrics") or data.get("plainLyrics")):
            return data

        # busqueda abierta como respaldo
        search_params = {"track_name": title}
        if artist:
            search_params["artist_name"] = artist
        try:
            results = self._get("search", search_params)
        except Exception:
            results = None
        if not results:
            return None

        artista_buscado = artist.lower()

        def score(item: dict) -> Tuple[int, int, float]:
            has_sync = 1 if item.get("syncedLyrics") else 0
            duration = item.get("duration") or 0
            diff = abs(float(duration) - track.duration) if track.duration else 0.0
            same_artist = (
                1
                if artista_buscado and artista_buscado in (item.get("artistName") or "").lower()
                else 0
            )
            return (has_sync, same_artist, -diff)

        best = max(results, key=score)
        if best.get("syncedLyrics") or best.get("plainLyrics"):
            return best
        return None

    # -- API publica ---------------------------------------------------
    def fetch(self, track: Track) -> Optional[Lyrics]:
        cache = self._cache_file(track)
        data = self._load_cache(cache)
        if data is None:
            data = None
            # Se prueban variantes del titulo: YouTube/browsers mandan cosas
            # como "BobbyPulidoVEVO" / "Bobby Pulido - Desvelado (Audio)".
            for artista, titulo in _variantes_busqueda(track):
                try:
                    data = self._fetch_data(track, artista, titulo)
                except Exception as exc:  # noqa: BLE001
                    print(f"[letra] error consultando '{artista} / {titulo}': {exc}", flush=True)
                    data = None
                if data:
                    break
            if data is None:
                data = {"empty": True}
            self._save_cache(cache, data)

        if data.get("empty"):
            return None

        synced = data.get("syncedLyrics") or ""
        if synced.strip():
            _, lines = parse_lrc_text(synced)
            if lines:
                return Lyrics(True, lines, "LRCLIB (sincronizada)")

        plain = data.get("plainLyrics") or ""
        if plain.strip() and self.allow_plain:
            lines = plain_lyrics_to_lines(plain, track.duration)
            if lines:
                return Lyrics(False, lines, "LRCLIB (sin tiempos)")
        return None


# ---------------------------------------------------------------------------
#  Enlace serie con el ESP32
# ---------------------------------------------------------------------------

KNOWN_USB = {
    0x303A: "Espressif (USB nativo)",
    0x10C4: "Silicon Labs CP210x",
    0x1A86: "CH340/CH341",
    0x0403: "FTDI",
    0x2341: "Arduino",
}


def describe_ports() -> List[Tuple[str, str, str, bool]]:
    if list_ports is None:
        return []
    result = []
    for p in list_ports.comports():
        description = (p.description or "").strip()
        is_usb = p.vid is not None or any(
            tag in p.device for tag in ("ttyUSB", "ttyACM", "usbserial", "cu.", "COM")
        )
        if not is_usb or description.lower() in ("", "n/a"):
            continue
        vid = f"{p.vid:04X}" if p.vid else "----"
        pid = f"{p.pid:04X}" if p.pid else "----"
        probable = p.vid in KNOWN_USB
        result.append((p.device, description, f"{vid}:{pid}", probable))
    return result


class SerialLink:
    def __init__(self, port: Optional[str], baud: int, verbose: bool = False):
        self.port = port
        self.baud = baud
        self.verbose = verbose
        self.ser = None
        self.epoch = 0
        # Callback para las lineas que manda el ESP32 (botones, RDY, PONG).
        self.on_line = None
        self._reader_stop = threading.Event()
        self._reader_thread: Optional[threading.Thread] = None
        self._write_lock = threading.Lock()

    @property
    def connected(self) -> bool:
        return self.ser is not None

    # -- deteccion -----------------------------------------------------
    def find_port(self) -> Optional[str]:
        candidates = []
        for device, description, vidpid, probable in describe_ports():
            vid = int(vidpid[:4], 16) if vidpid[:4] != "----" else None
            score = 0
            if vid in KNOWN_USB:
                score += 100
            if any(tag in device for tag in ("ttyACM", "ttyUSB", "usbserial", "COM")):
                score += 10
            text = description.lower()
            if any(tag in text for tag in ("esp32", "cp210", "ch340", "ch341", "usb serial")):
                score += 20
            if score > 0:
                candidates.append((score, device))
        if not candidates:
            return None
        candidates.sort(reverse=True)
        return candidates[0][1]

    # -- apertura ------------------------------------------------------
    def open(self) -> None:
        if serial is None:
            raise RuntimeError("Falta pyserial. Instala: pip install pyserial")
        port = self.port or self.find_port()
        if not port:
            raise RuntimeError(
                "No encuentro el ESP32. Conectalo por USB o indica --port.\n"
                "Puertos detectados:\n" + self.ports_table()
            )
        self.port = port

        self.ser = serial.Serial()
        self.ser.port = port
        self.ser.baudrate = self.baud
        self.ser.timeout = 0.2
        self.ser.write_timeout = 2
        try:
            self.ser.open()
        except Exception as exc:
            raise RuntimeError(
                f"No puedo abrir {port}: {exc}\n"
                "Comprueba el cable, que el puerto no este en uso y los "
                "permisos (grupo 'dialout')."
            ) from exc

        # evita dejar al ESP32 en modo reset
        try:
            self.ser.setDTR(False)
            self.ser.setRTS(False)
        except Exception:
            pass

        time.sleep(0.3)
        self.ser.reset_input_buffer()
        self._wait_ready()

        # Hilo que escucha al ESP32 (botones) mientras el bucle envia letras.
        self._reader_stop.clear()
        self._reader_thread = threading.Thread(
            target=self._read_loop, name="serial-reader", daemon=True
        )
        self._reader_thread.start()

        self.epoch += 1
        print(f"[USB] Conectado a {port} ({self.baud} baudios)")

    def ports_table(self) -> str:
        rows = describe_ports()
        if not rows:
            return "  (ninguno)"
        out = []
        for device, description, vidpid, probable in rows:
            mark = "  <-- parece ESP32" if probable else ""
            out.append(f"  {device:<16} {vidpid}  {description}{mark}")
        return "\n".join(out)

    def _wait_ready(self, timeout: float = 8.0) -> bool:
        deadline = time.monotonic() + timeout
        buffer = b""
        last_ping = 0.0
        while time.monotonic() < deadline:
            try:
                chunk = self.ser.read(64)
                if chunk:
                    buffer += chunk
                    if b"RDY" in buffer or b"PONG" in buffer:
                        return True
                now = time.monotonic()
                if now - last_ping > 1.0:
                    self.ser.write(b"PING\n")
                    last_ping = now
            except Exception:
                time.sleep(0.2)
        return False

    def _read_loop(self) -> None:
        """Lee lineas del ESP32 y las pasa al callback on_line."""
        while not self._reader_stop.is_set():
            ser = self.ser
            if ser is None:
                return
            try:
                raw = ser.readline()
            except Exception:
                return
            if not raw:
                continue
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            callback = self.on_line
            if callback is not None:
                try:
                    callback(line)
                except Exception:
                    pass

    # -- envio ---------------------------------------------------------
    def send(self, line: str) -> None:
        if self.ser is None:
            return
        clean = line.replace("\r", " ").replace("\n", " ")
        try:
            with self._write_lock:
                self.ser.write((clean + "\n").encode("utf-8"))
                self.ser.flush()
        except Exception as exc:
            raise ConnectionError(f"fallo al escribir en {self.port}: {exc}") from exc
        if self.verbose:
            print(f">> {clean}")

    def close(self) -> None:
        self._reader_stop.set()
        if self.ser is not None:
            try:
                self.ser.close()
            except Exception:
                pass
            self.ser = None


class SimulatedLink:
    """Muestra por consola lo que se enviaria al ESP32."""

    def __init__(self):
        self.epoch = 0
        self.on_line = None
        self.connected = True

    def open(self) -> None:
        self.epoch += 1
        print("[simulacion] Sin ESP32: se imprimen las ordenes por consola")

    def send(self, line: str) -> None:
        print(f">> {line}")

    def close(self) -> None:
        pass


# ---------------------------------------------------------------------------
#  Puente
# ---------------------------------------------------------------------------


class Bridge:
    def __init__(
        self,
        player: Player,
        link,
        lyrics_client,
        offset_ms: int = 0,
        interval: float = 0.25,
        verbose: bool = False,
        assistant=None,
    ):
        self.player = player
        self.link = link
        self.lyrics_client = lyrics_client
        self.offset_ms = offset_ms
        self.interval = interval
        self.verbose = verbose
        self.assistant = assistant

        self.current_key: Optional[Tuple[str, str]] = None
        self.lyrics: Optional[Lyrics] = None
        self.lyric_times: List[float] = []
        self.lock = threading.Lock()
        self.epoch = -1
        self.last_logged_line = None
        self.last_state_log = 0.0

    # -- utilidades ----------------------------------------------------
    def log(self, message: str) -> None:
        print(message, flush=True)

    def current_line(self, track: Track) -> str:
        with self.lock:
            lyrics = self.lyrics
            times = self.lyric_times
            if lyrics is None or not times:
                return ""
        pos = track.position + self.offset_ms / 1000.0
        idx = bisect_right(times, max(0.0, pos)) - 1
        if idx < 0:
            # Antes de la primera linea sincronizada (o en pausa al inicio):
            # se muestra la primera linea con texto para que la letra se vea.
            if not track.playing:
                for _, texto in lyrics.lines:
                    if texto.strip():
                        return texto
            return ""
        return lyrics.lines[idx][1]

    # -- botones del ESP32 ---------------------------------------------
    def _on_serial_line(self, line: str) -> None:
        """Recibe CMD:DATETIME / CMD:WEATHER / CMD:PLAYPAUSE del ESP32."""
        texto = line.strip()
        if not texto.upper().startswith("CMD:"):
            return
        comando = texto[4:].strip().upper()
        if self.assistant is not None:
            threading.Thread(
                target=self.assistant.manejar, args=(comando,), daemon=True
            ).start()
        else:
            self.log(f"[boton] {comando}")

    # -- paneles en la OLED --------------------------------------------
    def enviar_panel(self, tipo: str, campos) -> bool:
        """Manda 'D:hora|fecha' o 'W:temp|detalle|pie' al ESP32."""
        if not getattr(self.link, "connected", False):
            return False
        limpios = [
            " ".join(str(campo or "").split()).replace("|", "/")
            for campo in campos
        ]
        try:
            self.link.send(f"{tipo}:" + "|".join(limpios))
            return True
        except Exception as exc:  # noqa: BLE001
            self.log(f"[aviso] no se pudo enviar el panel: {exc}")
            return False

    def enviar_reloj(self) -> None:
        """Manda la hora al ESP32 (reloj de la pantalla de espera)."""
        tarjeta = tarjeta_datetime()
        self.enviar_panel("D", [tarjeta.principal, tarjeta.detalle, ""])

    # -- descarga de letra en segundo plano ----------------------------
    def start_fetch(self, track: Track) -> None:
        key = track.key

        def worker() -> None:
            lyrics = None
            try:
                if hasattr(self.lyrics_client, "description"):
                    print(f"[letra] {self.lyrics_client.description}", flush=True)
                lyrics = self.lyrics_client.fetch(track)
            except Exception as exc:
                print(f"[letra] error: {exc}", flush=True)

            with self.lock:
                if self.current_key != key:
                    return  # la cancion cambio mientras descargabamos
                self.lyrics = lyrics
                self.lyric_times = [t for t, _ in lyrics.lines] if lyrics else []
                if lyrics:
                    source = "sincronizada" if lyrics.synced else "sin tiempos"
                    print(
                        f"[letra] {len(lyrics.lines)} lineas, {source} "
                        f"({lyrics.source})",
                        flush=True,
                    )
                else:
                    print("[letra] no encontrada en LRCLIB", flush=True)

        threading.Thread(target=worker, daemon=True).start()

    # -- bucle principal -----------------------------------------------
    def run(self) -> None:
        self.link.on_line = self._on_serial_line
        self.link.open()
        self.epoch = self.link.epoch
        self.log("Escuchando el reproductor... (Ctrl+C para salir)")
        self.log("Botones: [HORA] [CLIMA] [PLAY/PAUSA]")

        sent: Dict[str, str] = {}
        sent_at: Dict[str, float] = {}
        mode = None

        while True:
            try:
                track = self.player.poll()
                now = time.monotonic()

                if self.link.epoch != self.epoch:
                    self.epoch = self.link.epoch
                    sent.clear()
                    sent_at.clear()
                    mode = None

                if track is None or not track.title.strip():
                    if mode != "idle" or now - sent_at.get("_idle", 0) > 30:
                        self.link.send("C:")
                        sent.clear()
                        sent_at = {"_idle": now}
                        mode = "idle"
                        self.enviar_reloj()
                        if self.last_state_log == 0 or now - self.last_state_log > 30:
                            self.log("Sin reproduccion. Mostrando el reloj.")
                            self.last_state_log = now
                    time.sleep(self.interval)
                    continue

                if mode != "track":
                    mode = "track"
                    self.log(f"Reproduciendo: {track}")

                # cambio de pista -> nueva busqueda de letra
                if track.key != self.current_key:
                    self.current_key = track.key
                    with self.lock:
                        self.lyrics = None
                        self.lyric_times = []
                    self.last_logged_line = None
                    sent.clear()
                    sent_at.clear()
                    self.start_fetch(track)

                line = self.current_line(track)
                if line != self.last_logged_line:
                    self.last_logged_line = line
                    if line:
                        self.log(f"   ♪ {line}")

                artista_visible, titulo_visible = _metadatos_visibles(track)
                state = {
                    "T": clip(titulo_visible, MAX_TITLE_CHARS),
                    "A": clip(artista_visible, MAX_ARTIST_CHARS),
                    "S": "1" if track.playing else "0",
                    "L": clip(line, MAX_LYRIC_CHARS),
                }
                for prefix, value in state.items():
                    last = sent.get(prefix)
                    stale = now - sent_at.get(prefix, 0) > 12
                    if last != value or stale:
                        self.link.send(f"{prefix}:{value}")
                        sent[prefix] = value
                        sent_at[prefix] = now

                time.sleep(self.interval)

            except KeyboardInterrupt:
                raise
            except Exception as exc:
                self.log(f"[aviso] {exc}")
                self.link.close()
                time.sleep(2.0)
                try:
                    self.link.open()
                    self.epoch = self.link.epoch
                    sent.clear()
                    sent_at.clear()
                except Exception as exc2:
                    self.log(f"[aviso] reintentando conexion: {exc2}")
                    time.sleep(2.0)


# ---------------------------------------------------------------------------
#  CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Envia la letra de la cancion que suena al ESP32 (OLED SSD1306).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Ejemplos:\n"
            "  python3 lyrics_bridge.py\n"
            "  python3 lyrics_bridge.py --port /dev/ttyUSB0\n"
            "  python3 lyrics_bridge.py --demo\n"
            "  python3 lyrics_bridge.py --offset 400\n"
            "  python3 lyrics_bridge.py --simulate --demo\n"
        ),
    )
    p.add_argument("--port", help="puerto serie (por defecto se detecta solo)")
    p.add_argument("--baud", type=int, default=115200, help="velocidad (115200)")
    p.add_argument("--list-ports", action="store_true", help="lista puertos y sale")
    p.add_argument("--player", help="nombre del reproductor para playerctl")
    p.add_argument("--demo", action="store_true", help="prueba con tools/demo.lrc")
    p.add_argument("--lrc", type=Path, help="usar un archivo .lrc local")
    p.add_argument(
        "--offset", type=int, default=0,
        help="adelanto/retraso de la letra en milisegundos (ej: 400)",
    )
    p.add_argument(
        "--no-plain", action="store_true",
        help="no usar letras sin tiempos (solo sincronizadas)",
    )
    p.add_argument(
        "--simulate", action="store_true",
        help="no abre el puerto: imprime lo que enviaria",
    )
    p.add_argument("--interval", type=float, default=0.25, help="sondeo en segundos")
    p.add_argument("--verbose", "-v", action="store_true", help="muestra cada orden")

    # --- botones: hora, clima y play/pausa ---------------------------
    p.add_argument(
        "--display",
        choices=("auto", "popup", "notification", "console"),
        default=os.environ.get("DISPLAY_MODE", "auto"),
        help="donde mostrar hora/clima (auto, popup, notification, console)",
    )
    p.add_argument(
        "--duration",
        type=int,
        default=_env_int("DISPLAY_DURATION", 10),
        help="segundos que permanece el popup (10)",
    )
    p.add_argument("--lat", type=float, default=_env_float("WEATHER_LAT"),
                   help="latitud para el clima (si no, se detecta por IP)")
    p.add_argument("--lon", type=float, default=_env_float("WEATHER_LON"),
                   help="longitud para el clima")
    p.add_argument("--place", default=os.environ.get("WEATHER_PLACE") or None,
                   help="ciudad que se muestra en el clima")
    p.add_argument(
        "--test-buttons",
        action="store_true",
        help="muestra hora y clima como si pulsaras los botones, y sale",
    )
    return p


def _env_float(name: str) -> Optional[float]:
    value = os.environ.get(name)
    if value in (None, ""):
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _env_int(name: str, default: int) -> int:
    value = os.environ.get(name)
    if value in (None, ""):
        return default
    try:
        return int(value)
    except ValueError:
        return default


def main() -> None:
    args = build_parser().parse_args()

    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(message)s",
    )

    if args.list_ports:
        print("Puertos serie detectados:")
        print(SerialLink(None, args.baud).ports_table())
        return

    # Asistente de botones: hora, clima y play/pausa.
    clima = WeatherService(
        latitude=args.lat, longitude=args.lon, place=args.place or ""
    )
    asistente = AsistenteBotones(
        mostrador=Mostrador(args.display, args.duration),
        clima=clima,
        player=args.player,
    )

    if args.test_buttons:
        asistente.manejar("DATETIME")
        asistente.manejar("WEATHER")
        return

    if args.demo and not args.lrc:
        demo = default_demo_path()
        if not demo.exists():
            die(f"No encuentro {demo}")
        args.lrc = demo

    if args.lrc and not args.lrc.exists():
        die(f"No existe el archivo {args.lrc}")

    player = make_player(args)

    if args.lrc:
        lyrics_client = FileLyrics(args.lrc)
    else:
        if requests is None:
            die("Falta el paquete 'requests': pip install requests")
        lyrics_client = LrcLibClient(allow_plain=not args.no_plain)

    link = SimulatedLink() if args.simulate else SerialLink(
        args.port, args.baud, verbose=args.verbose
    )

    bridge = Bridge(
        player=player,
        link=link,
        lyrics_client=lyrics_client,
        offset_ms=args.offset,
        interval=max(0.05, args.interval),
        verbose=args.verbose,
        assistant=asistente,
    )

    # Los paneles de hora/clima se dibujan en la OLED del ESP32; si la placa
    # no esta conectada, el asistente cae en el popup de siempre.
    asistente.enviar_panel = bridge.enviar_panel

    try:
        bridge.run()
    except KeyboardInterrupt:
        print("\nCerrando...")
    except (RuntimeError, ConnectionError) as exc:
        die(str(exc))
    finally:
        try:
            link.send("C:")
        except Exception:
            pass
        link.close()


if __name__ == "__main__":
    main()
