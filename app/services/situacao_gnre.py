"""Situação GNRE de uma NOTA — fonte única para badge, filtro e contadores.

A situação de uma nota é derivada das guias ATIVAS que a cobrem: a guia
própria (``GuiaGNRE.nota_id``) ou a guia consolidada tipoGnre=1 em que a nota
entra como item (``guias_notas_vinculos``).

Quando a nota tem MAIS DE UMA guia ativa, prevalece a de menor
``PRIORIDADE_STATUS`` (ex.: PAGA > EMITIDA > ABAIXO_MINIMO).

REGRA DE NEGÓCIO (16/09/2026) — ``ABAIXO_MINIMO`` é uma RESERVA temporária,
não um estado definitivo da nota: ela só vale enquanto nenhuma outra guia
ativa cobrir a nota. Assim que a nota é consolidada numa guia multi-documentos
(tipoGnre=1) ou recebe guia própria PAGA/EMITIDA/PENDENTE, ela deixa de ser
"abaixo do mínimo" — mesmo que a reserva antiga continue no banco (reserva
órfã deixada por versões anteriores do fluxo).

Antes desta regra o badge já era calculado por prioridade, mas o FILTRO
``/notas?status_gnre=ABAIXO_MINIMO`` e o card "Notas aguardando consolidação"
usavam apenas "possui alguma guia com esse status" — uma nota já consolidada e
PAGA continuava aparecendo como abaixo do mínimo (caso real: nota 2571, guia
ABAIXO_MINIMO 609 órfã + guia consolidada 768 PAGA).
"""
from sqlalchemy import or_

from app import db
from app.models.guia_gnre import GuiaGNRE, GuiaNotaVinculo
from app.models.nota_fiscal import NotaFiscal
from app.services.logger_setup import get_logger
from app.services.sqlite_retry import commit_retry

logger = get_logger('situacao_gnre', arquivo='app')

# Menor número prevalece quando a nota tem mais de uma guia ativa.
# (Fora do mapa — SEM_GUIA, SEM_GNRE — a prioridade é 7, a mais fraca.)
PRIORIDADE_STATUS = {
    'PAGA': 0,
    'EMITIDA': 1,
    'PENDENTE': 2,
    'ABAIXO_MINIMO': 3,
    'EM_PROCESSAMENTO': 4,
    'ERRO': 5,
    'CANCELADA': 6,
}

SITUACAO_SEM_GUIA = 'SEM_GUIA'
STATUS_RESERVA_ABAIXO_MINIMO = 'ABAIXO_MINIMO'

# Status que VENCEM a reserva ABAIXO_MINIMO: se a nota já tem guia própria (ou
# está coberta por guia consolidada) nesses status, ela não está aguardando
# consolidação.
STATUS_SUPERIORES_ABAIXO_MINIMO = ('PAGA', 'EMITIDA', 'PENDENTE')


def situacao_gnre(nota, guias=None):
    """Retorna a situação da GNRE de uma nota (SEM_GUIA, PENDENTE, etc).

    ``guias`` pode ser passado pré-carregado (cache da listagem). Quando None,
    considera também as guias multi-documentos (vínculo N:N em
    ``guias_notas_vinculos``) — notas não-âncora não possuem GuiaGNRE própria.
    """
    if guias is None:
        guias = list(nota.guias.all()) if nota.guias is not None else []
        # Vínculos N:N de guias multi ATIVAS (não canceladas) — 25/08/2026:
        # guia consolidada CANCELADA libera as notas (não-âncora volta a ser
        # integrável, sem badge "Consolidada na nota NNNN" preso).
        for vinculo in GuiaNotaVinculo.query.filter_by(nota_id=nota.id).all():
            if (
                vinculo.guia
                and vinculo.guia.status != 'CANCELADA'
                and all(g.id != vinculo.guia.id for g in guias)
            ):
                guias.append(vinculo.guia)

    if not guias:
        return SITUACAO_SEM_GUIA

    # Guia consolidada ATIVA (tipoGnre=1) representa a situação real da nota: a
    # consolidação já aconteceu (com ou sem sucesso no portal), então a reserva
    # ABAIXO_MINIMO — resíduo de quando a nota ainda não tinha grupo — é
    # DESCARTADA do cálculo. Sem isso a nota consolidada exibiria/filtraria
    # "Abaixo do mínimo" mesmo com a guia consolidada EMITIDA/ERRO.
    candidatas = guias
    if any(g.is_multi and g.status != 'CANCELADA' for g in guias):
        candidatas = [
            g for g in guias
            if not (g.status == STATUS_RESERVA_ABAIXO_MINIMO and not g.is_multi)
        ]

    melhor = min(candidatas, key=lambda g: PRIORIDADE_STATUS.get(g.status, 7))
    return melhor.status


def _existe_guia_com_status(nota_id_col, statuses):
    """EXISTS correlacionado: a nota tem guia ATIVA (própria ou como item de
    guia consolidada) com um dos status informados."""
    propria = db.session.query(GuiaGNRE.id).filter(
        GuiaGNRE.nota_id == nota_id_col,
        GuiaGNRE.status.in_(statuses),
    ).exists()
    vinculada = (
        db.session.query(GuiaNotaVinculo.id)
        .join(GuiaGNRE, GuiaGNRE.id == GuiaNotaVinculo.guia_id)
        .filter(
            GuiaNotaVinculo.nota_id == nota_id_col,
            GuiaGNRE.status.in_(statuses),
        )
        .exists()
    )
    return or_(propria, vinculada)


