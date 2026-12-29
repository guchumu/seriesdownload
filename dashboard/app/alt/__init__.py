"""Camino alternativo: torrents (WolfTorrent) y eD2k (HispaShare).

Módulo independiente del flujo de streaming (Atresplayer/RTVE/Mitele): lee
novedades y búsquedas de las dos webs, permite seguirlas y prepara los enlaces
para conectarlos más adelante con Transmission o eMule/aMule.
"""

from .models import Item, Link, Release

__all__ = ["Item", "Link", "Release"]
