"""Synthetic XML, PDF, worker reconciliation and fiscal read permissions."""
import base64
import gzip
import json
from hashlib import sha256
from io import BytesIO
from uuid import uuid4

from alembic import command
from pypdf import PdfReader
import pytest
from sqlalchemy import create_engine, inspect, select, update

from app.config import Settings, get_settings
from app.models import AuditLog, DpsNumberAllocation, FiscalArtifact, FiscalDocument
from app.services.nfse_national.artifacts import write_artifact
from app.services import nfse_danfse as danfse, nfse_documents as documents
from app.services.nfse_national.wire import WireFormatError, decode_nfse_document_response
from tests.test_nfse_m66_production_command_center import (
    ACCESS_KEY, GOOD_NAME, MANUAL_KEY, _methods, envelope, prod_env, spool, worker, world,
)
from tests.test_nfse_migrations import config as alembic_config, postgres_url


def original(key=ACCESS_KEY):
    return f"""<?xml version="1.0" encoding="UTF-8"?>\r
<NFSe xmlns="http://www.sped.fazenda.gov.br/nfse" versao="1.01">
 <infNFSe Id="{key}">
  <xLocEmi>Rio de Janeiro</xLocEmi><xLocPrestacao>Rio de Janeiro</xLocPrestacao>
  <nNFSe>42</nNFSe><xTribNac>Serviços sintéticos</xTribNac>
  <ambGer>2</ambGer><cStat>100</cStat><dhProc>2026-09-16T12:05:06-03:00</dhProc>
  <emit><CNPJ>00000000000000</CNPJ><xNome>Prestador Sintético</xNome>
   <enderNac><cMun>3304557</cMun><UF>RJ</UF></enderNac></emit>
  <valores><vBC>220.00</vBC><pAliqAplic>2.00</pAliqAplic><vISSQN>4.40</vISSQN><vLiq>220.00</vLiq></valores>
  <IBSCBS><cLocalidadeIncid>3304557</cLocalidadeIncid><valores><vBC>220.00</vBC>
   <uf><pIBSUF>0.10</pIBSUF><pAliqEfetUF>0.10</pAliqEfetUF></uf>
   <mun><pIBSMun>0.00</pIBSMun></mun><fed><pCBS>0.90</pCBS></fed></valores>
   <totCIBS><vTotNF>220.00</vTotNF><gIBS><vIBSTot>0.22</vIBSTot></gIBS>
   <gCBS><vCBS>1.98</vCBS></gCBS></totCIBS></IBSCBS>
  <DPS><infDPS><tpAmb>1</tpAmb><dhEmi>2026-09-16T12:05:04-03:00</dhEmi>
   <serie>00001</serie><nDPS>7</nDPS><dCompet>2026-09-16</dCompet><tpEmit>1</tpEmit><cLocEmi>3304557</cLocEmi>
   <prest><regTrib><opSimpNac>3</opSimpNac><regApTribSN>1</regApTribSN></regTrib></prest>
   <toma><xNome>Tomador Sintético</xNome></toma>
   <serv><locPrest><cLocPrestacao>3304557</cLocPrestacao></locPrest>
    <cServ><cTribNac>040503</cTribNac><xDescServ><![CDATA[Serviço & teste <script>alert(1)</script>]]></xDescServ></cServ></serv>
   <valores><vServPrest><vServ>220.00</vServ></vServPrest><trib><tribMun><tribISSQN>1</tribISSQN>
    <tpRetISSQN>1</tpRetISSQN></tribMun><totTrib><pTotTribSN>6.00</pTotTribSN></totTrib></trib></valores>
   <IBSCBS><finNFSe>0</finNFSe><cIndOp>000001</cIndOp><indDest>0</indDest>
    <valores><trib><gIBSCBS><CST>000</CST><cClassTrib>000001</cClassTrib></gIBSCBS></trib></valores></IBSCBS>
  </infDPS></DPS>
 </infNFSe>
</NFSe>\r
""".encode()


