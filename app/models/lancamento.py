"""Modelo de Lançamento Winthor (PCLANC)."""
from app.models.database import db
from datetime import datetime


class LancamentoWinthor(db.Model):
    __tablename__ = 'lancamentos_winthor'

    id = db.Column(db.Integer, primary_key=True)
    guia_id = db.Column(db.Integer, db.ForeignKey('guias_gnre.id'))
    # Nota fiscal do lançamento (25/08/2026): guia consolidada (tipoGnre=1)
    # gera UM lançamento POR nota — cada linha sabe a qual nota pertence
    # (inclusive notas não-âncora, que não possuem GuiaGNRE própria).
    nota_id = db.Column(db.Integer, db.ForeignKey('notas_fiscais.id'), index=True)

    # Dados do PCLANC
    numlanc = db.Column(db.Integer)  # Número do lançamento no Winthor
    codfilial = db.Column(db.String(10))
    valor = db.Column(db.Numeric(15, 2))
    data_lancamento = db.Column(db.Date)
    data_vencimento = db.Column(db.Date)
    data_pagamento = db.Column(db.Date)
    valor_pago = db.Column(db.Numeric(15, 2))

    # Status
    status = db.Column(db.String(20))  # ABERTO, PAGO, CANCELADO
    tipo = db.Column(db.String(20))    # CONTAS_PAGAR

    # Timestamps
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    synced_at = db.Column(db.DateTime)