#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Hora, clima y popups para el proyecto Letras OLED.

Este módulo reutiliza la lógica del proyecto `asistente-esp32c3-botones`:
- hora y fecha local en español,
- clima actual con Open-Meteo (sin clave) y ubicación por IP,
- ventana zenity, notificación de escritorio o consola,
- control de reproducción con playerctl (play/pausa).

Lo usa `lyrics_bridge.py` cuando el ESP32 envía CMD:DATETIME, CMD:WEATHER
o CMD:PLAYPAUSE al pulsar los botones.
"""

from __future__ import annotations

import datetime as dt
import html
import logging
import os
import platform
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, replace
from typing import Optional

import requests

LOG = logging.getLogger("letras-oled.asistente")

HTTP_TIMEOUT_S = 8.0
USER_AGENT = "LetrasOLED/1.0 (ESP32 + SSD1306)"
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"

DIAS_SEMANA = (
    "lunes", "martes", "miércoles", "jueves",
    "viernes", "sábado", "domingo",
)
MESES = (
    "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
)

# Códigos WMO que devuelve Open-Meteo -> descripción en español.
WMO_ES = {
    0: "cielo despejado",
    1: "cielo mayormente despejado",
    2: "cielo parcialmente nublado",
    3: "cielo nublado",
    45: "niebla",
    48: "niebla con escarcha",
    51: "llovizna ligera",
    53: "llovizna moderada",
    55: "llovizna densa",
    56: "llovizna helada ligera",
    57: "llovizna helada densa",
    61: "lluvia ligera",
    63: "lluvia moderada",
    65: "lluvia fuerte",
    66: "lluvia helada ligera",
    67: "lluvia helada fuerte",
    71: "nieve ligera",
    73: "nieve moderada",
    75: "nieve fuerte",
    77: "granos de nieve",
    80: "chubascos ligeros",
    81: "chubascos moderados",
    82: "chubascos fuertes",
    85: "chubascos de nieve ligeros",
    86: "chubascos de nieve fuertes",
    95: "tormenta",
    96: "tormenta con granizo ligero",
    99: "tormenta con granizo fuerte",
}


# ---------------------------------------------------------------------------
#  Modelos de datos
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Tarjeta:
    titulo: str
    principal: str
    detalle: str = ""
    pie: str = ""
    icono: str = "dialog-information"


@dataclass(frozen=True)
class Location:
    latitude: float
    longitude: float
    place: str = ""


@dataclass(frozen=True)
class Weather:
    temperature: int
    apparent: Optional[int]
    code: int
    description: str
    place: str
    wind: Optional[int] = None
    stale: bool = False


# ---------------------------------------------------------------------------
#  Hora y fecha
# ---------------------------------------------------------------------------


def tarjeta_datetime(ahora: Optional[dt.datetime] = None) -> Tarjeta:
    ahora = ahora or dt.datetime.now()
    hora = ahora.strftime("%H:%M")
    fecha = (
        f"{DIAS_SEMANA[ahora.weekday()]} {ahora.day} "
        f"de {MESES[ahora.month - 1]} de {ahora.year}"
    )
    return Tarjeta(
        titulo="Hora y fecha",
        principal=hora,
        detalle=fecha,
        pie="Hora local del sistema",
        icono="clock",
    )


# ---------------------------------------------------------------------------
#  Clima: Open-Meteo + geolocalización por IP
# ---------------------------------------------------------------------------


def _parsear_ipwhois(datos: dict) -> "tuple[Optional[float], Optional[float], str]":
    if datos.get("success") is False:
        raise ValueError(datos.get("message", "respuesta no válida de ipwho.is"))
    lugar = datos.get("city") or datos.get("region") or ""
    return datos.get("latitude"), datos.get("longitude"), lugar


def _parsear_ipapi(datos: dict) -> "tuple[Optional[float], Optional[float], str]":
    if datos.get("error"):
        raise ValueError(datos.get("reason", "respuesta no válida de ipapi.co"))
    lugar = datos.get("city") or datos.get("region") or ""
    return datos.get("latitude"), datos.get("longitude"), lugar


def detectar_ubicacion_por_ip() -> Location:
    intentos = (
        ("https://ipwho.is/", _parsear_ipwhois),
        ("https://ipapi.co/json/", _parsear_ipapi),
    )
    errores = []
    for url, parser in intentos:
        try:
            respuesta = requests.get(
                url, timeout=6.0, headers={"User-Agent": USER_AGENT}
            )
            respuesta.raise_for_status()
            lat, lon, lugar = parser(respuesta.json())
            if lat is None or lon is None:
                raise ValueError("la respuesta no contiene latitud/longitud")
            ubicacion = Location(
                latitude=float(lat),
                longitude=float(lon),
                place=" ".join(str(lugar or "").split()),
            )
            LOG.info(
                "Ubicación detectada: %s (%.4f, %.4f)",
                ubicacion.place or "sin nombre",
                ubicacion.latitude,
                ubicacion.longitude,
            )
            return ubicacion
        except Exception as exc:  # noqa: BLE001
            errores.append(f"{url}: {exc}")
    raise RuntimeError(
        "No se pudo detectar la ubicación por IP. "
        "Usa --lat y --lon. " + " | ".join(errores)
    )


class WeatherService:
    """Consulta Open-Meteo y conserva una caché breve de ubicación y clima."""

    def __init__(
        self,
        latitude: Optional[float] = None,
        longitude: Optional[float] = None,
        place: str = "",
        cache_s: float = 300.0,
    ) -> None:
        self._lat = latitude
        self._lon = longitude
        self._place = (place or "").strip()
        self._cache_s = cache_s
        self._location: Optional[Location] = None
        self._weather: Optional[Weather] = None
        self._weather_at = 0.0

    def location(self) -> Location:
        if self._location is not None:
            return self._location
        if self._lat is not None and self._lon is not None:
            self._location = Location(self._lat, self._lon, self._place)
            return self._location
        detectada = detectar_ubicacion_por_ip()
        if self._place:
            detectada = Location(
                detectada.latitude, detectada.longitude, self._place
            )
        self._location = detectada
        return detectada

    def get(self, forzar: bool = False) -> Weather:
        ahora = time.monotonic()
        if (
            not forzar
            and self._weather is not None
            and (ahora - self._weather_at) < self._cache_s
        ):
            return self._weather
        try:
            clima = self._fetch()
            self._weather = clima
            self._weather_at = ahora
            return clima
        except Exception:
            if self._weather is not None:
                LOG.warning(
                    "No se pudo actualizar el clima; se usa la última lectura."
                )
                return replace(self._weather, stale=True)
            raise

    def _fetch(self) -> Weather:
        ubicacion = self.location()
        parametros = {
            "latitude": ubicacion.latitude,
            "longitude": ubicacion.longitude,
            "current": (
                "temperature_2m,apparent_temperature,weather_code,"
                "wind_speed_10m"
            ),
            "timezone": "auto",
            "forecast_days": 1,
        }
        respuesta = requests.get(
            OPEN_METEO_URL,
            params=parametros,
            timeout=HTTP_TIMEOUT_S,
            headers={"User-Agent": USER_AGENT},
        )
        respuesta.raise_for_status()
        actual = respuesta.json().get("current") or {}

        temperatura = actual.get("temperature_2m")
        codigo = actual.get("weather_code")
        if temperatura is None or codigo is None:
            raise RuntimeError("Open-Meteo no devolvió temperatura o condición")

        aparente = actual.get("apparent_temperature")
        viento = actual.get("wind_speed_10m")
        codigo_i = int(codigo)

        return Weather(
            temperature=int(round(float(temperatura))),
            apparent=int(round(float(aparente))) if aparente is not None else None,
            code=codigo_i,
            description=WMO_ES.get(codigo_i, "condiciones variables"),
            place=ubicacion.place,
            wind=int(round(float(viento))) if viento is not None else None,
        )


def tarjeta_clima(servicio: WeatherService) -> Tarjeta:
    """Tarjeta con temperatura, condición y ciudad; nunca lanza excepción."""
    try:
        clima = servicio.get()
    except Exception as exc:  # noqa: BLE001
        LOG.warning("No se pudo consultar el clima: %s", exc)
        return Tarjeta(
            titulo="Clima",
            principal="No disponible",
            detalle="No pude consultar el clima en este momento.",
            pie="Revisá la conexión a internet o usá --lat/--lon.",
            icono="weather-severe-alert",
        )

    detalle = clima.description.capitalize()
    if clima.place:
        detalle += f" · {clima.place}"

    pie_partes = []
    if (
        clima.apparent is not None
        and abs(clima.apparent - clima.temperature) >= 4
    ):
        pie_partes.append(f"Sensación térmica: {clima.apparent} °C")
    if clima.wind is not None and clima.wind >= 25:
        pie_partes.append(f"Viento: {clima.wind} km/h")
    if clima.stale:
        pie_partes.append("Última lectura disponible")

    return Tarjeta(
        titulo="Clima",
        principal=f"{clima.temperature} °C",
        detalle=detalle,
        pie=" · ".join(pie_partes),
        icono="weather-few-clouds",
    )


# ---------------------------------------------------------------------------
#  Visualización: ventana (zenity), notificación o consola
# ---------------------------------------------------------------------------


class Mostrador:
    """
    Muestra cada Tarjeta según el modo elegido:

    - popup: ventana zenity grande que se cierra sola.
    - notification: notificación de escritorio con notify-send.
    - console: solo texto en la terminal.
    - auto: popup si existe zenity; si no, notificación; si no, consola.
    """

    def __init__(self, modo: str = "auto", duracion: int = 10) -> None:
        self.modo = self._resolver_modo(modo)
        self.duracion = max(3, min(120, int(duracion)))
        self._lock = threading.Lock()
        self._proceso: Optional[subprocess.Popen] = None
        self._timer: Optional[threading.Timer] = None
        LOG.info("Visualización: %s", self.modo)

    # -- API pública ----------------------------------------------------
    def mostrar(self, tarjeta: Tarjeta) -> None:
        self._imprimir(tarjeta)
        if self.modo == "popup":
            self._mostrar_popup(tarjeta)
        elif self.modo == "notification":
            self._mostrar_notificacion(tarjeta)

    def cerrar(self) -> None:
        with self._lock:
            self._detener_popup()

    # -- interno --------------------------------------------------------
    @staticmethod
    def _resolver_modo(modo: str) -> str:
        modo = (modo or "auto").lower()
        sistema = platform.system()
        zenity = shutil.which("zenity") if sistema == "Linux" else None
        notify = shutil.which("notify-send") if sistema == "Linux" else None
        osascript = shutil.which("osascript") if sistema == "Darwin" else None

        if modo == "auto":
            if zenity:
                return "popup"
            if notify or osascript:
                return "notification"
            return "console"
        if modo == "popup" and not zenity:
            LOG.warning("zenity no está instalado; se usará una notificación.")
            modo = "notification"
        if modo == "notification" and not (notify or osascript):
            LOG.warning(
                "notify-send/osascript no están disponibles; "
                "se mostrará solo en la consola."
            )
            modo = "console"
        if modo not in {"popup", "notification", "console"}:
            LOG.warning("Modo de visualización desconocido: %s", modo)
            return "console"
        return modo

    @staticmethod
    def _imprimir(tarjeta: Tarjeta) -> None:
        print(f"\n[{tarjeta.titulo}] {tarjeta.principal}")
        if tarjeta.detalle:
            print(f"  {tarjeta.detalle}")
        if tarjeta.pie:
            print(f"  {tarjeta.pie}")
        import sys

        sys.stdout.flush()

    @staticmethod
    def _texto_pango(tarjeta: Tarjeta) -> str:
        lineas = [
            '<span size="40000" weight="bold">'
            f"{html.escape(tarjeta.principal, quote=False)}</span>"
        ]
        if tarjeta.detalle:
            lineas.append(
                '<span size="15000">'
                f"{html.escape(tarjeta.detalle, quote=False)}</span>"
            )
        if tarjeta.pie:
            lineas.append(
                '<span size="11000">'
                f"{html.escape(tarjeta.pie, quote=False)}</span>"
            )
        return "\n".join(lineas)

    def _mostrar_popup(self, tarjeta: Tarjeta) -> None:
        comando = [
            "zenity", "--info",
            f"--title={tarjeta.titulo}",
            f"--text={self._texto_pango(tarjeta)}",
            "--width=560", "--height=300",
            "--no-wrap", "--ok-label=Cerrar",
        ]
        with self._lock:
            self._detener_popup()
            try:
                self._proceso = subprocess.Popen(
                    comando,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except OSError as exc:
                LOG.warning("No se pudo abrir zenity: %s", exc)
                self.modo = "notification"
                self._mostrar_notificacion(tarjeta)
                return
            self._timer = threading.Timer(self.duracion, self._cerrar_popup)
            self._timer.daemon = True
            self._timer.start()

    def _cerrar_popup(self) -> None:
        with self._lock:
            self._detener_popup()

    def _detener_popup(self) -> None:
        """Debe llamarse con self._lock tomado."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        proceso = self._proceso
        self._proceso = None
        if proceso is None or proceso.poll() is not None:
            return
        proceso.terminate()
        try:
            proceso.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            proceso.kill()

    def _mostrar_notificacion(self, tarjeta: Tarjeta) -> None:
        cuerpo = "\n".join(
            parte for parte in (tarjeta.detalle, tarjeta.pie) if parte
        )
        sistema = platform.system()
        if sistema == "Linux":
            notify = shutil.which("notify-send")
            if not notify:
                return
            comando = [
                notify,
                "--app-name=Letras OLED",
                f"--expire-time={self.duracion * 1000}",
                f"--icon={tarjeta.icono}",
                tarjeta.titulo,
                cuerpo,
            ]
        elif sistema == "Darwin":
            osascript = shutil.which("osascript")
            if not osascript:
                return
            titulo = tarjeta.titulo.replace('"', '\\"')
            texto = cuerpo.replace('"', '\\"').replace("\n", " ")
            comando = [
                osascript, "-e",
                f'display notification "{texto}" with title "{titulo}"',
            ]
        else:
            return
        try:
            subprocess.run(
                comando, capture_output=True, timeout=5.0, check=False
            )
        except Exception as exc:  # noqa: BLE001
            LOG.debug("No se pudo mostrar la notificación: %s", exc)