def xml_envelope(key=ACCESS_KEY, *, raw=None):
    body = json.loads(envelope(key))
    body["nfseXmlGZipB64"] = base64.b64encode(gzip.compress(raw or original(key))).decode()
    return json.dumps(body).encode()


def event_envelope(key, code):
    xml = f"""<evento xmlns="http://www.sped.fazenda.gov.br/nfse">
<infEvento Id="EVT{key}{code}001"><nSeqEvento>001</nSeqEvento>
<pedRegEvento><infPedReg><tpAmb>1</tpAmb><chNFSe>{key}</chNFSe><e{code}/></infPedReg></pedRegEvento>
</infEvento><Signature xmlns="http://www.w3.org/2000/09/xmldsig#"/></evento>""".encode()
    return json.dumps({"tipoAmbiente": 1, "eventoXmlGZipB64": base64.b64encode(gzip.compress(xml)).decode()}).encode()


def file_routes(client, auth, doc_id):
    prefix = f"/api/v1/fiscal/documentos/{doc_id}"
    result = client.get(prefix + "/arquivos", headers=auth("gestor"))
    assert result.status_code == 200
    xml = next(item for item in result.json()["itens"] if item["kind"] == "nfse_xml")
    return xml, prefix + f"/arquivos/{xml['id']}/conteudo"


def request_check(client, auth, worker, doc_id):
    route = f"/api/v1/fiscal/producao/documentos/{doc_id}/solicitar-reconciliacao"
    response = client.post(route, headers=auth("gestor"), json={"idempotency_key": str(uuid4())})
    assert response.status_code == 202, response.text
    return worker["run"](response.json()["id"], "reconcile")


