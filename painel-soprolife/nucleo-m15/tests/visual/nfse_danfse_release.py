"""Render and check synthetic specimens with the licensed deployment fonts."""
from __future__ import annotations

import argparse
import os
from io import BytesIO
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from pypdf import PdfReader

from app.services import nfse_danfse, nfse_documents
from tests.test_nfse_documents import ACCESS_KEY, original


def validate(fonts_dir: Path, output_dir: Path):
    node = nfse_documents.authorized_xml(original(), ACCESS_KEY, require_environment=True)
    fonts_seen = set()
    specimens = {}
    for name, watermark in (("danfse-sintetico.pdf", None),
                            ("danfse-sintetico-cancelado.pdf", "CANCELADA"),
                            ("danfse-sintetico-substituido.pdf", "SUBSTITUÍDA")):
        pdf = nfse_danfse.render(node, fonts_dir, cancelled=watermark == "CANCELADA",
                                substituted=watermark == "SUBSTITUÍDA")
        reader = PdfReader(BytesIO(pdf))
        page, = reader.pages
        if nfse_danfse.RENDERER_VERSION not in reader.metadata.creator:
            raise ValueError("Versão do renderizador ausente no PDF.")
        if tuple(map(round, (page.mediabox.width, page.mediabox.height))) != (595, 842):
            raise ValueError("O DANFSe deve ter uma página A4.")
        target = page["/Annots"][0].get_object()["/A"]["/URI"]
        if target != nfse_documents.PUBLIC_URL + ACCESS_KEY[3:]:
            raise ValueError("A anotação do QR não corresponde à chave sintética.")
        page_text = page.extract_text()
        found = {status for status in ("CANCELADA", "SUBSTITUÍDA") if status in page_text}
        if found != ({watermark} if watermark else set()):
            raise ValueError("Marca d'água divergente.")
        for font_ref in page["/Resources"]["/Font"].values():
            font = font_ref.get_object()
            descriptor = font.get("/FontDescriptor")
            if descriptor and "/FontFile2" in descriptor.get_object():
                family = font["/BaseFont"].rsplit("+", 1)[-1].lstrip("/")
                fonts_seen.add(family)
        specimens[name] = pdf

    if not {"ArialMT", "Arial-BoldMT", "MicrosoftSansSerif"} <= fonts_seen:
        raise ValueError("As três fontes exigidas devem estar incorporadas às amostras.")
    for name, pdf in specimens.items():
        with open(output_dir / name, "xb", opener=_private_open) as handle:
            handle.write(pdf)


def _private_open(path, flags):
    return os.open(path, flags, 0o600)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fonts-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        validate(args.fonts_dir.resolve(strict=True), args.output_dir.resolve(strict=True))
    except (ValueError, OSError) as exc:
        parser.exit(2, f"Validação interrompida: {exc}\n")
    print("A4, consulta pública, marca d'água e as três fontes incorporadas. Confira a impressão e a leitura do QR.")


if __name__ == "__main__":
    main()
