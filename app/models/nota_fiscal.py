"""Modelos de Nota Fiscal importada do Winthor."""
from app.models.database import db
from datetime import datetime


class NotaFiscal(db.Model):
    __tablename__ = 'notas_fiscais'

    id = db.Column(db.Integer, primary_key=True)
    codfilial = db.Column(db.String(10))
    numtransvenda = db.Column(db.Integer, index=True)
    numnota = db.Column(db.Integer, index=True)
    data_saida = db.Column(db.Date)
    data_emissao = db.Column(db.Date)
    especie = db.Column(db.String(2))
    valor_total = db.Column(db.Numeric(15, 2))
    codcli = db.Column(db.Integer)
    cliente = db.Column(db.String(100))
    cnpj = db.Column(db.String(14))
    uf_destino = db.Column(db.String(2), index=True)

    # Dados do destinatário (para GNRE v2.00)
    chave_nfe = db.Column(db.String(44))           # CHAVENFE
    chave_cte = db.Column(db.String(44))           # CHAVECTE (campos extras de UFs que exigem CTe)
    cnpj_cliente = db.Column(db.String(14))        # CPFCNPJCLIENTE (CGC)
    ie_cliente = db.Column(db.String(16))          # IE
    inscrito_uf = db.Column(db.String(1))          # CONTRIBUINTE (S/N)
    tipo_pessoa_fj = db.Column(db.String(1))       # tipofj: F=CPF, J=CNPJ
    codibge_destino = db.Column(db.String(7))      # codibge (7 dígitos)
    municipio_destino = db.Column(db.String(60))   # municipio
    cgc_filial = db.Column(db.String(14))          # CGCFILIAL (CNPJ da filial)
    ie_filial = db.Column(db.String(16))           # IEFILIAL (IE da filial)
    cep = db.Column(db.String(8))                  # CEP (da PCNFSAID — usado no contribuinteEmitente)

    # Controle
    status = db.Column(db.String(20), default='ATIVA')  # ATIVA, CANCELADA, DEVOLVIDA
    tem_difal = db.Column(db.Boolean, default=False)
    valor_difal_total = db.Column(db.Numeric(15, 2))
    valor_fcp_total = db.Column(db.Numeric(15, 2))

    # Timestamps
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, onupdate=datetime.utcnow)
    ultima_verificacao = db.Column(db.DateTime)

    # Relacionamentos
    produtos = db.relationship('NotaProduto', backref='nota', lazy='dynamic')
    guias = db.relationship('GuiaGNRE', backref='nota', lazy='dynamic')


class NotaProduto(db.Model):
    __tablename__ = 'nota_produtos'

    id = db.Column(db.Integer, primary_key=True)
    nota_id = db.Column(db.Integer, db.ForeignKey('notas_fiscais.id'))
    numseq = db.Column(db.Integer)
    codprod = db.Column(db.Integer)
    descricao = db.Column(db.String(200))
    codmarca = db.Column(db.String(20))
    ncm = db.Column(db.String(10))
    codncmex = db.Column(db.String(12))
    codcest = db.Column(db.String(10))
    codfiscal = db.Column(db.String(4))
    origmerctrib = db.Column(db.String(5))
    sittribut = db.Column(db.String(5))

    # Valores
    quantidade = db.Column(db.Numeric(15, 4))
    valor_unitario = db.Column(db.Numeric(15, 4))
    valor_total = db.Column(db.Numeric(15, 2))
    base_icms = db.Column(db.Numeric(15, 2))

    # DIFAL
    vl_icms_aliquota_interna = db.Column(db.Numeric(15, 2))
    vl_difal_total = db.Column(db.Numeric(15, 2))
    aliq_fcp = db.Column(db.Numeric(6, 2))
    vl_fcp_total = db.Column(db.Numeric(15, 2))

    # PIS/COFINS/IPI
    cst_pis_cofins = db.Column(db.String(5))
    vl_base_pis_cofins = db.Column(db.Numeric(15, 2))
    vl_pis = db.Column(db.Numeric(15, 2))
    vl_cofins = db.Column(db.Numeric(15, 2))
    vl_ipi = db.Column(db.Numeric(15, 2))