def test_issue_archives_exact_bytes_and_routes_are_private(worker, client, auth, db, monkeypatch, tmp_path):
    monkeypatch.delenv("M15_NFSE_DANFSE_ENABLED", raising=False)
    missing_fonts = tmp_path / "missing-fonts"
    monkeypatch.setenv("M15_NFSE_DANFSE_FONTS_DIR", str(missing_fonts))
    assert Settings().nfse_danfse_enabled is False
    settings = get_settings()
    monkeypatch.setattr(settings, "nfse_danfse_enabled", False)
    monkeypatch.setattr(settings, "nfse_danfse_fonts_dir", missing_fonts)
    request = worker["confirm"]()
    worker["sefin"]["queue"] = [(201, xml_envelope())]
    report = worker["run"](request["id"])
    assert report["fiscal_validity"] and _methods(worker["sefin"]) == ["POST"]
    doc_id = request["document_id"]
    xml, path = file_routes(client, auth, doc_id)
    assert xml["sha256"] == sha256(original()).hexdigest()
    artifact = db.get(FiscalArtifact, xml["id"])
    assert not artifact.storage_relative_path
    assert gzip.decompress(artifact.xml_gzip) == original()
    assert len(artifact.xml_gzip) < len(original())
    db.rollback()
    assert client.get(path).status_code == 401
    assert client.get(path, headers=auth("leitura")).status_code == 403
    with worker["maker"]() as session:
        another = documents.find_by_key(session, MANUAL_KEY)
    assert client.get(path.replace(doc_id, another), headers=auth("gestor")).status_code == 404
    result = client.get(path + "?visualizar=true", headers=auth("gestor"))
    assert result.content == original() and result.headers["x-content-type-options"] == "nosniff"
    assert "no-store" in result.headers["cache-control"]
    assert "attachment" in result.headers["content-disposition"]
    assert client.get(path, headers=auth("gestor")).content == original()
    audit = db.scalars(select(AuditLog).where(AuditLog.acao == "fiscal.artifact_viewed")).one()
    assert audit.detalhes == {"tipo": "nfse_xml", "sha256": xml["sha256"]}
    db.rollback()
    assert client.get("/api/v1/fiscal/status", headers=auth("gestor")).json()["danfse_enabled"] is False
    pdf_path = f"/api/v1/fiscal/documentos/{doc_id}/danfse"
    assert client.get(pdf_path, headers=auth("leitura")).status_code == 403
    blocked = client.get(pdf_path, headers=auth("gestor"))
    assert blocked.status_code == 503
    assert blocked.json()["erro"]["mensagem"]["codigo"] == "danfse_disabled"
    monkeypatch.setenv("M15_NFSE_DANFSE_ENABLED", "true")
    # Keep the cached settings object that signed the test session.
    monkeypatch.setattr(settings, "nfse_danfse_enabled", Settings().nfse_danfse_enabled)
    assert client.get("/api/v1/fiscal/status", headers=auth("gestor")).json()["danfse_enabled"] is True
    unavailable = client.get(pdf_path, headers=auth("gestor"))
    assert unavailable.status_code == 409
    assert unavailable.json()["erro"]["mensagem"]["codigo"] == "danfse_fonts_unavailable"
    monkeypatch.setattr(danfse, "_fonts", lambda _: ("Helvetica", "Helvetica-Bold", "Helvetica"))
    result = client.get(pdf_path, headers=auth("gestor"))
    assert result.status_code == 200
    assert result.headers["content-disposition"].startswith("attachment;")
    inline = client.get(pdf_path + "?visualizar=true", headers=auth("gestor"))
    assert inline.status_code == 200
    assert inline.headers["content-disposition"].startswith("inline;")
    for pdf in (result, inline):
        assert pdf.headers["cache-control"] == "private, no-store"
    reader = PdfReader(BytesIO(result.content))
    assert danfse.RENDERER_VERSION in reader.metadata.creator
    page, = reader.pages
    assert tuple(map(round, (page.mediabox.width, page.mediabox.height))) == (595, 842)
    content = page.extract_text()
    for fragment in ("DANFSe v2.0", ACCESS_KEY[3:], "TRIBUTAÇÃO IBS / CBS", "R$ 220,00", "Tomador Sintético", "Rio de Janeiro / RJ"):
        assert fragment in content
    assert page["/Annots"][0].get_object()["/A"]["/URI"] == documents.PUBLIC_URL + ACCESS_KEY[3:]
    generated = db.scalars(select(AuditLog).where(AuditLog.acao == "fiscal.danfse_generated")).all()
    assert {row.detalhes["modo"] for row in generated} == {"baixar", "visualizar"}
    assert all(row.detalhes["renderizador"] == danfse.RENDERER_VERSION and
               row.detalhes["sha256"] == xml["sha256"] for row in generated)
    assert [row.id for row in db.scalars(select(FiscalArtifact).where(
        FiscalArtifact.document_id == doc_id, FiscalArtifact.kind.in_(("nfse_xml", "danfse_pdf"))))] == [xml["id"]]


@pytest.mark.parametrize("flags, allowed", [
    (0, True), (8, True), (2, False), (4, False), (0x108, False), (0x208, False), (0x4000, False),
])
def test_danfse_checks_embedding_and_subsetting_permissions(flags, allowed):
    assert danfse._embedding_permitted(b"\x00" * 8 + flags.to_bytes(2, "big")) is allowed
    assert not danfse._embedding_permitted(b"\x00" * 9)


