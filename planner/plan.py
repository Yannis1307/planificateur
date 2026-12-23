"""Règles du planning (sans réseau) : ordre des vidéos, dates, « 1 par jour », jamais deux fois.

Une vidéo (dans state.json) a un statut :
  planned     dans le stock GitHub, avec sa date prévue
  publishing  demande de publication partie, résultat pas encore connu (voir « attempt »)
  published   publiée (media_id, link, published_at) : ne repart JAMAIS
  failed      mise de côté : Instagram a refusé le fichier plusieurs fois (voir « error »)
"""
import datetime as dt
import re
from zoneinfo import ZoneInfo

PARIS = ZoneInfo("Europe/Paris")
OPEN = ("planned", "publishing")
WEEKDAYS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")


def natural(name):
    """Ordre des noms « humain » : 2 avant 10."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p.casefold()) for p in re.split(r"(\d+)", name) if p]


def queue(state):
    """Vidéos à publier, dans l'ordre des noms."""
    return sorted((v for v in state["videos"] if v["status"] in OPEN), key=lambda v: natural(v["name"]))


def find(state, video_id):
    return next((v for v in state["videos"] if v["id"] == video_id), None)


def in_progress(state):
    """La vidéo dont on ne connaît pas encore le résultat, s'il y en a une."""
    return next((v for v in state["videos"] if v["status"] == "publishing"), None)


def published_on(state, day):
    """Vidéo déjà publiée ce jour-là (heure de Paris), sinon None."""
    return next((v for v in state["videos"] if v["status"] == "published" and v["published_day"] == day.isoformat()),
                None)


def start_date(account):
    return dt.date.fromisoformat(account["start_date"])


def moment(account, day):
    """Heure de publication ce jour-là (avec le fuseau de Paris)."""
    hour, minute = (int(x) for x in account["publish_at"].split(":"))
    return dt.datetime(day.year, day.month, day.day, hour, minute, tzinfo=PARIS)


def closing(account, day):
    """Après cette heure, une exécution en retard ne publie plus : ce sera pour le lendemain."""
    return dt.datetime(day.year, day.month, day.day, 23, 30, tzinfo=PARIS)


def set_dates(state, first_day, keep=True):
    """Une vidéo par jour, dans l'ordre des noms, à partir de first_day.
    keep=True : une date déjà donnée n'est jamais avancée, seulement repoussée. Un jour manqué décale donc toute
    la suite d'un jour : jamais deux vidéos le même jour."""
    day = first_day
    for video in queue(state):
        if keep and video.get("date"):
            day = max(day, dt.date.fromisoformat(video["date"]))
        video["date"] = day.isoformat()
        day += dt.timedelta(days=1)


def first_free_day(state, account, now):
    """Premier jour possible pour une vidéo qu'on ajoute maintenant."""
    today = now.date()
    late = now >= moment(account, today) - dt.timedelta(minutes=10)
    waiting = any(v.get("date") and v["date"] <= today.isoformat() for v in queue(state))
    if published_on(state, today) or (late and not waiting):
        today += dt.timedelta(days=1)
    return max(today, start_date(account))


def day_text(day):
    if isinstance(day, str):
        day = dt.date.fromisoformat(day)
    return f"{WEEKDAYS[day.weekday()]} {day:%d/%m}"
