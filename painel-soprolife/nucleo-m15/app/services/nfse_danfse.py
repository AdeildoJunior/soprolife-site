"""DANFSe v2.0 (NT 008/2026 v1.02, Anexo I), drawn from the authorized XML."""
from __future__ import annotations

import csv
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from threading import Lock

from reportlab.graphics import renderPDF
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont, TTFontParser
from reportlab.pdfgen.canvas import Canvas

from . import nfse_documents as evidence
from .nfse_documents import DocumentError, PUBLIC_URL, NS, xml_text as tag

ASSETS = Path(__file__).with_name('nfse_assets')
RENDERER_VERSION = 'nt008-1.02-r1'
TINT = colors.CMYKColor(0, 0, 0, .05)
BLACK = colors.CMYKColor(0, 0, 0, 1)
WATERMARK = colors.CMYKColor(0, 0, 0, .35)
COLUMN = 5.1
LEFT = .30
WIDTH = COLUMN * 4
HEIGHT = A4[1]
_render_lock = Lock()


def _embedding_permitted(os2_table: bytes) -> bool:
    # The renderer subsets outlines and exports ordinary PDFs. A preview-only
    # font requires read-only enforcement this format path does not provide.
    return len(os2_table) >= 10 and int.from_bytes(os2_table[8:10], 'big') in (0, 8)


@lru_cache
def _fonts(directory: Path | None):
    if directory is None or not directory.is_absolute():
        raise DocumentError('danfse_fonts_unavailable')
    files = (('DanArial', 'arial.ttf', b'ArialMT'),
             ('DanArialBold', 'arialbd.ttf', b'Arial-BoldMT'),
             ('DanMSSans', 'micross.ttf', b'MicrosoftSansSerif'))
    try:
        faces = [(name, (directory / path).read_bytes(), expected) for name, path, expected in files]
        fonts = []
        for name, data, expected in faces:
            if not _embedding_permitted(TTFontParser(BytesIO(data)).get_table('OS/2')):
                raise DocumentError('danfse_font_embedding_denied')
            font = TTFont(name, BytesIO(data))
            if font.face.name != expected:
                raise DocumentError('danfse_fonts_unavailable')
            fonts.append(font)
    except DocumentError:
        raise
    except Exception as exc:
        raise DocumentError('danfse_fonts_unavailable') from exc
    for font in fonts:
        pdfmetrics.registerFont(font)
    return tuple(name for name, _, _ in files)


@lru_cache
def _localities():
    with (ASSETS / 'localidades.csv').open(encoding='utf-8') as handle:
        return dict(csv.reader(handle))


def join(*values, sep=' / '):
    return sep.join(value for value in values if value)


def place(code, name=''):
    return _localities().get(code) or name or code


def number(value, prefix='', suffix=''):
    if not value:
        return ''
    if not re.fullmatch(r'-?[0-9]{1,18}(?:\.[0-9]{1,8})?', value):
        raise DocumentError('danfse_xml_invalid_value')
    try:
        localized = f'{Decimal(value):,.2f}'.translate(str.maketrans(',.', '.,'))
    except InvalidOperation as exc:
        raise DocumentError('danfse_xml_invalid_value') from exc
    return f'{prefix}{localized}{suffix}'


def money(value):
    return number(value, prefix='R$ ')


def percent(value):
    return number(value, suffix='%')


def subtotal(*values):
    values = [value for value in values if value]
    if not values:
        return ''
    if any(not re.fullmatch(r'-?[0-9]{1,18}(?:\.[0-9]{1,8})?', value) for value in values):
        raise DocumentError('danfse_xml_invalid_value')
    try:
        return str(sum(Decimal(value) for value in values))
    except InvalidOperation as exc:
        raise DocumentError('danfse_xml_invalid_value') from exc


def timestamp(value):
    if not value:
        return ''
    try:
        if len(value) == 10:
            return date.fromisoformat(value).strftime('%d/%m/%Y')
        return datetime.fromisoformat(value).strftime('%d/%m/%Y %H:%M:%S')
    except ValueError as exc:
        raise DocumentError('danfse_xml_invalid_date') from exc


