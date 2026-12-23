"""Mise en forme des messages diffusés : notification push, SMS, e-mail, et texte WhatsApp prêt à publier.

Le mooré n'a pas de résumé court fiable (la traduction automatique se relit avant diffusion) :
les messages courts (push, SMS) retombent sur le français si la version mooré n'existe pas.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from . import storage
from .content_views import alert_zones, prevention_for, source_citation
from .models_content import Alert, AlertType
from .seed import get_setting

_LEVEL_EMOJI = {"jaune": "🟡", "orange": "🟠", "rouge": "🔴"}
_LEVEL_LABEL = {"fr": "NIVEAU", "en": "LEVEL", "mos": "NIVEAU"}


def _label(t: AlertType, lang: str) -> str:
    return getattr(t, f"label_{lang}", None) or t.label_fr


def _prevention_text(db: Session, alert: Alert, lang: str) -> str | None:
    items = prevention_for(db, alert.alert_type_id)
    if not items:
        return None
    return getattr(items[0], f"text_{lang}", None) or items[0].text_fr


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _first_sentence(text: str, limit: int) -> str:
    """Première phrase complète (les messages courts ne doivent pas s'arrêter au milieu d'une info)."""
    text = " ".join(text.split())
    end = text.find(". ")
    first = text[: end + 1] if 0 < end < limit else text
    return _clip(first, limit)


def _media_urls(row, lang: str) -> dict:
    f = (row.media or {}).get(lang) or {}
    return {"audio": storage.media_url(f.get("audio")), "video": storage.media_url(f.get("video"))}


def _media_links(urls: dict) -> list[tuple[str, str]]:
    """[(libellé, URL)] pour les médias présents, dans un ordre d'affichage stable."""
    links = []
    if urls.get("video"):
        links.append(("Voir la vidéo", urls["video"]))
    if urls.get("audio"):
        links.append(("Écouter l'audio", urls["audio"]))
    return links


def _section(heading: str | None, text: str | list[str] | None) -> dict | None:
    """Une section du corps d'e-mail : paragraphe(s) ou liste à puces, avec un sous-titre
    optionnel. `text` est soit un paragraphe (str), soit une liste de puces (list[str]).
    None si vide (la section n'est alors pas affichée)."""
    if not text:
        return None
    if isinstance(text, list):
        return {"heading": heading, "paragraphs": [], "bullets": [t for t in text if t]}
    return {"heading": heading, "paragraphs": [text], "bullets": []}


def _bulletin_sections(content, lang: str) -> list[dict]:
    """Casse la narration en sections lisibles (Temps observé / Prévisions / Avis et conseils)
    à partir des champs structurés du parseur -- sinon (traduction EN/mos, ou type de bulletin
    sans ces champs) le texte entier narré en une seule section, comme avant. `parsed` n'existe
    qu'en français (extrait du PDF), donc uniquement utilisé quand lang == "fr"."""
    p = content.parsed or {}
    if lang != "fr" or not (p.get("observed") or p.get("forecast")):
        text = (content.texts or {}).get(lang) or (content.texts or {}).get("fr") or ""
        return [s for s in [_section(None, text)] if s]
    sections = [s for s in [_section("Temps observé", p.get("observed")), _section("Prévisions", p.get("forecast"))] if s]
    if p.get("advice"):
        sections.append({
            "heading": "Avis et conseils agrométéorologiques",
            "paragraphs": [p["advice_intro"]] if p.get("advice_intro") else [],
            "bullets": [a for a in p["advice"] if a],
        })
    return sections


def _alert_sections(content, lang: str) -> list[dict]:
    """Même principe que `_bulletin_sections`, à partir des champs structurés d'une alerte
    (situation/évolution/risques/conseils -- voir `_alert_text_fr`). `parsed` n'existe qu'en
    français (extrait du texte source), donc uniquement utilisé quand lang == "fr"."""
    p = content.parsed or {}
    if lang != "fr" or not (p.get("situation") or p.get("evolution") or p.get("risques") or p.get("conseils")):
        text = (content.texts or {}).get(lang) or content.raw_text or ""
        return [s for s in [_section(None, text)] if s]
    sections = [s for s in [_section("Situation actuelle", p.get("situation")), _section("Évolution attendue", p.get("evolution"))] if s]
    if p.get("risques"):
        sections.append({"heading": "Risques attendus", "paragraphs": [], "bullets": [r for r in p["risques"] if r]})
    if p.get("conseils"):
        sections.append({
            "heading": "Conseils de prudence",
            "paragraphs": [p["conseils_intro"]] if p.get("conseils_intro") else [],
            "bullets": [c for c in p["conseils"] if c],
        })
    return sections