def test_search_matches_archived_number_key_patient_and_emission_period(worker, db, client, auth, monkeypatch, tmp_path):
    settings = get_settings()
    monkeypatch.setattr(settings, "nfse_danfse_enabled", False)
    monkeypatch.setattr(settings, "nfse_danfse_fonts_dir", tmp_path / "fontes-ainda-nao-licenciadas")

    def fonts_must_remain_unused(*args):
        pytest.fail("Pesquisa, HTML e XML não devem carregar fontes do DANFSe.")

    monkeypatch.setattr(danfse, "_fonts", fonts_must_remain_unused)
    request = worker["confirm"]()
    worker["sefin"]["queue"] = [(201, xml_envelope())]
    worker["run"](request["id"])
    imported_id = documents.find_by_key(db, MANUAL_KEY)
    db.rollback()
    worker["sefin"]["queue"] = [(200, xml_envelope("NFS" + MANUAL_KEY))]
    assert request_check(client, auth, worker, imported_id)["status"] == "reconciled"
    route = "/api/v1/fiscal/producao/documentos/pesquisar"
    headers = auth("gestor")
    assert client.post(route, json={"numero": "42"}).status_code == 401
    assert client.post(route, json={"numero": "42"}, headers=auth("leitura")).status_code == 403
    assert client.post(route, json={}, headers=headers).status_code == 422
    assert client.post(route, json={"de": "2026-09-17", "ate": "2026-09-15"}, headers=headers).status_code == 422
    filters = {"numero": "00042", "paciente": GOOD_NAME, "de": "2026-09-16", "ate": "2026-09-16"}
    response = client.post(route, json=filters, headers=headers)
    assert response.status_code == 200 and response.headers["cache-control"] == "private, no-store"
    assert {row["id"] for row in response.json()["itens"]} == {request["document_id"], imported_id}
    assert {row["emissao"] for row in response.json()["itens"]} == {"2026-09-16"}
    assert GOOD_NAME not in response.text
    assert client.post(route, json={**filters, "ate": "2026-09-17", "de": "2026-09-17"},
                       headers=headers).json()["itens"] == []
    by_key = client.post(route, json={"chave": MANUAL_KEY}, headers=headers).json()["itens"]
    assert [row["id"] for row in by_key] == [imported_id]
    prefix = f"/api/v1/fiscal/documentos/{imported_id}"
    html = client.get(prefix + "/visualizacao", headers=headers)
    assert html.status_code == 200 and html.json()["chave"] == MANUAL_KEY
    assert html.headers["cache-control"] == "private, no-store"
    artifact, download = file_routes(client, auth, imported_id)
    xml = client.get(download, headers=headers)
    assert xml.content == original("NFS" + MANUAL_KEY)
    assert sha256(xml.content).hexdigest() == artifact["sha256"]
    for suffix in ("/danfse", "/danfse?visualizar=true"):
        blocked = client.get(prefix + suffix, headers=headers)
        assert blocked.status_code == 503
        assert blocked.json()["erro"]["mensagem"]["codigo"] == "danfse_disabled"
    from app.services import nfse_search
    monkeypatch.setattr(nfse_search, "PAGE_SIZE", 1)
    first = client.post(route, json=filters, headers=headers).json()
    second = client.post(route, json={**filters, "cursor": first["proximo"]}, headers=headers).json()
    assert first["itens"] != second["itens"] and second["proximo"] is None
    audits = db.scalars(select(AuditLog).where(AuditLog.acao == "fiscal.nfse_archive_searched")).all()
    assert audits and all(set(row.detalhes) == {"total"} for row in audits)
    assert _methods(worker["sefin"]) == ["POST", "GET"]


def test_pdf_gate_also_hides_and_blocks_a_stored_danfse(worker, db, client, auth, monkeypatch, tmp_path):
    settings = get_settings()
    monkeypatch.setattr(settings, "nfse_danfse_enabled", False)
    monkeypatch.setattr(settings, "nfse_fiscal_artifacts_dir", tmp_path / "private" / "artifacts")
    doc_id = documents.find_by_key(db, MANUAL_KEY)
    attempt = documents.authorized_attempt(db, doc_id)
    root = settings.resolved_fiscal_artifacts_storage_dir()
    pdf = b"%PDF-SINTETICO"
    stored = write_artifact(root, document_id=doc_id, attempt_id=attempt.id, kind="danfse_pdf", data=pdf)
    artifact = FiscalArtifact(document_id=doc_id, attempt_id=attempt.id, kind="danfse_pdf",
                              storage_relative_path=str(stored.relative_path), sha256=stored.sha256,
                              size_bytes=stored.size_bytes, created_by=attempt.actor_id)
    db.add(artifact)
    db.commit()
    listing = f"/api/v1/fiscal/documentos/{doc_id}/arquivos"
    download = f"{listing}/{artifact.id}/conteudo"
    db.rollback()
    assert client.get(listing, headers=auth("gestor")).json()["itens"] == []
    assert client.get(download, headers=auth("gestor")).status_code == 503
    monkeypatch.setattr(settings, "nfse_danfse_enabled", True)
    assert client.get(download, headers=auth("gestor")).content == pdf


