from __future__ import annotations

import json
from typing import Any


def _json_cookies(data: Any) -> list[dict]:
    if isinstance(data, dict):
        data = data.get("cookies") or data.get("Cookies") or []
    if not isinstance(data, list):
        return []
    return [c for c in data if isinstance(c, dict)]


def parse(text: str) -> list[tuple[str, str, str]]:
    """Devuelve [(dominio, nombre, valor)] desde Netscape o JSON de extension."""
    out: list[tuple[str, str, str]] = []
    stripped = text.strip()
    if stripped.startswith("[") or stripped.startswith("{"):
        try:
            data = json.loads(stripped)
        except ValueError:
            data = None
        if data is not None:
            for c in _json_cookies(data):
                name = c.get("name") or c.get("Name")
                if not name:
                    continue
                value = c.get("value", c.get("Value"))
                domain = str(c.get("domain") or c.get("Domain") or "")
                out.append((domain, str(name), "" if value is None else str(value)))
            if out:
                return out
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
        elif line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 7:
            out.append((parts[0], parts[5], parts[6].strip()))
    return out


def is_netscape(text: str) -> bool:
    """True si el texto ya es cookies.txt estilo Netscape (no JSON)."""
    stripped = (text or "").lstrip()
    if not stripped:
        return False
    if stripped.startswith("[") or stripped.startswith("{"):
        return False
    if stripped.startswith("# Netscape") or stripped.startswith("# HTTP Cookie File"):
        return True
    for raw in stripped.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
        parts = line.split("\t")
        if len(parts) >= 7:
            return True
    return False


def to_netscape(text: str, domain_hint: str | list[str] = "") -> str:
    """Convierte JSON (Cookie-Editor) o Netscape a cookies.txt válido para yt-dlp."""
    hints = [domain_hint] if isinstance(domain_hint, str) else list(domain_hint or [])
    hints = [h for h in hints if h]
    domain_hint = hints[0] if hints else ""
    if is_netscape(text):
        return text if text.endswith("\n") else text + "\n"

    lines = ["# Netscape HTTP Cookie File", "# SerieDash · convertido para yt-dlp"]
    stripped = (text or "").strip()
    if stripped.startswith("[") or stripped.startswith("{"):
        try:
            data = json.loads(stripped)
        except ValueError:
            data = None
        if data is not None:
            for c in _json_cookies(data):
                name = c.get("name") or c.get("Name")
                if not name:
                    continue
                value = "" if c.get("value", c.get("Value")) is None else str(
                    c.get("value", c.get("Value"))
                )
                domain = str(c.get("domain") or c.get("Domain") or domain_hint or "")
                if not domain and domain_hint:
                    domain = domain_hint
                path = str(c.get("path") or c.get("Path") or "/")
                secure = bool(c.get("secure") or c.get("Secure"))
                exp = c.get("expirationDate") or c.get("expiry") or c.get("expires") or 0
                try:
                    exp_i = int(float(exp))
                except (TypeError, ValueError):
                    exp_i = 0
                # flag TRUE si el dominio empieza por punto (incluye subdominios)
                flag = "TRUE" if domain.startswith(".") else "FALSE"
                lines.append(
                    f"{domain}\t{flag}\t{path}\t"
                    f"{'TRUE' if secure else 'FALSE'}\t{exp_i}\t{name}\t{value}"
                )
            return "\n".join(lines) + "\n"

    # Cabecera Cookie: a=b; c=d
    if "=" in stripped and "\t" not in stripped:
        doms = ["." + h.lstrip(".") for h in hints] or [".localhost"]
        for part in stripped.split(";"):
            part = part.strip()
            if "=" not in part:
                continue
            name, value = part.split("=", 1)
            for dom in doms:
                lines.append(
                    f"{dom}\tTRUE\t/\tFALSE\t0\t{name.strip()}\t{value.strip()}"
                )
        return "\n".join(lines) + "\n"

    return "\n".join(lines) + "\n"


def header(text: str, domain: str) -> str:
    seen: dict[str, str] = {}
    for dom, name, value in parse(text):
        if domain.lower() in dom.lower():
            seen[name] = f"{name}={value}"
    return "; ".join(seen.values())


def _match(dom: str, domains) -> bool:
    if not domains:
        return True
    if isinstance(domains, str):
        domains = [domains]
    low = dom.lower()
    return any(d.lower() in low for d in domains)


def count(text: str, domain: str | list[str] | None = None) -> int:
    items = parse(text)
    if domain:
        items = [i for i in items if _match(i[0], domain)]
    return len({n for _d, n, _v in items})


def domains_of(text: str) -> list[str]:
    return sorted({d.lower() for d, _n, _v in parse(text) if d})