def _plain_email(heading: str, sections: list[dict], links: list[tuple[str, str]], citation: str) -> str:
    """Corps texte brut (repli pour les clients mail qui n'affichent pas le HTML)."""
    parts = []
    for sec in sections:
        chunk = ([sec["heading"].upper()] if sec["heading"] else [])
        chunk += [p.strip() for p in sec["paragraphs"] if p]
        chunk += [f"- {b.rstrip(' ;.').strip()}" for b in sec["bullets"]]
        if chunk:
            parts.append("\n".join(chunk))
    body = "\n\n".join(parts)
    lines = "\n".join(f"{label} : {url}" for label, url in links)
    return f"{heading}\n\n{body}" + (f"\n\n{lines}" if lines else "") + f"\n\n{citation}"


def _html_email(heading: str, sections: list[dict], links: list[tuple[str, str]], citation: str) -> str:
    """Email HTML : même contenu que `_plain_email`, mis en forme en sections (voir
    `SmtpEmailSender`, qui envoie les deux versions -- texte brut en repli, HTML pour les
    clients qui l'affichent)."""
    blocks = []
    for sec in sections:
        if sec["heading"]:
            blocks.append(f'<h2 style="margin:18px 0 6px;font-size:15px;color:#0D3B8C;">{sec["heading"]}</h2>')
        blocks += [f'<p style="margin:0 0 12px;line-height:1.5;">{p.strip()}</p>' for p in sec["paragraphs"] if p]
        if sec["bullets"]:
            items = "".join(f'<li style="margin-bottom:6px;line-height:1.4;">{b.rstrip(" ;.").strip()}</li>' for b in sec["bullets"])
            blocks.append(f'<ul style="margin:0 0 12px;padding-left:20px;">{items}</ul>')
    body_html = "".join(blocks)
    buttons = "".join(
        f'<a href="{url}" style="display:inline-block;margin:4px 8px 4px 0;padding:10px 18px;'
        f'background:#0D3B8C;color:#ffffff;text-decoration:none;border-radius:6px;font-size:14px;">{label}</a>'
        for label, url in links
    )
    return f"""\
<div style="font-family:Arial,Helvetica,sans-serif;max-width:600px;margin:0 auto;color:#1a1a1a;">
  <div style="background:#0D3B8C;color:#ffffff;padding:16px 20px;border-radius:8px 8px 0 0;">
    <div style="font-size:11px;letter-spacing:.5px;opacity:.85;">ANAM &middot; AGENCE NATIONALE DE LA M&Eacute;T&Eacute;OROLOGIE</div>
    <h1 style="margin:6px 0 0;font-size:19px;">{heading}</h1>
  </div>
  <div style="border:1px solid #e0e0e0;border-top:none;padding:20px;border-radius:0 0 8px 8px;">
    {body_html}
    {f'<div style="margin-top:8px;">{buttons}</div>' if buttons else ""}
    <p style="margin-top:20px;padding-top:12px;border-top:1px solid #eee;font-size:12px;color:#777;">{citation}</p>
  </div>
</div>"""


# ------------------------------------------------------------------ push / SMS / e-mail
def render(db: Session, content_type: str, content, lang: str, channel: str) -> tuple[str, str, dict]:
    """(titre, corps, données) du message pour un canal et une langue."""
    data = {"content_type": content_type, "content_id": content.id}
    citation = source_citation(db)

    if content_type == "alert":
        t = db.get(AlertType, content.alert_type_id)
        title = f"ALERTE {content.level.value.upper()} - {_label(t, lang)}"
        advice = _prevention_text(db, content, lang)
        if channel == "email":
            sections = _alert_sections(content, lang)
            # Pas de liens audio/vidéo dans l'e-mail (préférence ANAM) : voir media_info/l'app pour ça.
            data["html"] = _html_email(title, sections, [], citation)
            return title, _plain_email(title, sections, [], citation), data
        summary = _first_sentence((content.parsed or {}).get("situation") or content.raw_text, 150)
        body = f"{summary} {advice or ''}".strip()
        if channel == "sms":
            limit = int(get_setting(db, "sms.max_length") or 320)
            return title, _clip(f"ANAM {title}. {body} - ANAM", limit), data
        return title, _clip(body, 240), data

    if content_type == "bulletin":
        when = content.date_text or ""
        # `content.title` (pas un libellé générique "agrométéorologique" toujours erroné pour les 7
        # autres types, voir routers/bulletins.py) -- déjà daté, pas de libellé par type traduit en
        # anglais (repli générique, qui doit alors ajouter la date lui-même).
        generic_en = lang == "en"
        title = "ANAM bulletin" if generic_en else content.title
        if channel == "email":
            heading = f"{title} - {when}" if generic_en else title
            sections = _bulletin_sections(content, lang)
            # Pas de liens audio/vidéo dans l'e-mail (préférence ANAM) : voir media_info/l'app pour ça.
            data["html"] = _html_email(heading, sections, [], citation)
            return heading, _plain_email(heading, sections, [], citation), data
        text = {"fr": f"Le bulletin du {when} est disponible.", "en": f"The bulletin of {when} is available."}
        return title, text.get(lang, text["fr"]), data

    # avis
    title = getattr(content, f"title_{lang}", None) or content.title_fr
    body = getattr(content, f"body_{lang}", None) or content.body_fr
    if channel == "email":
        sections = [s for s in [_section(None, body)] if s]
        data["html"] = _html_email(title, sections, [], citation)
        return title, _plain_email(title, sections, [], citation), data
    return title, _clip(body, 240), data