def test_visual_reads_verified_archives_without_disclosing_cpf_or_storing_html(worker, db, client, auth):
    raw = original().replace(b"<toma><xNome>", b"<toma><CPF>00045678900</CPF><xNome>")
    raw = raw.replace(b"<CNPJ>00000000000000</CNPJ>", b"<CNPJ>00ABC000000000</CNPJ>")
    request = worker["confirm"]()
    worker["sefin"]["queue"] = [(201, xml_envelope(raw=raw))]
    worker["run"](request["id"])
    doc_id = request["document_id"]
    archive, download = file_routes(client, auth, doc_id)
    assert archive["arquivado"] is True
    db.rollback()
    route = f"/api/v1/fiscal/documentos/{doc_id}/visualizacao"
    assert client.get(route).status_code == 401
    assert client.get(route, headers=auth("leitura")).status_code == 403
    empty = documents.find_by_key(db, MANUAL_KEY)
    db.rollback()
    assert client.get(route.replace(doc_id, empty), headers=auth("gestor")).status_code == 404
    response = client.get(route, headers=auth("gestor"))
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    payload = response.json()
    assert payload["situacao"] == "issued"
    assert payload["numero"] == "42" and payload["competencia"] == "16/09/2026"
    assert payload["emissao"] == "16/09/2026 às 12:05:06"
    assert payload["tomador"]["CPF"] == "***.456.789-**"
    assert "00045678900" not in response.text
    assert payload["prestador"]["nome"] == "Prestador Sintético"
    assert payload["prestador"]["CNPJ"] == "00.ABC.000/0000-00"
    assert payload["classificacao"]["Local da prestação"] == "Rio de Janeiro"
    assert "<script>alert(1)</script>" in payload["servico"]  # rendered as text by the client
    assert payload["liquido"] == "R$ 220,00"
    assert payload["tributos"]["ISSQN apurado"] == "R$ 4,40"
    assert payload["tributos"]["IBS apurado"] == "R$ 0,22"
    assert payload["tributos"]["CBS apurada"] == "R$ 1,98"
    assert payload["consulta"] == documents.PUBLIC_URL + ACCESS_KEY[3:]
    assert payload["qr"] and all(len(row) == len(payload["qr"]) and set(row) <= {"0", "1"} for row in payload["qr"])
    audit = db.scalars(select(AuditLog).where(AuditLog.acao == "fiscal.nfse_visual_viewed")).one()
    assert audit.detalhes == {"tipo": "nfse_xml", "sha256": archive["sha256"]}
    assert [item.id for item in documents.xml_rows(db, doc_id)] == [archive["id"]]
    db.rollback()
    assert client.get(download, headers=auth("gestor")).content == raw
    assert _methods(worker["sefin"]) == ["POST"]


