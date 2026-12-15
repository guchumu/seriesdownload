"""Idiomas que se pueden elegir (casillas) para audio y subtítulos.

En BD se guardan como lista separada por comas (`series.audio`, `series.subs` y los
ajustes globales). Audio vacío o «any» = el que traiga la fuente; subtítulos vacío = ninguno.
"""

from __future__ import annotations

LANGS: list[tuple[str, str]] = [
    ("es", "Español"),
    ("en", "Inglés"),
    ("ca", "Catalán"),
    ("eu", "Euskera"),
    ("gl", "Gallego"),
    ("fr", "Francés"),
    ("de", "Alemán"),
    ("it", "Italiano"),
    ("pt", "Portugués"),
]
NOMBRES = dict(LANGS)


def parse(value: str | None) -> list[str]:
    """«es, en» → ["es", "en"]; «any» o vacío → []."""
    out: list[str] = []
    for raw in (value or "").replace(";", ",").split(","):
        code = raw.strip().lower()
        if code and code != "any" and code not in out:
            out.append(code)
    return out


def from_form(values: list[str], empty: str) -> str:
    """Casillas marcadas → texto para BD (`empty` si no hay ninguna)."""
    return ",".join(parse(",".join(str(v) for v in values))) or empty


def label(value: str | None, empty: str = "—") -> str:
    codes = parse(value)
    return ", ".join(NOMBRES.get(c, c) for c in codes) if codes else empty