# ---------------------------------------------------------------------------
#  Puente entre los botones del ESP32 y el PC
# ---------------------------------------------------------------------------


class AsistenteBotones:
    """Traduce CMD:DATETIME / CMD:WEATHER / CMD:PLAYPAUSE a acciones."""

    def __init__(
        self,
        mostrador: Optional[Mostrador] = None,
        clima: Optional[WeatherService] = None,
        player: Optional[str] = None,
        enviar_panel=None,
    ) -> None:
        self.mostrador = mostrador or Mostrador()
        self.clima = clima or WeatherService()
        self.player = player
        # Callback (tipo, campos) -> bool: manda el panel a la OLED.
        self.enviar_panel = enviar_panel

    def manejar(self, comando: str) -> None:
        comando = (comando or "").strip().upper()
        if comando == "DATETIME":
            self._presentar(tarjeta_datetime(), "D")
        elif comando == "WEATHER":
            self._presentar(tarjeta_clima(self.clima), "W")
        elif comando == "PLAYPAUSE":
            self.alternar_reproduccion()
        else:
            LOG.debug("Comando de botón desconocido: %s", comando)

    def _presentar(self, tarjeta: Tarjeta, tipo: str) -> None:
        """
        Muestra la tarjeta en la OLED (tipo "D" hora o "W" clima). Si no hay
        placa conectada, cae en el popup/notificación/consola de siempre.
        """
        if self.enviar_panel is not None:
            try:
                if self.enviar_panel(
                    tipo, [tarjeta.principal, tarjeta.detalle, tarjeta.pie]
                ):
                    Mostrador._imprimir(tarjeta)
                    return
            except Exception as exc:  # noqa: BLE001
                LOG.warning("No se pudo enviar el panel a la OLED: %s", exc)
        self.mostrador.mostrar(tarjeta)

    def alternar_reproduccion(self) -> None:
        if not shutil.which("playerctl"):
            LOG.warning("playerctl no está instalado; no puedo pausar la música.")
            return
        cmd = ["playerctl"]
        if self.player:
            cmd += ["--player", self.player]
        cmd.append("play-pause")
        try:
            res = subprocess.run(
                cmd, capture_output=True, text=True, timeout=4.0, check=False
            )
            if res.returncode != 0:
                detalle = (res.stderr or res.stdout or "").strip()
                LOG.warning("playerctl play-pause falló: %s", detalle)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("No se pudo controlar la reproducción: %s", exc)