def test_import_is_recovered_by_key_without_fonts_dps_or_duplicate(worker, db, client, auth, monkeypatch):
    monkeypatch.delenv("M15_NFSE_DANFSE_FONTS_DIR", raising=False)
    monkeypatch.setenv("M15_NFSE_DANFSE_ENABLED", "false")
    settings = get_settings()
    monkeypatch.setattr(settings, "nfse_danfse_enabled", False)
    monkeypatch.setattr(settings, "nfse_danfse_fonts_dir", None)
    path = "/api/v1/fiscal/producao/documentos/por-chave"
    assert client.post(path, json={"chave": MANUAL_KEY}, headers=auth("leitura")).status_code == 403
    response = client.post(path, json={"chave": MANUAL_KEY}, headers=auth("gestor"))
    assert response.status_code == 200
    doc_id = response.json()["id"]
    worker["sefin"]["queue"] = [(200, xml_envelope("NFS" + MANUAL_KEY))] * 2
    for _ in range(2):
        result = request_check(client, auth, worker, doc_id)
        assert result["status"] == "reconciled" and not result["provider_post_count"]
    assert _methods(worker["sefin"]) == ["GET", "GET"]
    assert not db.get(DpsNumberAllocation, doc_id)
    assert len(documents.xml_rows(db, doc_id)) == 1
    db.rollback()
    xml, download = file_routes(client, auth, doc_id)
    assert xml["sha256"] == sha256(original("NFS" + MANUAL_KEY)).hexdigest()
    assert client.get(download, headers=auth("gestor")).content == original("NFS" + MANUAL_KEY)
    worker["sefin"]["queue"] = [(404, b"{}")]
    assert request_check(client, auth, worker, doc_id)["status"] == "uncertain"
    assert db.get(FiscalDocument, doc_id).state == "issued"
    assert len(documents.xml_rows(db, doc_id)) == 1


def test_known_key_rejects_mismatched_response_and_audits_linked_event(worker, client, auth, db):
    request = worker["confirm"]()
    worker["sefin"]["queue"] = [(201, xml_envelope())]
    worker["run"](request["id"])
    doc_id = request["document_id"]
    url = f"/api/v1/fiscal/producao/documentos/{doc_id}/observacao-portal"
    observed = client.post(url, json={"status": "substituida"}, headers=auth("gestor"))
    assert observed.json()["comparison"] == "conferir_evento_vinculado"
    assert not documents.confirmed_event(db, doc_id)
    db.rollback()
    visual = f"/api/v1/fiscal/documentos/{doc_id}/visualizacao"
    preview = client.get(visual, headers=auth("gestor")).json()
    assert preview["situacao"] == "issued"
    assert preview["comparacao_portal"] == "conferir_evento_vinculado"
    worker["sefin"]["queue"] = [(200, xml_envelope("NFS" + MANUAL_KEY))]
    assert request_check(client, auth, worker, doc_id)["status"] == "uncertain"
    worker["sefin"]["queue"] = [(200, xml_envelope()), (200, event_envelope(MANUAL_KEY, "105102"))]
    assert request_check(client, auth, worker, doc_id)["status"] == "uncertain"
    worker["sefin"]["queue"] = [(200, xml_envelope()), (200, event_envelope(ACCESS_KEY[3:], "105102"))]
    result = request_check(client, auth, worker, doc_id)
    assert result["status"] == "reconciled" and not result["fiscal_validity"]
    assert _methods(worker["sefin"]) == ["POST", "GET", "GET", "GET", "GET", "GET"]
    assert db.get(FiscalDocument, doc_id).state == "issued"
    assert documents.confirmed_event(db, doc_id).detalhes["codigo"] == "105102"
    db.rollback()
    assert client.get(visual, headers=auth("gestor")).json()["situacao"] == "substituted"


def test_dps_reconciliation_uses_two_gets_and_keeps_absence_uncertain(worker, client, auth):
    request = worker["confirm"]()
    worker["sefin"]["queue"] = [(500, b"{}"), (404, b"{}")]
    initial = worker["run"](request["id"])
    assert initial["final_state"] == "uncertain"
    key_only = json.dumps({"tipoAmbiente": 1, "chaveAcesso": ACCESS_KEY[3:]}).encode()
    worker["sefin"]["queue"] = [(200, key_only), (200, xml_envelope())]
    result = request_check(client, auth, worker, request["document_id"])
    assert result["status"] == "reconciled" and result["fiscal_validity"]
    assert _methods(worker["sefin"]) == ["POST", "GET", "GET", "GET"]


