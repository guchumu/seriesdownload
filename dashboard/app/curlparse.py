"""Interpreta una linea cURL copiada de las DevTools.

Sirve para configurar una plataforma pegando la peticion tal cual: saca la URL,
las cabeceras y las cookies del comando, sin que el usuario tenga que ir campo
por campo.

Ejemplo valido (una sola linea, con \n escapados o reales):

    curl 'https://.../license?foo=1' -X POST \
      -H 'Content-Type: application/octet-stream' \
      -H 'Cookie: NetflixId=abc; SecureNetflixId=def' \
      --data-raw '...'
"""

from __future__ import annotations

import shlex


class CurlError(Exception):
    """El texto pegado no parece un cURL utilizable."""


def parse(text: str) -> dict:
    """Devuelve {"url", "method", "headers": {k: v}, "cookies", "has_body"}."""
    raw = (text or "").strip()
    if not raw:
        raise CurlError("Pega la linea cURL completa (clic derecho > Copy as cURL).")
    # DevTools copia con saltos de linea escapados y comillas simples.
    raw = raw.replace("\\\n", " ").replace("\r", " ").replace("\n", " ")
    if raw.lstrip().startswith("$ "):
        raw = raw.lstrip()[2:]
    if not raw.lower().startswith("curl"):
        raw = "curl " + raw
    try:
        tokens = shlex.split(raw)
    except ValueError as exc:
        raise CurlError(f"El cURL tiene comillas sin cerrar: {exc}") from exc

    url = ""
    method = ""
    headers: dict[str, str] = {}
    cookies = ""
    has_body = False

    flags_with_value = {
        "-H", "--header", "-b", "--cookie", "-X", "--request", "-A", "--user-agent",
        "-e", "--referer", "--data", "--data-raw", "--data-binary", "--data-urlencode",
        "-d", "--url", "--compressed", "-o", "--output",
    }

    i = 1 if tokens and tokens[0].lower().endswith("curl") else 0
    while i < len(tokens):
        tok = tokens[i]
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""

        if tok in ("-H", "--header") and nxt:
            name, _, value = nxt.partition(":")
            name = name.strip()
            value = value.strip()
            if name:
                if name.lower() == "cookie":
                    cookies = _merge_cookies(cookies, value)
                else:
                    headers[name] = value
            i += 2
            continue
        if tok in ("-b", "--cookie") and nxt:
            cookies = _merge_cookies(cookies, nxt)
            i += 2
            continue
        if tok in ("-X", "--request") and nxt:
            method = nxt.upper()
            i += 2
            continue
        if tok in ("-A", "--user-agent") and nxt:
            headers["User-Agent"] = nxt
            i += 2
            continue
        if tok in ("-e", "--referer") and nxt:
            headers["Referer"] = nxt
            i += 2
            continue
        if tok == "--url" and nxt:
            url = nxt
            i += 2
            continue
        if tok in ("--data", "--data-raw", "--data-binary", "--data-urlencode", "-d"):
            has_body = True
            i += 2 if nxt and not nxt.startswith("-") else 1
            continue
        if tok.startswith("-"):
            if tok in flags_with_value:
                i += 2
            else:
                i += 1
            continue
        if not url:
            url = tok
        i += 1

    if not url:
        raise CurlError("No encuentro la URL dentro del cURL.")
    if not url.lower().startswith(("http://", "https://")):
        raise CurlError("La URL del cURL no es http(s).")

    return {
        "url": url,
        "method": method or ("POST" if has_body else "GET"),
        "headers": headers,
        "cookies": cookies,
        "has_body": has_body,
    }


def _merge_cookies(current: str, extra: str) -> str:
    if not current:
        return extra.strip()
    seen = dict()
    for chunk in f"{current};{extra}".split(";"):
        name, _, value = chunk.strip().partition("=")
        if name:
            seen[name] = value
    return "; ".join(f"{k}={v}" for k, v in seen.items())
