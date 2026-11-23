"""Modelo de Guia GNRE."""
from app.models.database import db
from datetime import datetime


class GuiaNotaVinculo(db.Model):
    """
    Vínculo N:N entre GuiaGNRE e NotaFiscal.

    Usado quando uma guia consolida múltiplas notas (tipoGnre=1 — Múltiplos
    Documentos de Origem). A nota "âncora" (guia.nota_id) é a de maior número
    no grupo — é a que exibe a impressão/boleto. As demais notas do grupo
    mostram badge "Guia consolidada na nota NNNN".
    """
    __tablename__ = 'guias_notas_vinculos'

    id = db.Column(db.Integer, primary_key=True)
    guia_id = db.Column(db.Integer, db.ForeignKey('guias_gnre.id'), nullable=False, index=True)
    nota_id = db.Column(db.Integer, db.ForeignKey('notas_fiscais.id'), nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # Relações
    nota = db.relationship('NotaFiscal', lazy='joined')

    __table_args__ = (
        db.UniqueConstraint('guia_id', 'nota_id', name='uq_guia_nota'),
    )


class GuiaGNRE(db.Model):
    __tablename__ = 'guias_gnre'

    id = db.Column(db.Integer, primary_key=True)
    nota_id = db.Column(db.Integer, db.ForeignKey('notas_fiscais.id'))

    # Dados da GNRE
    uf_favorecida = db.Column(db.String(2), index=True)
    codigo_receita = db.Column(db.String(10))
    codigo_barras = db.Column(db.String(44), unique=True)
    linha_digitavel = db.Column(db.String(60))
    qrcode_payload = db.Column(db.Text)  # Copia-e-cola PIX (v2.10+)
    nosso_numero = db.Column(db.String(20))
    numero_controle = db.Column(db.String(20))

    # Valores
    valor_principal = db.Column(db.Numeric(15, 2))
    valor_fecp = db.Column(db.Numeric(15, 2))
    valor_multa = db.Column(db.Numeric(15, 2))
    valor_juros = db.Column(db.Numeric(15, 2))
    valor_total = db.Column(db.Numeric(15, 2))

    # Datas
    data_vencimento = db.Column(db.Date)
    data_emissao = db.Column(db.DateTime)
    data_pagamento = db.Column(db.DateTime)

    # Status
    status = db.Column(db.String(20), default='PENDENTE')
    # PENDENTE, EMITIDA, PAGA, CANCELADA, ERRO, ABAIXO_MINIMO
    motivo_cancelamento = db.Column(db.String(200))

    # Guia multi-documentos (tipoGnre=1)
    is_multi = db.Column(db.Boolean, default=False)  # True se consolida múltiplas notas

    # Ambiente em que a integração foi executada (homologacao | producao)
    ambiente_integracao = db.Column(db.String(20), default='homologacao')

    # Arquivos
    arquivo_pdf = db.Column(db.LargeBinary)
    xml_envio = db.Column(db.Text)
    xml_retorno = db.Column(db.Text)

    # Controle
    id_lote = db.Column(db.String(50))
    recibo_lote = db.Column(db.String(50))
    tentativas_envio = db.Column(db.Integer, default=0)
    mensagem_erro = db.Column(db.Text)

    # Rastreamento do lote/recibo (reconsulta do protocolo GNRE)
    data_hora_recibo = db.Column(db.String(30))       # Data/Hora recepção do lote (portal)
    tempo_estimado_proc = db.Column(db.String(15))    # Tempo estimado de processamento (ms)
    situacao_lote_codigo = db.Column(db.String(3))    # Código de situacaoProcess (402/403/...)
    situacao_lote_descricao = db.Column(db.String(255))  # Descrição da situação do lote
    resultado_processamento = db.Column(db.Text)      # JSON preservado da consulta (espelha o portal)
    ultima_consulta = db.Column(db.DateTime)           # Última reconsulta do protocolo

    # Rejeição DEFINITIVA da UF que só se resolve no Portal GNRE (ex.: motivo
    # 326 — receita exige mínimo de documentos de origem na emissão via
    # webservice). Guia marcada é retirada da reconsulta automática e não é
    # recriada: o caminho é emitir a GNRE Simples no portal e importar o
    # PDF/TXT (``importacao_guia``), que zera a marca.
    exige_emissao_manual = db.Column(db.Boolean, default=False, nullable=False)

    # Timestamps
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, onupdate=datetime.utcnow)

    # Relacionamento com financeiro
    lancamentos = db.relationship('LancamentoWinthor', backref='guia', lazy='dynamic')
    
    # Relacionamento com vínculos N:N (guia multi-documentos)
    vinculos = db.relationship('GuiaNotaVinculo', backref='guia', lazy='dynamic',
                               cascade='all, delete-orphan')
    
    def notas_vinculadas(self):
        """
        Retorna todas as notas vinculadas a esta guia (incluindo a âncora).
        
        Para guias simples (is_multi=False), retorna apenas a nota âncora.
        Para guias multi (is_multi=True), retorna todas as notas do grupo.
        """
        if not self.is_multi:
            # Guia simples: retorna apenas a nota âncora
            return [self.nota] if self.nota else []
        
        # Guia multi: retorna todas as notas vinculadas
        return [v.nota for v in self.vinculos.all() if v.nota]
    
    def nota_ancora(self):
        """
        Retorna a nota âncora da guia (a de maior numnota).
        
        Para guias simples, é a própria nota.
        Para guias multi, é a nota com maior numnota do grupo.
        """
        notas = self.notas_vinculadas()
        if not notas:
            return None
        return max(notas, key=lambda n: n.numnota or 0)