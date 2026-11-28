"""Abre o laboratório Pix só para leitura do monitor (CLI). Nunca em prod."""
from __future__ import annotations


def open_lab(settings):
    from ..pix_lab.persistent import PersistentPixLab
    from ..pix_lab.postgres import LabDatabase
    if settings.env == "prod":
        raise RuntimeError("pix_lab_forbidden_in_prod")
    return PersistentPixLab(LabDatabase(settings.pix_lab_database_url.get_secret_value()),
                            settings.pix_lab_signing_key.get_secret_value().encode())