# ------------------------------------------------------------------ kit de partage (WhatsApp)
def _bullets(items: list[str]) -> str:
    return "\n".join(f"• {i.rstrip('.')}" for i in items)


def _alert_text_fr(db: Session, alert: Alert) -> str:
    t = db.get(AlertType, alert.alert_type_id)
    zones = ", ".join(z.name for z in alert_zones(db, alert.id))
    p = alert.parsed or {}
    lines = [f"🚨 *ALERTE MÉTÉO - NIVEAU {alert.level.value.upper()}* {_LEVEL_EMOJI[alert.level.value]}",
             f"*{t.label_fr}*" + (f" · valable jusqu'au {alert.valid_until:%d/%m/%Y à %Hh%M} (UTC)" if alert.valid_until else "")]
    if zones:
        lines.append(f"📍 *Zones concernées :* {zones}")
    if p.get("situation") or p.get("evolution") or p.get("risques") or p.get("conseils"):
        if p.get("situation"):
            lines += ["", "⛈️ *Situation actuelle*", p["situation"]]
        if p.get("evolution"):
            lines += ["", "➡️ *Évolution attendue*", p["evolution"]]
        if p.get("risques"):
            lines += ["", "⚠️ *Risques attendus*", _bullets(p["risques"])]
        if p.get("conseils"):
            lines += ["", "✅ *Conseils de prudence*"] + ([p["conseils_intro"]] if p.get("conseils_intro") else []) + [_bullets(p["conseils"])]
    else:
        lines += ["", alert.raw_text.strip()]
    return "\n".join(lines)


def share_kit(db: Session, content_type: str, content) -> dict:
    """Texte formaté (gras WhatsApp avec *…*) + liens médias, par langue. Sert au partage manuel de secours
    et de modèle pour la diffusion automatique."""
    citation = source_citation(db)
    texts, media = {}, {}
    for lang in ("fr", "en", "mos"):
        urls = _media_urls(content, lang) if content_type != "advisory" else {"audio": None, "video": None}
        media[lang] = urls
        if content_type == "alert":
            if lang == "fr":
                body = _alert_text_fr(db, content)
            else:
                t = db.get(AlertType, content.alert_type_id)
                narration = (content.texts or {}).get(lang) or ""
                body = (f"🚨 *{_label(t, lang).upper()} - {_LEVEL_LABEL[lang]} {content.level.value.upper()}* "
                        f"{_LEVEL_EMOJI[content.level.value]}\n\n{narration}").strip()
        elif content_type == "bulletin":
            narration = (content.texts or {}).get(lang) or (content.texts or {}).get("fr") or ""
            # `content.title` (pas un libellé générique "agrométéorologique" toujours erroné pour les
            # 7 autres types, voir routers/bulletins.py et external_documents.py) -- déjà du bon type.
            body = f"🌦️ *{content.title}*\n\n{narration}"
        else:
            title = getattr(content, f"title_{lang}", None) or content.title_fr
            body = f"📢 *{title}*\n\n{getattr(content, f'body_{lang}', None) or content.body_fr}"
        extras = []
        if urls["video"]:
            extras.append(f"🎬 Vidéo : {urls['video']}")
        if urls["audio"]:
            extras.append(f"🎧 Audio : {urls['audio']}")
        texts[lang] = body + ("\n\n" + "\n".join(extras) if extras else "") + f"\n\n_{citation}_"
    image = storage.media_url(content.image_path) if content_type == "alert" else None
    return {"text": texts, "media": media, "image_url": image,
            "note": "Copiez le texte dans le groupe ou la chaîne WhatsApp et joignez la vidéo ou l'image. "
                    "Les liens ne sont valables que si PUBLIC_BASE_URL est renseigné."}