def test_dps_rejection_check_keeps_rejection_on_negative_lookup(worker, client, auth):
    request = worker["confirm"]()
    worker["sefin"]["queue"] = [(400, b'{"erros":[{"codigo":"E0008"}]}')]
    assert worker["run"](request["id"])["status"] == "rejected"
    worker["sefin"]["queue"] = [(404, b"{}")]
    result = request_check(client, auth, worker, request["document_id"])
    assert result["final_state"] == "failed"
    assert _methods(worker["sefin"]) == ["POST", "GET"]


def test_legacy_xml_archives_during_outage(worker, db, client, auth):
    doc_id = documents.find_by_key(db, MANUAL_KEY)
    attempt = documents.authorized_attempt(db, doc_id)
    settings = worker["module"].build_worker_settings()
    key = "NFS" + MANUAL_KEY
    stored = write_artifact(settings.resolved_fiscal_artifacts_storage_dir(),
                            document_id=doc_id, attempt_id=attempt.id,
                            kind="nfse_xml", data=original(key))
    db.add(FiscalArtifact(document_id=doc_id, attempt_id=attempt.id, kind="nfse_xml",
                          storage_relative_path=str(stored.relative_path), sha256=stored.sha256,
                          size_bytes=stored.size_bytes, created_by=attempt.actor_id))
    db.commit()
    visual = f"/api/v1/fiscal/documentos/{doc_id}/visualizacao"
    assert client.get(visual, headers=auth("gestor")).status_code == 404
    worker["sefin"]["queue"] = [(503, b"{}")]
    assert request_check(client, auth, worker, doc_id)["status"] == "uncertain"
    assert _methods(worker["sefin"]) == ["GET"]
    info, path = file_routes(client, auth, doc_id)
    assert client.get(path, headers=auth("gestor")).content == original(key)
    assert info["sha256"] == stored.sha256
    assert len(documents.xml_rows(db, doc_id)) == 2  # raw reference remains append-only


def test_inconsistent_hash_blocks_download(worker, client, auth, db):
    request = worker["confirm"]()
    worker["sefin"]["queue"] = [(201, xml_envelope())]
    worker["run"](request["id"])
    artifact, path = file_routes(client, auth, request["document_id"])
    db.execute(update(FiscalArtifact).where(FiscalArtifact.id == artifact["id"]).values(
        xml_gzip=gzip.compress(original().replace(b"220.00", b"221.00"))))
    db.commit()
    response = client.get(path, headers=auth("gestor"))
    assert response.status_code == 409
    assert b"<NFSe" not in response.content
    preview = f"/api/v1/fiscal/documentos/{request['document_id']}/visualizacao"
    assert client.get(preview, headers=auth("gestor")).status_code == 409
    assert not db.scalars(select(AuditLog).where(AuditLog.acao == "fiscal.nfse_visual_viewed")).first()


def test_wire_fails_closed_on_dtd_and_embedded_wrong_environment():
    xml = original()
    with pytest.raises(WireFormatError):
        decode_nfse_document_response(xml_envelope(raw=xml.replace(b"<tpAmb>1", b"<tpAmb>2")), expected_tp_amb=1)
    bad = xml.replace(b"?>", b'?><!DOCTYPE NFSe SYSTEM "file:///fixture-never-read">', 1)
    with pytest.raises(WireFormatError):
        decode_nfse_document_response(bad, expected_tp_amb=1)
    assert decode_nfse_document_response(b"\xef\xbb\xbf" + xml, expected_tp_amb=1).nfse_xml.endswith(xml)