def _existe_guia_multi_ativa(nota_id_col):
    """EXISTS correlacionado: a nota está coberta por guia consolidada
    (tipoGnre=1) não cancelada."""
    propria = db.session.query(GuiaGNRE.id).filter(
        GuiaGNRE.nota_id == nota_id_col,
        GuiaGNRE.is_multi.is_(True),
        GuiaGNRE.status != 'CANCELADA',
    ).exists()
    vinculada = (
        db.session.query(GuiaNotaVinculo.id)
        .join(GuiaGNRE, GuiaGNRE.id == GuiaNotaVinculo.guia_id)
        .filter(
            GuiaNotaVinculo.nota_id == nota_id_col,
            GuiaGNRE.is_multi.is_(True),
            GuiaGNRE.status != 'CANCELADA',
        )
        .exists()
    )
    return or_(propria, vinculada)


def subquery_notas_aguardando_consolidacao():
    """Query de IDs das notas cuja situação é ABAIXO_MINIMO (reserva vigente).

    Uma nota aguarda consolidação quando TEM reserva ABAIXO_MINIMO e NÃO está
    coberta por:
      - guia consolidada ativa (tipoGnre=1) — a consolidação já aconteceu; ou
      - guia própria PAGA/EMITIDA/PENDENTE — vence a reserva na prioridade.

    Usada pelo filtro ``/notas?status_gnre=ABAIXO_MINIMO`` e pelo card "Notas
    aguardando consolidação" — os dois números precisam bater com o badge
    exibido na listagem.
    """
    tem_reserva = _existe_guia_com_status(
        NotaFiscal.id, (STATUS_RESERVA_ABAIXO_MINIMO,)
    )
    coberta = or_(
        _existe_guia_com_status(NotaFiscal.id, STATUS_SUPERIORES_ABAIXO_MINIMO),
        _existe_guia_multi_ativa(NotaFiscal.id),
    )
    return db.session.query(NotaFiscal.id).filter(tem_reserva, ~coberta)


def contar_notas_aguardando_consolidacao():
    """Quantidade de NOTAS aguardando consolidação (card do dashboard)."""
    return subquery_notas_aguardando_consolidacao().count()


def nota_aguarda_consolidacao(nota_id):
    """True se a nota está de fato aguardando consolidação (reserva vigente)."""
    tem_reserva = _existe_guia_com_status(
        NotaFiscal.id, (STATUS_RESERVA_ABAIXO_MINIMO,)
    )
    coberta = or_(
        _existe_guia_com_status(NotaFiscal.id, STATUS_SUPERIORES_ABAIXO_MINIMO),
        _existe_guia_multi_ativa(NotaFiscal.id),
    )
    return db.session.query(NotaFiscal.id).filter(
        NotaFiscal.id == nota_id, tem_reserva, ~coberta
    ).first() is not None


def _reserva_obsoleta(guia):
    """True se a reserva ABAIXO_MINIMO não representa mais a nota.

    Além da regra acima, só são liberadas reservas NUNCA enviadas ao portal
    (sem código de barras/recibo) e sem lançamento PCLANC — uma reserva com
    esses indícios é preservada e apenas registrada no log.
    """
    if guia.nota is None:
        return False
    if nota_aguarda_consolidacao(guia.nota_id):
        return False
    if guia.codigo_barras or guia.recibo_lote:
        logger.warning(
            f"Reserva ABAIXO_MINIMO com indício de envio ao portal preservada | "
            f"guia={guia.id} | nota={guia.nota.numnota}"
        )
        return False
    if guia.lancamentos.count():
        logger.warning(
            f"Reserva ABAIXO_MINIMO com lançamento PCLANC preservada | "
            f"guia={guia.id} | nota={guia.nota.numnota}"
        )
        return False
    return True


def liberar_reservas_abaixo_minimo_obsoletas(dry_run=False, nota_ids=None):
    """Remove reservas ABAIXO_MINIMO que não representam mais a situação da nota.

    Rodado no housekeeping do processamento automático (junto de
    ``verificar_cancelamentos``/``reconciliar_pclanc``) para que o banco não
    acumule reservas órfãs de notas já consolidadas/emitidas/pagas — as quais
    inflavam o card "Notas aguardando consolidação".

    Args:
        dry_run: se True, apenas lista o que seria removido (não altera nada).
        nota_ids: se informado, avalia APENAS as reservas dessas notas
            (manutenção pontual e testes — sem tocar no restante do banco).

    Returns:
        list[dict]: reservas liberadas (ou que seriam, em dry_run).
    """
    query = GuiaGNRE.query.filter_by(status=STATUS_RESERVA_ABAIXO_MINIMO)
    if nota_ids is not None:
        query = query.filter(GuiaGNRE.nota_id.in_(list(nota_ids)))

    obsoletas = []
    for guia in query.all():
        try:
            if _reserva_obsoleta(guia):
                obsoletas.append(guia)
        except Exception as e:  # pragma: no cover - defensivo
            logger.error(
                f"Erro ao avaliar reserva ABAIXO_MINIMO | guia={guia.id} | {e}"
            )

    resumo = [{
        'guia_id': g.id,
        'nota_id': g.nota_id,
        'numnota': g.nota.numnota if g.nota else None,
    } for g in obsoletas]

    if not obsoletas or dry_run:
        return resumo

    for guia in obsoletas:
        db.session.delete(guia)
        logger.info(
            f"Reserva ABAIXO_MINIMO liberada (nota já consolidada/emitida) | "
            f"guia={guia.id} | nota={guia.nota_id}"
        )
    commit_retry(operacao='liberar reservas ABAIXO_MINIMO obsoletas')
    return resumo
