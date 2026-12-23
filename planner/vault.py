"""Chiffrement authentifié (AES-256-GCM). Tout ce qui est déposé ici est chiffré AVANT l'envoi, sur le PC.
Un fichier modifié, tronqué, ou mis à la place d'un autre est refusé."""
import base64
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"PLN1"


class VaultError(Exception):
    """Clé absente ou mauvaise, ou contenu modifié."""


def new_key():
    return base64.b64encode(AESGCM.generate_key(256)).decode()


class Vault:
    def __init__(self, key):
        try:
            raw = base64.b64decode(key or "", validate=True)
        except ValueError:
            raw = b""
        if len(raw) != 32:
            raise VaultError("clé de chiffrement absente ou mal copiée")
        self._aes = AESGCM(raw)

    def __repr__(self):
        return "Vault(<masqué>)"

    def seal(self, data, purpose):
        """purpose : à quoi sert ce contenu. Il est vérifié à l'ouverture (pas d'échange entre deux fichiers)."""
        nonce = os.urandom(12)
        return MAGIC + nonce + self._aes.encrypt(nonce, data, purpose.encode())

    def open(self, blob, purpose):
        if blob[:4] != MAGIC:
            raise VaultError("contenu chiffré illisible")
        try:
            return self._aes.decrypt(blob[4:16], blob[16:], purpose.encode())
        except InvalidTag:
            raise VaultError("contenu chiffré modifié, ou mauvaise clé") from None
