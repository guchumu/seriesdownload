from __future__ import annotations

import json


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
            if isinstance(data, dict):
                data = data.get("cookies") or data.get("Cookies") or []
            for c in data if isinstance(data, list) else []:
                if not isinstance(c, dict):
                    continue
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
