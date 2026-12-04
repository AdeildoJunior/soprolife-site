"""Read-only projection of a verified archive for the Fiscal HTML view."""
import re
from datetime import date, datetime
from decimal import Decimal

from reportlab.graphics.barcode.qrencoder import QRCode, QRErrorCorrectLevel

from .cpf import mascarar_cpf
from .nfse_documents import NS, PUBLIC_URL, xml_text
from .nfse_national.identifiers import CNPJ_PATTERN

DECIMAL = re.compile(r"-?[0-9]{1,18}(?:\.[0-9]{1,8})?")


def _decimal(value, *, percent=False):
    if not DECIMAL.fullmatch(value):
        return ""
    digits = max(2, len(value.partition(".")[2])) if percent else 2
    number = format(Decimal(value), f",.{digits}f").translate(str.maketrans(",.", ".,"))
    return f"{number}%" if percent else f"R$ {number}"


def _date(value, *, with_time=False):
    try:
        if with_time:
            if "T" not in value:
                return ""
            return datetime.fromisoformat(value).strftime("%d/%m/%Y às %H:%M:%S")
        return date.fromisoformat(value).strftime("%d/%m/%Y")
    except ValueError:
        return ""


def _party(node):
    cnpj = xml_text(node, "CNPJ")
    if CNPJ_PATTERN.fullmatch(cnpj):
        document = f"{cnpj[:2]}.{cnpj[2:5]}.{cnpj[5:8]}/{cnpj[8:12]}-{cnpj[12:]}"
        label = "CNPJ"
    else:
        document = mascarar_cpf(xml_text(node, "CPF"))
        label = "CPF"
    return {
        "nome": xml_text(node, "xNome"),
        label: document,
        "Inscrição municipal": xml_text(node, "IM"),
    }


def project(node):
    dps = node.find("n:DPS/n:infDPS", NS)

    def n(path):
        return xml_text(node, path)

    def d(path):
        return xml_text(dps, path)

    key = node.get("Id").removeprefix("NFS")
    url = PUBLIC_URL + key
    qr = QRCode(None, QRErrorCorrectLevel.M)
    qr.addData(url)
    qr.make()
    fed = "valores/trib/tribFed/"
    municipal = "valores/trib/tribMun/"
    total = "IBSCBS/totCIBS/"
    return {
        "numero": n("nNFSe"),
        "emissao": _date(n("dhProc"), with_time=True),
        "competencia": _date(d("dCompet")),
        "chave": key,
        "consulta": url,
        "qr": ["".join("1" if cell else "0" for cell in row) for row in qr.modules],
        "prestador": _party(node.find("n:emit", NS)),
        "tomador": _party(dps.find("n:toma", NS)),
        "servico": d("serv/cServ/xDescServ"),
        "classificacao": {
            "Tributação nacional": d("serv/cServ/cTribNac"),
            "Tributação municipal": d("serv/cServ/cTribMun"),
            "NBS": d("serv/cServ/cNBS"),
            "Local da prestação": n("xLocPrestacao") or d("serv/locPrest/cLocPrestacao"),
        },
        "liquido": _decimal(n("valores/vLiq")),
        "valores": {
            "Valor do serviço": _decimal(d("valores/vServPrest/vServ")),
            "Desconto incondicionado": _decimal(d("valores/vDescCondIncond/vDescIncond")),
            "Desconto condicionado": _decimal(d("valores/vDescCondIncond/vDescCond")),
            "Total das retenções": _decimal(n("valores/vTotalRet")),
            "Valor líquido + IBS/CBS": _decimal(n(total + "vTotNF")),
        },
        "tributos": {
            "Base do ISSQN": _decimal(n("valores/vBC")),
            "Alíquota do ISSQN": _decimal(n("valores/pAliqAplic"), percent=True),
            "ISSQN apurado": _decimal(n("valores/vISSQN")),
            "Retenção do ISSQN": {
                "1": "Não retido", "2": "Pelo tomador", "3": "Pelo intermediário",
            }.get(d(municipal + "tpRetISSQN")),
            "PIS": _decimal(d(fed + "piscofins/vPis")),
            "COFINS": _decimal(d(fed + "piscofins/vCofins")),
            "IRRF retido": _decimal(d(fed + "vRetIRRF")),
            "Contribuição previdenciária retida": _decimal(d(fed + "vRetCP")),
            "CSLL retida": _decimal(d(fed + "vRetCSLL")),
            "IBS apurado": _decimal(n(total + "gIBS/vIBSTot")),
            "CBS apurada": _decimal(n(total + "gCBS/vCBS")),
            "Simples Nacional (estimativa)": _decimal(d("valores/trib/totTrib/pTotTribSN"), percent=True),
        },
    }
