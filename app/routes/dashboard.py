"""Blueprint do dashboard."""
from flask import Blueprint, render_template

from sqlalchemy import union

from app import db
from app.models.nota_fiscal import NotaFiscal
from app.models.guia_gnre import GuiaGNRE, GuiaNotaVinculo
from app.services.modo_operacao import GerenciadorModo
from app.services.situacao_gnre import contar_notas_aguardando_consolidacao

dashboard_bp = Blueprint('dashboard', __name__)


def _contar_notas_por_status_guia(status_guia):
    """Conta NOTAS distintas cobertas por uma guia no status dado.

    Considera tanto a âncora (GuiaGNRE.nota_id) como as notas vinculadas de
    guias consolidadas tipoGnre=1 (guias_notas_vinculos). Assim, uma guia
    consolidada do MA conta TODAS as notas do grupo (não só a âncora),
    alinhando o número do card com a listagem /notas?status_gnre=<status>
    (que lista notas). Contar notas distintas evita inflar o total quando
    uma nota tem várias guias por cancelamento/devolução.
    """
    anc = db.session.query(GuiaGNRE.nota_id.label('nota_id')).filter(
        GuiaGNRE.status == status_guia,
        GuiaGNRE.nota_id.isnot(None)
    )
    vinc = (
        db.session.query(GuiaNotaVinculo.nota_id.label('nota_id'))
        .join(GuiaGNRE, GuiaGNRE.id == GuiaNotaVinculo.guia_id)
        .filter(GuiaGNRE.status == status_guia)
    )
    return db.session.query(union(anc, vinc).alias().c.nota_id).distinct().count()


@dashboard_bp.route('/')
def index():
    modo = GerenciadorModo()
    # Situação da trava de envio: o operador precisa VER se a próxima
    # integração vai mesmo falar com o portal (a trava vive no banco/overlay,
    # não no config.toml — confundir os dois foi o que gerou a nota 3829
    # "pendente" em 23/11/2026).
    from app.services.gnre_integracao_service import autorizacao_envio_liberada
    ambiente = modo.get_ambiente()
    stats = {
        'notas_ativas': NotaFiscal.query.filter_by(status='ATIVA', tem_difal=True).count(),
        # NOTAS distintas por estado da guia. Guias consolidadas (tipoGnre=1)
        # cobrem várias notas (âncora + vínculos N:N). Contar NOTAS alinha com
        # /notas?status_gnre=X e evita inflar (ex.: guias pagas > notas pagas).
        'notas_com_guia_paga': _contar_notas_por_status_guia('PAGA'),
        'notas_com_guia_emitida': _contar_notas_por_status_guia('EMITIDA'),
        # Nota com reserva ABAIXO_MINIMO vigente — aguardando consolidação
        # (tipoGnre=1) para atingir o valor mínimo da UF (como MA). REGRA
        # 16/09/2026: notas já consolidadas (guia tipoGnre=1 ativa) ou com guia
        # própria PAGA/EMITIDA/PENDENTE NÃO entram na conta, mesmo que a reserva
        # antiga continue no banco — ver app/services/situacao_gnre.py.
        'notas_aguardando_consolidacao': contar_notas_aguardando_consolidacao(),
        # KPIs de atenção (08/09/2026): notas canceladas, guias em
        # processamento e guias com erro.
        'notas_canceladas': NotaFiscal.query.filter_by(status='CANCELADA', tem_difal=True).count(),
        'notas_em_processamento': _contar_notas_por_status_guia('EM_PROCESSAMENTO'),
        'notas_com_erro': _contar_notas_por_status_guia('ERRO'),
        'modo_atual': modo.modo_atual.value,
        'ambiente': ambiente,
        'envio_autorizado': autorizacao_envio_liberada(modo),
    }
    return render_template('dashboard.html', stats=stats)
