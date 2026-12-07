from __future__ import annotations

import httpx

from . import db


def configured() -> bool:
    st = db.settings()
    return bool(st.get("telegram_token") and st.get("telegram_chat"))


async def send(text: str) -> tuple[bool, str]:
    """Envia un mensaje por Telegram. Devuelve (ok, detalle)."""
    st = db.settings()
    token = (st.get("telegram_token") or "").strip()
    chat = (st.get("telegram_chat") or "").strip()
    if not token or not chat:
        return False, "Telegram sin configurar"
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={"chat_id": chat, "text": text, "disable_web_page_preview": True},
            )
    except httpx.HTTPError as exc:
        return False, f"Error de red: {exc}"
    if r.status_code == 200 and r.json().get("ok"):
        return True, "enviado"
    return False, (r.text or "")[:300]