@pytest.mark.parametrize("backend", ["sqlite", "postgresql"])
def test_document_storage_migration_cycle(tmp_path, monkeypatch, request, backend):
    monkeypatch.delenv("M15_DATABASE_URL", raising=False)
    url = (f"sqlite:///{tmp_path / 'nfse-documents.db'}" if backend == "sqlite"
           else request.getfixturevalue("postgres_url"))
    cfg = alembic_config(url)
    command.upgrade(cfg, "head")
    engine = create_engine(url)
    assert "uq_fiscal_artifacts_archived_xml" in {ix["name"] for ix in inspect(engine).get_indexes("fiscal_artifacts")}
    command.downgrade(cfg, "e231126msol")
    assert "xml_gzip" not in {col["name"] for col in inspect(engine).get_columns("fiscal_artifacts")}
    engine.dispose()


def test_offline_archive_plans_and_reuses_original_without_authority(worker, db, users, tmp_path):
    from scripts.nfse_archive_legacy_xml import inventory

    doc_id = documents.find_by_key(db, MANUAL_KEY)
    attempt = documents.authorized_attempt(db, doc_id)
    settings = worker["module"].build_worker_settings()
    key = "NFS" + MANUAL_KEY
    root = settings.resolved_fiscal_artifacts_storage_dir()
    stored = write_artifact(root, document_id=doc_id, attempt_id=attempt.id,
                            kind="nfse_xml", data=original(key))
    db.add(FiscalArtifact(document_id=doc_id, attempt_id=attempt.id, kind="nfse_xml",
                          storage_relative_path=str(stored.relative_path), sha256=stored.sha256,
                          size_bytes=stored.size_bytes, created_by=attempt.actor_id))
    admin, gestor = users["admin"].id, users["gestor"].id
    db.commit()

    assert inventory(worker["maker"], settings)["counts"] == {"ready_to_archive": 1}
    with pytest.raises(ValueError, match="administrador ativo"):
        inventory(worker["maker"], settings, actor_id=gestor)
    assert inventory(worker["maker"], settings, actor_id=admin)["counts"] == {"archived": 1}
    assert inventory(worker["maker"], settings, actor_id=admin)["counts"] == {"already_archived": 1}
    assert _methods(worker["sefin"]) == []
    assert (root / stored.relative_path).read_bytes() == original(key)
    assert len(documents.xml_rows(db, doc_id)) == 2


@pytest.mark.parametrize("persistent_storage_failure", [False, True])
def test_archive_retry_preserves_authorized_xml_without_another_call(
        worker, db, monkeypatch, persistent_storage_failure):
    request = worker["confirm"]()
    worker["sefin"]["queue"] = [(201, xml_envelope())]
    store_original = documents.store_original
    failures = []

    def fail_at_first_attempt(*args, **kwargs):
        if not failures or persistent_storage_failure:
            failures.append("write_failed")
            raise OSError("test storage failure")
        return store_original(*args, **kwargs)

    monkeypatch.setattr(documents, "store_original", fail_at_first_attempt)
    report = worker["run"](request["id"])
    assert _methods(worker["sefin"]) == ["POST"]
    assert report["status"] == "issued"
    if persistent_storage_failure:
        assert report["document_check_code"] == "issued_xml_pending"
        assert not report["fiscal_validity"]
    else:
        assert report["fiscal_validity"]
        artifact, = documents.xml_rows(db, request["document_id"])
        assert gzip.decompress(artifact.xml_gzip) == original()


def test_worker_checks_ntp_again_after_signing(worker, monkeypatch):
    from app.services.nfse_national import clock

    request = worker["confirm"]()
    module = worker["module"]
    original_check = module.assert_confirmed_dps

    def check_with_new_clock_state(data):
        monkeypatch.setattr(clock, "read_clock_status",
                            lambda: clock.ClockStatus(False, "clock_unsynchronized"))
        return original_check(data)

    monkeypatch.setattr(module, "assert_confirmed_dps", check_with_new_clock_state)
    report = worker["run"](request["id"])
    assert _methods(worker["sefin"]) == []
    assert report["status"] == "uncertain"
    assert module.LEDGER.pre_send_refusal == "clock_not_synchronized_at_send"
    assert report["provider_post_count"] == report["provider_get_count"] == 0
