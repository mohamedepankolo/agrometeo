class BulletinFormatError(Exception):
    """Levée par un parseur de type (voir `parsers/`) quand le texte extrait ne correspond pas à la
    structure attendue pour ce type -- utilisée à la fois pour écarter un document scrapé incohérent
    (garde-fou) et pour répondre une 422 côté `POST /bulletins` quand le type choisi ne correspond pas
    au contenu du PDF chargé."""