def describe(value, labels):
    return labels.get(value, value)


def tax_id(cnpj, cpf, nif):
    if len(cnpj) == 14:
        return f'{cnpj[:2]}.{cnpj[2:5]}.{cnpj[5:8]}/{cnpj[8:12]}-{cnpj[12:]}'
    if len(cpf) == 11:
        return f'{cpf[:3]}.{cpf[3:6]}.{cpf[6:9]}-{cpf[9:]}'
    return cnpj or cpf or nif


class Layout:
    def __init__(self, fonts):
        self.buffer = BytesIO()
        self.pdf = Canvas(self.buffer, pagesize=A4, pageCompression=1)
        self.pdf.setTitle('DANFSe v2.0')
        self.pdf.setCreator(f'SoproLife DANFSe {RENDERER_VERSION}')
        self.regular, self.bold, self.content = fonts
        self.y = 4.34

    def rect(self, y, height, width=WIDTH, x=LEFT, fill=False):
        self.pdf.setLineWidth(.5)
        self.pdf.setFillColor(TINT if fill else colors.white)
        self.pdf.rect(x * cm, HEIGHT - (y + height) * cm, width * cm, height * cm,
                      stroke=1, fill=int(fill))

    def text(self, x, y, text, width, *, size=7, font=None, max_lines=1, center=False):
        font = font or self.content
        self.pdf.setFillColor(BLACK)
        self.pdf.setFont(font, size)
        line = ''
        lines = []
        for word in text.split():
            next_line = f'{line} {word}'.strip()
            if pdfmetrics.stringWidth(next_line, font, size) <= width * cm:
                line = next_line
            else:
                if line:
                    lines.append(line)
                line = word
                if len(lines) >= max_lines:
                    break
        if len(lines) < max_lines:
            lines.append(line)
        truncated = ' '.join(lines) != ' '.join(text.split())
        draw = self.pdf.drawCentredString if center else self.pdf.drawString
        for index, line in enumerate(lines):
            if (truncated and index + 1 == len(lines)
                    or pdfmetrics.stringWidth(line, font, size) > width * cm):
                low, high = 0, len(line)
                while low < high:
                    mid = (low + high + 1) // 2
                    if pdfmetrics.stringWidth(line[:mid] + '…', font, size) <= width * cm:
                        low = mid
                    else:
                        high = mid - 1
                line = line[:low] + '…'
            draw(x * cm, HEIGHT - y * cm - index * (size + 1), line)

    def field(self, label, value, x, y, width, *, heading=False, max_lines=1):
        self.text(x + .10, y + .23, label, width - .20, size=7 if heading else 6, font=self.bold)
        self.text(x + .10, y + .52, value or '-', width - .20, max_lines=max_lines)

    def row(self, *fields, height=.65):
        x = LEFT
        for label, value, span in fields:
            width = span * COLUMN
            self.field(label, value, x, self.y, width)
            x += width
        self.y += height

    def section(self, title, height=.33):
        self.rect(self.y, height, fill=True)
        self.text(LEFT + .10, self.y + .24, title, WIDTH - .20, font=self.bold)
        self.y += height

    def paragraph(self, label, value, height, lines):
        self.field(label, value, LEFT, self.y, WIDTH, max_lines=lines)
        self.y += height

    def header(self, key, city, generator, environment, identification):
        self.rect(.30, 1.16, fill=True)
        self.rect(1.46, 2.86)
        self.pdf.drawImage(str(ASSETS / 'logo-nfse.png'), .49 * cm, HEIGHT - 1.29 * cm,
                           width=4 * cm, height=.85 * cm, mask='auto', preserveAspectRatio=True)
        self.text(10.5, .75, 'DANFSe v2.0', 9, font=self.bold, size=9, center=True)
        self.text(10.5, 1.12, 'Documento Auxiliar da NFS-e', 9, font=self.bold, size=9, center=True)
        self.text(15.72, .68, city, 4.85, size=8)
        self.text(15.72, 1.04, generator, 4.85, size=6)
        self.text(15.72, 1.30, environment, 4.85, size=6)
        self.field('CHAVE DE ACESSO DA NFS-E', key, LEFT, 1.50, 15.3, heading=True)
        for idx, (label, value) in enumerate(identification):
            x, y = LEFT + COLUMN * (idx % 3), 2.18 + .69 * (idx // 3)
            if idx == 6:
                self.rect(y, .66, COLUMN, x, fill=True)
            self.field(label, value, x, y, COLUMN, heading=True)
        url = PUBLIC_URL + key
        widget = QrCodeWidget(url, barLevel='M')
        _, _, native_width, native_height = widget.getBounds()
        size = 1.52 * cm
        drawing = Drawing(size, size, transform=[size / native_width, 0, 0, size / native_height, 0, 0])
        drawing.add(widget)
        x, y = 17.48 * cm, HEIGHT - 3.19 * cm
        renderPDF.draw(drawing, self.pdf, x, y)
        self.pdf.linkURL(url, (x, y, x + size, y + size), relative=0)
        for index, line in enumerate((
            'A autenticidade desta NFS-e pode ser verificada',
            'pela leitura deste código QR ou pela consulta da',
            'chave de acesso no portal nacional da NFS-e.',
        )):
            self.text(18.23, 3.53 + index * .25, line, 4.72, size=6, center=True)

    def finish(self, watermark):
        self.pdf.setLineWidth(1)
        self.pdf.rect(.18 * cm, .18 * cm, A4[0] - .36 * cm, HEIGHT - .36 * cm)
        if watermark:
            self.pdf.saveState()
            self.pdf.translate(A4[0] / 2, HEIGHT / 2)
            self.pdf.rotate(45)
            self.pdf.setFillColor(WATERMARK)
            self.pdf.setFont(self.regular, 55)
            self.pdf.drawCentredString(0, 0, watermark)
            self.pdf.restoreState()
        self.pdf.showPage()
        self.pdf.save()
        return self.buffer.getvalue()


def _party(layout, title, node, path, *, issuer_fallback=None):
    party = node.find('/'.join(f'n:{part}' for part in path.split('/')), NS)
    if party is None and issuer_fallback is None:
        layout.section(f'{title} NÃO IDENTIFICADO NA NFS-e')
        return

    def p(key):
        fallback = key.replace('end/endNac/', 'enderNac/', 1).replace('end/endExt/', 'enderExt/', 1)
        if fallback.startswith('end/'):
            fallback = 'enderNac/' + fallback.removeprefix('end/')
        return tag(party, key) or tag(issuer_fallback, fallback)

    layout.section(title)
    addr, national, foreign = 'end', 'end/endNac', 'end/endExt'
    code = p(f'{national}/cMun')
    city = place(code) if code else join(p(f'{foreign}/xCidade'), p(f'{foreign}/xEstProvReg'))
    zipcode = p(f'{national}/CEP') or p(f'{foreign}/cEndPost')
    layout.row(('CNPJ / CPF / NIF', tax_id(p('CNPJ'), p('CPF'), p('NIF')), 2),
               ('Inscrição Municipal', p('IM'), 1), ('Telefone', p('fone'), 1))
    layout.row(('Nome / Nome Empresarial', p('xNome'), 2),
               ('Município / UF', city, 1), ('Código IBGE / CEP', join(code, zipcode), 1))
    layout.row(('Endereço', join(*(p(f'{addr}/{k}') for k in ('xLgr', 'nro', 'xCpl', 'xBairro')), sep=', '), 2),
               ('E-mail', p('email'), 2))


def render(node, fonts_dir: Path | None, *, cancelled=False, substituted=False) -> bytes:
    # ReportLab keeps mutable font subset state in the registered TTFonts.
    with _render_lock:
        return _render(node, fonts_dir, cancelled=cancelled, substituted=substituted)


def generate(db, settings, doc) -> tuple[bytes, str]:
    """Generate from locally authorized evidence after caller authorization."""
    if not settings.nfse_danfse_enabled:
        raise DocumentError('danfse_disabled')
    if doc.environment != 'production' or doc.state not in {'issued', 'cancelled'}:
        raise DocumentError('fiscal_artifact_not_found')
    attempt = evidence.authorized_attempt(db, doc.id)
    rows = evidence.xml_rows(db, doc.id)
    if not attempt or not rows:
        raise DocumentError('fiscal_artifact_not_found')
    observation, _ = evidence.latest_observation(db, doc.id)
    event = evidence.confirmed_event(db, doc.id, cancellation_only=True)
    event_code = event.detalhes['codigo'] if event else None
    observed_event = evidence.PORTAL_EVENT_CODES.get(observation)
    if observed_event in evidence.CANCELLATION_CODES and observed_event != event_code:
        # A known cancellation is not evidence of a later substitution.
        if not (doc.state == 'cancelled' and not event_code and observation == 'cancelada'):
            raise DocumentError('danfse_portal_status_requires_confirmation')
    artifact = rows[0]
    data = evidence.verified_bytes(settings, artifact)
    node = evidence.authorized_xml(data, attempt.external_id, require_environment=True)
    return render(node, settings.nfse_danfse_fonts_dir,
                  cancelled=doc.state == 'cancelled' or bool(event_code),
                  substituted=event_code == '105102'), artifact.sha256


def _render(node, fonts_dir, *, cancelled, substituted):
    dps = node.find('n:DPS/n:infDPS', NS)
    n = lambda path: tag(node, path)
    d = lambda path: tag(dps, path)
    key = node.get('Id').removeprefix('NFS')
    competence = d('dCompet')
    ctrib = d('serv/cServ/cTribNac')
    if any(not value for value in (n('nNFSe'), n('dhProc'), competence, d('nDPS'), d('serie'),
                                   d('dhEmi'), ctrib, d('serv/cServ/xDescServ'),
                                   d('valores/vServPrest/vServ'), n('valores/vLiq'))):
        raise DocumentError('danfse_xml_incomplete')
    if ctrib[:4] in {'9902', '9903', '9904', '9905'}:
        raise DocumentError('danfse_special_layout_required')
    layout = Layout(_fonts(fonts_dir))
    city = '' if ctrib.startswith('99') else place(n('emit/enderNac/cMun') or d('cLocEmi'), n('xLocEmi'))
    layout.header(key, city,
                  describe(n('ambGer'), {'1': 'Prefeitura', '2': 'Sistema Nacional da NFS-e'}),
                  describe(d('tpAmb'), {'1': 'Produção'}), (
        ('NÚMERO DA NFS-E', n('nNFSe')), ('COMPETÊNCIA DA NFS-E', timestamp(competence)),
        ('DATA E HORA DA EMISSÃO DA NFS-E', timestamp(n('dhProc'))),
        ('NÚMERO DA DPS', d('nDPS')), ('SÉRIE DA DPS', d('serie')),
        ('DATA E HORA DA EMISSÃO DA DPS', timestamp(d('dhEmi'))),
        ('EMITENTE DA NFS-E', describe(d('tpEmit'), {'1': 'Prestador', '2': 'Tomador', '3': 'Intermediário'})),
        ('SITUAÇÃO DA NFS-E', describe(n('cStat'), {
            '100': 'NFS-e Gerada', '102': 'NFS-e de Decisão Judicial',
            '103': 'NFS-e Avulsa', '107': 'NFS-e MEI'})),
        ('FINALIDADE', describe(d('IBSCBS/finNFSe'), {'0': 'NFS-e regular'})),
    ))
    _party(layout, 'PRESTADOR / FORNECEDOR', node, 'DPS/infDPS/prest',
           issuer_fallback=node.find('n:emit', NS) if d('tpEmit') == '1' else None)
    layout.row(('Simples Nacional na Data de Competência',
                describe(d('prest/regTrib/opSimpNac'), {
                    '1': 'Não optante', '2': 'Optante – MEI', '3': 'Optante – ME/EPP'}), 2),
               ('Regime de Apuração Tributária pelo SN',
                describe(d('prest/regTrib/regApTribSN'), {
                    '1': 'Tributos federais e municipais no SN',
                    '2': 'Tributos federais no SN e ISSQN fora do SN',
                    '3': 'Tributos federais e municipais fora do SN'}), 2))
    _party(layout, 'TOMADOR/ADQUIRENTE DA OPERAÇÃO', node, 'DPS/infDPS/toma')
    if d('IBSCBS/indDest') == '0':
        layout.section('O DESTINATÁRIO É O PRÓPRIO TOMADOR/ADQUIRENTE DA OPERAÇÃO')
    else:
        _party(layout, 'DESTINATÁRIO DA OPERAÇÃO', node, 'DPS/infDPS/IBSCBS/dest')
    _party(layout, 'INTERMEDIÁRIO DA OPERAÇÃO', node, 'DPS/infDPS/interm')
    layout.section('SERVIÇO PRESTADO')
    layout.row(('Código de Tributação Nacional / Municipal', join(ctrib, d('serv/cServ/cTribMun')), 2),
               ('Código da NBS', d('serv/cServ/cNBS'), 1),
               ('Local da Prestação / UF / País',
                place(d('serv/locPrest/cLocPrestacao') or d('serv/locPrest/cPaisPrestacao'),
                      n('xLocPrestacao')), 1))
    layout.row(('Descrição do Código de Tributação Nacional / Municipal', join(n('xTribNac'), n('xTribMun')), 4))
    description_height = min(3.4, 16.95 - layout.y)
    layout.paragraph('Descrição do Serviço', d('serv/cServ/xDescServ'), description_height,
                     max(1, int((description_height - .53) * cm / 8) + 1))
    _taxes(layout, n, d, competence)
    _totals(layout, n, d)
    available = 29.36 - layout.y
    if available < 1.05:
        raise DocumentError('danfse_layout_overflow')
    additional, tax_totals = _complement(node, n, d)
    layout.paragraph('Informações Complementares', additional, available - .5,
                     max(1, int((available - 1.05) * cm / 8) + 1))
    layout.text(LEFT + .1, layout.y + .32, tax_totals, WIDTH - .20)
    return layout.finish('SUBSTITUÍDA' if substituted else 'CANCELADA' if cancelled else None)


def _taxes(layout, n, d, competence):
    values = lambda key: n(f'valores/{key}')
    mun = lambda key: d(f'valores/trib/tribMun/{key}')
    fed = lambda key: d(f'valores/trib/tribFed/{key}')
    kind = mun('tribISSQN')
    if not kind or kind == '4':
        layout.section('TRIBUTAÇÃO MUNICIPAL (ISSQN) - OPERAÇÃO NÃO SUJEITA AO ISSQN')
    else:
        layout.section('TRIBUTAÇÃO MUNICIPAL (ISSQN)')
        layout.row(('Tipo de Tributação do ISSQN', describe(kind, {
            '1': 'Operação tributável', '2': 'Imunidade', '3': 'Exportação de serviço'}), 1),
            ('Município / UF / País de Incidência do ISSQN', place(
                n('cLocIncid') or mun('cPaisResult'), n('xLocIncid')), 2),
            ('Regime Especial de Tributação', describe(d('prest/regTrib/regEspTrib'), {
                '0': 'Nenhum', '1': 'Ato cooperado', '2': 'Estimativa', '3': 'Microempresa municipal',
                '4': 'Notário ou registrador', '5': 'Profissional autônomo',
                '6': 'Sociedade de profissionais', '9': 'Outros'}), 1))
        notice = mun('tpImunidade'), mun('exigSusp/tpSusp'), mun('exigSusp/nProcesso')
        if any(notice):
            layout.row(('Tipo de Imunidade', describe(notice[0], {
                '0': 'Tipo não informado', '1': 'Imunidade recíproca', '2': 'Templos de qualquer culto',
                '3': 'Entidades do art. 150, VI, c', '4': 'Livros, jornais e periódicos',
                '5': 'Fonogramas e videofonogramas'}), 1),
                ('Suspensão da Exigibilidade', describe(notice[1], {
                    '1': 'Decisão judicial', '2': 'Processo administrativo'}), 2),
                ('Número do Processo', notice[2], 1))
        optional = values('tpBM'), values('vCalcBM'), values('vCalcDR'), d('valores/vDescCondIncond/vDescIncond')
        if any(optional):
            layout.row(('Benefício Municipal', describe(optional[0], {
                '1': 'Isenção', '2': 'Redução percentual da BC', '3': 'Redução em reais da BC',
                '4': 'Alíquota diferenciada'}), 1),
                ('Cálculo do Benefício', money(optional[1]), 1), ('Deduções / Reduções', money(optional[2]), 1),
                ('Desconto Incondicionado', money(optional[3]), 1))
        layout.row(('BC ISSQN', money(values('vBC')), 1), ('Alíquota Aplicada', percent(values('pAliqAplic')), 1),
                   ('Retenção do ISSQN', describe(mun('tpRetISSQN'), {
                       '1': 'Não retido', '2': 'Retido pelo tomador', '3': 'Retido pelo intermediário'}), 1),
                   ('ISSQN Apurado', money(values('vISSQN')), 1))
    layout.section('TRIBUTAÇÃO FEDERAL (EXCETO CBS)')
    retention = fed('piscofins/tpRetPisCofins')
    pis, cofins = fed('piscofins/vPis'), fed('piscofins/vCofins')
    social = fed('vRetCSLL')
    if retention == '1':
        social = subtotal(social, pis, cofins)
        pis = cofins = '0'
    layout.row(('IRRF', money(fed('vRetIRRF')), 1),
               ('Contribuição Previdenciária Retida', money(fed('vRetCP')), 2),
               ('Contribuições Sociais Retidas', money(social), 1))
    if competence[:4] <= '2026':
        retained = ('PIS/COFINS/CSLL não retidos', 'PIS/COFINS retidos', 'PIS/COFINS não retidos',
                    'PIS/COFINS/CSLL retidos', 'PIS/COFINS retidos, CSLL não retida',
                    'PIS retido', 'COFINS retida', 'COFINS e CSLL retidas', 'CSLL retida', 'PIS e CSLL retidos')
        layout.row(('PIS – Débito Apuração Própria', money(pis), 1),
                   ('COFINS – Débito Apuração Própria', money(cofins), 1),
                   ('Descrição das Contribuições Sociais Retidas',
                    describe(retention, dict(zip('0123456789', retained))), 2))
    _ibs_cbs(layout, n, d)


def _ibs_cbs(layout, n, d):
    layout.section('TRIBUTAÇÃO IBS / CBS')
    ix = lambda key: n(f'IBSCBS/{key}')
    dv = lambda key: d(f'IBSCBS/valores/trib/gIBSCBS/{key}')
    code = ix('cLocalidadeIncid')
    layout.row(('CST / cClassTrib', join(dv('CST'), dv('cClassTrib')), 2),
               ('Indicador de Operação / Código IBGE / Município de Incidência',
                join(d('IBSCBS/cIndOp'), code, place(code, ix('xLocalidadeIncid'))), 2))
    row = lambda prefix, path: ix(f'valores/{prefix}/{path}')
    exclusions = subtotal(d('valores/vDescCondIncond/vDescIncond'), ix('valores/vCalcReeRepRes'),
                          n('valores/vISSQN'), d('valores/trib/tribFed/piscofins/vPis'),
                          d('valores/trib/tribFed/piscofins/vCofins'))
    layout.row(('Exclusões e Reduções da BC', money(exclusions), 1),
               ('BC Após Exclusões e Reduções', money(ix('valores/vBC')), 1),
               ('Red. Alíquotas IBS UF / Mun. / CBS', join(percent(row('uf', 'pRedAliqUF')),
                    percent(row('mun', 'pRedAliqMun')), percent(row('fed', 'pRedAliqCBS'))), 1),
               ('Alíquota IBS UF / IBS Município',
                join(percent(row('uf', 'pIBSUF')), percent(row('mun', 'pIBSMun'))), 1))
    layout.row(('Alíquota Efetiva Municipal IBS', percent(row('mun', 'pAliqEfetMun')), 1),
               ('Valor Apurado Municipal IBS', money(ix('totCIBS/gIBS/gIBSMunTot/vIBSMun')), 1),
               ('Alíquota Efetiva Estadual IBS', percent(row('uf', 'pAliqEfetUF')), 1),
               ('Valor Apurado Estadual IBS', money(ix('totCIBS/gIBS/gIBSUFTot/vIBSUF')), 1))
    layout.row(('Valor Total Apurado IBS', money(ix('totCIBS/gIBS/vIBSTot')), 1),
               ('Alíquota CBS', percent(row('fed', 'pCBS')), 1),
               ('Alíquota Efetiva CBS', percent(row('fed', 'pAliqEfetCBS')), 1),
               ('Valor Total Apurado CBS', money(ix('totCIBS/gCBS/vCBS')), 1))


def _totals(layout, n, d):
    layout.section('VALOR TOTAL DA NFS-E')
    layout.row(('Valor da Operação / Serviço', money(d('valores/vServPrest/vServ')), 2),
               ('Desconto Incondicionado', money(d('valores/vDescCondIncond/vDescIncond')), 1),
               ('Desconto Condicionado', money(d('valores/vDescCondIncond/vDescCond')), 1))
    layout.rect(layout.y, .65, COLUMN, LEFT + 3 * COLUMN, fill=True)
    layout.row(('Total das Retenções', money(n('valores/vTotalRet')), 1),
               ('Valor Líquido da NFS-e', money(n('valores/vLiq')), 1),
               ('Total do IBS/CBS', money(subtotal(n('IBSCBS/totCIBS/gIBS/vIBSTot'),
                                                  n('IBSCBS/totCIBS/gCBS/vCBS'))), 1),
               ('Valor Líquido + IBS/CBS', money(n('IBSCBS/totCIBS/vTotNF')), 1))


def _complement(node, n, d):
    items = node.findall('n:DPS/n:infDPS/n:serv/n:infoCompl/n:gItemPed/n:xItemPed', NS)
    parts = []
    for label, value in (
        ('Inf. Cont.', d('serv/infoCompl/xInfComp')), ('NFS-e Subst.', d('subst/chSubstda')),
        ('Doc. Ref.', d('serv/infoCompl/docRef')),
        ('Cod. Obra', d('serv/obra/cObra')), ('Insc. Imob.', d('serv/obra/inscImobFisc')
         or d('IBSCBS/imovel/inscImobFisc')), ('Cod. Evt.', d('serv/atvEvento/idAtvEvt')),
        ('Doc. Tec.', d('serv/infoCompl/idDocTec')), ('Núm. Pedido', d('serv/infoCompl/xPed')),
        ('Item Ped.', join(*(item.text for item in items), sep=', ')), ('Inf. A. T. Mun.', n('xOutInf')),
    ):
        if value:
            parts.append(f'{label}: {value}')
    totals = []
    for suffix, label in (('Fed', 'Federais'), ('Est', 'Estaduais'), ('Mun', 'Municipais')):
        root = 'valores/trib/totTrib/'
        value = money(d(f'{root}vTotTrib/vTotTrib{suffix}')) or percent(d(f'{root}pTotTrib/pTotTrib{suffix}'))
        if value:
            totals.append(f'{label}: {value}')
    simples = percent(d('valores/trib/totTrib/pTotTribSN'))
    if simples:
        totals.append(f'Simples Nacional: {simples}')
    totals_line = ('Totais Aproximados dos Tributos cfe. Lei nº 12.741/2012: '
                   + (' / '.join(totals) if totals else '-'))
    return ' | '.join(parts), totals_line
