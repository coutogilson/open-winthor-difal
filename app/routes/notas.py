"""Blueprint de consulta de notas fiscais."""
from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify
from sqlalchemy import or_, func, union

from app import db
from app.models.nota_fiscal import NotaFiscal
from app.models.guia_gnre import GuiaGNRE, GuiaNotaVinculo
from app.models.lancamento import LancamentoWinthor
from app.services.gnre_integracao_service import GNREIntegracaoService
from app.services.filtros_listagem import parse_filtros, uri_filtros
from app.services.lancamento_winthor import LancamentoWinthorService
from app.services.situacao_gnre import (
    situacao_gnre as _situacao_gnre,
    subquery_notas_aguardando_consolidacao,
)
from config.config import Config

notas_bp = Blueprint('notas', __name__)

# Colunas permitidas para ordenação na listagem de notas
CAMPOS_ORDENAVEIS = ['data_emissao', 'numnota', 'cliente', 'uf_destino', 'valor_total', 'status']

# Lista de UFs para o filtro (todas as UFs do Brasil)
UFS = ['AC', 'AL', 'AP', 'AM', 'BA', 'CE', 'DF', 'ES', 'GO', 'MA', 'MT', 'MS',
       'MG', 'PA', 'PB', 'PR', 'PE', 'PI', 'RJ', 'RN', 'RS', 'RO', 'RR', 'SC',
       'SP', 'SE', 'TO']

# Badges de situação GNRE para a tabela
SITUACAO_GNRE_BADGES = {
    'SEM_GUIA': ('secondary', 'Não integrada'),
    'PENDENTE': ('warning', 'Pendente'),
    'EMITIDA': ('success', 'Emitida'),
    'PAGA': ('primary', 'Paga'),
    # 17/08/2026: CANCELADA (guia) usa amarelo (warning) para NÃO confundir com o
    # status da NOTA (que permanece vermelho/danger). A guia cancelada é uma
    # situação transitória da integração; a nota cancelada é um status definitivo.
    'CANCELADA': ('warning', 'Cancelada'),
    'ERRO': ('danger', 'Erro'),
    'EM_PROCESSAMENTO': ('info', 'Em processamento'),
    # Guia multi-documentos: nota reservada com valor abaixo do mínimo da UF
    # (aguardando acúmulo para agrupar em tipoGnre=1).
    'ABAIXO_MINIMO': ('dark', 'Abaixo do mínimo'),
}


# A situação GNRE de uma nota (badge da listagem) vive em
# ``app/services/situacao_gnre.py`` — fonte única compartilhada com o filtro
# por situação e com os contadores do dashboard. Importada como ``_situacao_gnre``
# para manter o nome histórico usado na rota e nos testes.


@notas_bp.route('/guias-para-pclanc')
def guias_para_pclanc():
    """
    Retorna os IDs das guias das notas selecionadas que estão PRONTAS para
    lançamento no PCLANC (status EMITIDA ou SEM_GNRE) e que ainda NÃO possuem
    lançamento registrado no controle local.

    Usado pelo botão "Lançar Guias no Winthor" na listagem de notas: o
    frontend coleta os IDs das notas selecionadas, consulta as guias
    disponíveis e chama a rota POST /guias/pclanc-lancar-lote.
    """
    nota_ids_raw = request.args.get('nota_ids', '').strip()
    try:
        nota_ids = [int(i) for i in nota_ids_raw.split(',') if i.strip().isdigit()]
    except (TypeError, ValueError):
        nota_ids = []

    if not nota_ids:
        return jsonify({'guia_ids': []})

    # Guias prontas para PCLANC: EMITIDA (portal) ou SEM_GNRE (ES/SP),
    # sem lançamento local ATIVO registrado (17/08/2026: lançamentos
    # CANCELADOS — de exclusões anteriores — NÃO bloqueiam nova emissão).
    guias = (
        GuiaGNRE.query.filter(
            GuiaGNRE.nota_id.in_(nota_ids),
            GuiaGNRE.status.in_(['EMITIDA', 'SEM_GNRE']),
            ~GuiaGNRE.lancamentos.any(LancamentoWinthor.status != 'CANCELADO'),
        )
        .order_by(GuiaGNRE.data_vencimento, GuiaGNRE.uf_favorecida)
        .all()
    )

    return jsonify({'guia_ids': [g.id for g in guias]})


@notas_bp.route('/guias-para-impressao')
def guias_para_impressao():
    """
    Retorna os IDs das guias (com código de barras) das notas selecionadas.

    Usado pelo botão "Imprimir guias" na listagem de notas: o frontend
    coleta os IDs das notas selecionadas, consulta as guias disponíveis e
    navega para /guias/imprimir?ids=...
    """
    nota_ids_raw = request.args.get('nota_ids', '').strip()
    try:
        nota_ids = [int(i) for i in nota_ids_raw.split(',') if i.strip().isdigit()]
    except (TypeError, ValueError):
        nota_ids = []

    if not nota_ids:
        return jsonify({'guia_ids': []})

    # Guias disponíveis para impressão: com código de barras e de notas
    # ATIVAS (17/08/2026: notas CANCELADAS/DEVOLVIDAS não podem imprimir —
    # medida de segurança; a guia de nota cancelada vira CANCELADA e perde
    # o código de barras após a exclusão do PCLANC).
    guias = (
        GuiaGNRE.query.join(NotaFiscal, GuiaGNRE.nota_id == NotaFiscal.id)
        .filter(
            GuiaGNRE.nota_id.in_(nota_ids),
            GuiaGNRE.codigo_barras.isnot(None),
            GuiaGNRE.codigo_barras != '',
            NotaFiscal.status == 'ATIVA',
        )
        .order_by(GuiaGNRE.data_vencimento, GuiaGNRE.uf_favorecida)
        .all()
    )

    return jsonify({'guia_ids': [g.id for g in guias]})


@notas_bp.route('/')
def listar():
    f = parse_filtros(request.args, CAMPOS_ORDENAVEIS)

    query = NotaFiscal.query.filter_by(tem_difal=True)

    # Filtro por status da nota
    if f['status']:
        query = query.filter(NotaFiscal.status == f['status'])

    # Filtro por situação da GNRE (status da guia da nota)
    if f['status_gnre']:
        if f['status_gnre'] == 'SEM_GUIA':
            # Sem guia: notas com DIFAL que NÃO possuem nenhuma guia
            query = query.filter(~NotaFiscal.guias.any())
        elif f['status_gnre'] == 'ABAIXO_MINIMO':
            # 16/09/2026: ABAIXO_MINIMO é uma RESERVA ("aguardando
            # consolidação"), não um estado definitivo. Só entram as notas cuja
            # situação vigente é a reserva — notas já consolidadas (tipoGnre=1)
            # ou com guia própria PAGA/EMITIDA/PENDENTE NÃO são computadas,
            # mesmo que a reserva antiga ainda exista no banco. Regra em
            # ``app/services/situacao_gnre.py`` (mesma usada pelo badge e pelo
            # card do dashboard).
            query = query.filter(
                NotaFiscal.id.in_(subquery_notas_aguardando_consolidacao())
            )
        else:
            # Situação específica da guia (PENDENTE/EMITIDA/PAGA/CANCELADA/ERRO/
            # EM_PROCESSAMENTO/SEM_GNRE) — notas que tenham UMA guia com esse
            # status (subconsulta para não duplicar linhas).
            anc = db.session.query(GuiaGNRE.nota_id.label('nota_id')).filter(
                GuiaGNRE.status == f['status_gnre'],
                GuiaGNRE.nota_id.isnot(None)
            )
            vinc = (
                db.session.query(GuiaNotaVinculo.nota_id.label('nota_id'))
                .join(GuiaGNRE, GuiaGNRE.id == GuiaNotaVinculo.guia_id)
                .filter(GuiaGNRE.status == f['status_gnre'])
            )
            sub = union(anc, vinc).subquery()
            query = query.filter(
                NotaFiscal.id.in_(db.session.query(sub.c.nota_id))
            )

    # Filtro por UF
    if f['uf']:
        query = query.filter(NotaFiscal.uf_destino == f['uf'])

    # Filtro por filial
    if f['filial']:
        query = query.filter(NotaFiscal.codfilial == f['filial'])

    # Filtro por período (data_emissao) — data única também é aplicada
    if f['data_inicio'] and f['data_fim']:
        query = query.filter(
            NotaFiscal.data_emissao.between(f['data_inicio'], f['data_fim'])
        )
    elif f['data_inicio']:
        query = query.filter(NotaFiscal.data_emissao >= f['data_inicio'])
    elif f['data_fim']:
        query = query.filter(NotaFiscal.data_emissao <= f['data_fim'])

    # Busca por cliente, nota ou CNPJ (case-insensitive)
    if f['busca']:
        termo = f'%{f["busca"].lower()}%'
        query = query.filter(
            or_(
                func.lower(NotaFiscal.cliente).like(termo),
                func.cast(NotaFiscal.numnota, db.String).like(termo),
                func.lower(NotaFiscal.cnpj).like(termo),
            )
        )

    # Ordenação (validada contra lista permitida)
    coluna = getattr(NotaFiscal, f['ordenar_por'])
    crescente = f['ordem'] == 'asc'
    if f['ordenar_por'] == 'data_emissao':
        # Desempate por numnota na mesma direção
        # (padrão: data_emissao DESC, numnota DESC)
        query = query.order_by(
            coluna.asc() if crescente else coluna.desc(),
            NotaFiscal.numnota.asc() if crescente else NotaFiscal.numnota.desc(),
        )
    else:
        query = query.order_by(coluna.asc() if crescente else coluna.desc())

    # Paginação preservando filtros na URL (per_page configurável 20/50/100/200)
    notas = query.paginate(page=f['page'], per_page=f['per_page'], error_out=False)

    # Carregar guias relacionadas para evitar queries N+1
    nota_ids = [n.id for n in notas.items]
    if nota_ids:
        nota_ids_set = set(nota_ids)
        guias_relacionadas = GuiaGNRE.query.filter(
            GuiaGNRE.nota_id.in_(nota_ids)
        ).all()
        guias_por_nota = {}
        for g in guias_relacionadas:
            guias_por_nota.setdefault(g.nota_id, []).append(g)

        # Guias multi-documentos (is_multi, tipoGnre=1): adiciona a guia
        # consolidada às notas da página que estão vinculadas via N:N
        # (guias_notas_vinculos) — notas não-âncora NÃO possuem GuiaGNRE própria.
        #
        # 25/08/2026: guias multi CANCELADAS são EXCLUÍDAS — ao cancelar a guia
        # consolidada, TODAS as notas do grupo são liberadas (podem ser
        # reintegradas); manter o vínculo na UI deixava a nota não-âncora presa
        # sem ação (sem botão Integrar/Cancelar).
        vinculos_pagina = GuiaNotaVinculo.query.filter(
            GuiaNotaVinculo.nota_id.in_(nota_ids)
        ).all()
        guias_multi_ids = {v.guia_id for v in vinculos_pagina}
        guias_multi = []
        if guias_multi_ids:
            guias_multi = GuiaGNRE.query.filter(
                GuiaGNRE.id.in_(guias_multi_ids),
                GuiaGNRE.status != 'CANCELADA',
            ).all()
            guias_multi_por_id = {g.id: g for g in guias_multi}
            for v in vinculos_pagina:
                g_multi = guias_multi_por_id.get(v.guia_id)
                if g_multi:
                    guias_por_nota.setdefault(v.nota_id, []).append(g_multi)

        # Info de guia consolidada por nota (badge "Guia consolidada (N notas)")
        multi_info = {}
        if guias_multi:
            vinculos_multi = GuiaNotaVinculo.query.filter(
                GuiaNotaVinculo.guia_id.in_([g.id for g in guias_multi])
            ).all()
            por_guia = {}
            for v in vinculos_multi:
                por_guia.setdefault(v.guia_id, []).append(v)
            for g in guias_multi:
                qtd = len(por_guia.get(g.id, []))
                numnota_ancora = g.nota.numnota if g.nota else None
                for v in por_guia.get(g.id, []):
                    if v.nota_id in nota_ids_set:
                        multi_info[v.nota_id] = {
                            'guia_id': g.id,
                            'is_multi': True,
                            'qtd_notas': qtd,
                            'numnota_ancora': numnota_ancora,
                            'is_ancora': (g.nota_id == v.nota_id),
                        }

        # Anota em memória para o template (sem alterar o modelo)
        for nota in notas.items:
            nota._guias_cache = guias_por_nota.get(nota.id, [])

        # Pré-computa a contagem de lançamentos PCLANC ATIVOS por guia.
        # CORREÇÃO 18/08/2026 (falso-positivo): anteriormente a contagem
        # dependia APENAS do SQLite (status != 'CANCELADO'), sem consultar
        # o Oracle. Quando a linha do PCLANC era excluída manualmente no ERP
        # (ou o commit do SQLite falhava após o DELETE no Oracle), o registro
        # local permanecia ABERTO → badge/botão de exclusão indevidos na tela.
        #
        # Agora: 1) busca os lancamentos locais com RECNUM; 2) consulta o
        # Oracle (uma única query IN) para confirmar quais RECNUMs existem de
        # fato; 3) conta apenas os lançamentos validados no Oracle. Se o
        # Oracle estiver indisponível, fallback para contagem local (não
        # travar a página).
        guia_ids = [g.id for g in guias_relacionadas]
        lancamentos_ativos = {}
        if guia_ids:
            # Passo 1: busca os lancamentos locais ATIVOS (status != CANCELADO)
            # com seus RECNUMs, mapeando guia_id -> lista de (id, numlanc)
            lancamentos_locais = (
                db.session.query(
                    LancamentoWinthor.guia_id,
                    LancamentoWinthor.id,
                    LancamentoWinthor.numlanc,
                )
                .filter(
                    LancamentoWinthor.guia_id.in_(guia_ids),
                    LancamentoWinthor.status != 'CANCELADO',
                )
                .all()
            )

            # Agrupar por guia_id
            lanc_por_guia = {}
            recnums_por_lanc = {}
            for guia_id, lanc_id, numlanc in lancamentos_locais:
                lanc_por_guia.setdefault(guia_id, []).append(lanc_id)
                if numlanc is not None:
                    recnums_por_lanc[lanc_id] = numlanc

            # Passo 2: consulta o Oracle para validar existência REAL
            recnums = list(recnums_por_lanc.values())
            recnums_validos = set()
            if recnums:
                try:
                    lanc_service = LancamentoWinthorService()
                    if lanc_service.conectar():
                        recnums_validos = lanc_service.verificar_lancamentos_validos(
                            recnums
                        )
                        lanc_service.fechar()
                except Exception as e:
                    # Oracle indisponível — fallback: assume todos válidos
                    # (melhor exibir badge a mais do que ocultar todos)
                    print(f"Fallback PCLANC (Oracle indisponível): {e}")
                    recnums_validos = set(recnums)

            # Passo 3: conta apenas os lançamentos cujo RECNUM existe no Oracle
            for guia_id, lanc_ids in lanc_por_guia.items():
                qtd_validos = 0
                for lanc_id in lanc_ids:
                    recnum = recnums_por_lanc.get(lanc_id)
                    if recnum is not None and recnum in recnums_validos:
                        qtd_validos += 1
                    elif recnum is None:
                        # Sem RECNUM no registro local — não deveria ocorrer,
                        # mas conta como válido para não perder informação
                        qtd_validos += 1
                if qtd_validos > 0:
                    lancamentos_ativos[guia_id] = qtd_validos

        # Anotar em cada nota (mapeamento guia_id -> qtd de lançamentos ativos)
        for nota in notas.items:
            nota._lancamentos_ativos_por_guia = lancamentos_ativos

    # Anotar situação GNRE de cada nota (usa o cache quando disponível —
    # inclui guias multi via vínculo N:N sem queries extras)
    situacoes = {}
    for nota in notas.items:
        guias_cache = getattr(nota, '_guias_cache', None)
        if guias_cache is not None:
            situacoes[nota.id] = _situacao_gnre(nota, guias_cache)
        else:
            situacoes[nota.id] = _situacao_gnre(nota)

    # 18/08/2026: indica se há ALGUMA guia "Em processamento" na listagem
    # atual. Usado pelo template para exibir o badge de auto-refresh
    # (contador) — a página recarrega sozinha a cada ciclo de reconsulta
    # enquanto houver guia aguardando o retorno do portal.
    tem_em_processamento = any(s == 'EM_PROCESSAMENTO' for s in situacoes.values())

    # Filiais disponíveis (para o select do filtro)
    filiais = [fila[0] for fila in db.session.query(NotaFiscal.codfilial)
               .filter(NotaFiscal.codfilial.isnot(None))
               .distinct().order_by(NotaFiscal.codfilial).all()]

    return render_template(
        'notas/listar.html',
        notas=notas,
        filtros=f,
        ufs=UFS,
        filiais=filiais,
        situacoes=situacoes,
        situacao_badges=SITUACAO_GNRE_BADGES,
        tem_em_processamento=tem_em_processamento,
        # Info de guias consolidadas (tipoGnre=1) por nota: guia_id, qtd_notas,
        # numnota_ancora, is_ancora — badges no template.
        multi_info=multi_info if nota_ids else {},
        # UFs cujo FCP (FECOEP) é emitido fora do portal nacional (ex.: AL) —
        # o template exibe o ícone (i) clicável ao lado do FCP com o link e a
        # receita para emissão manual na página própria da UF.
        fcp_separado_info=Config.FCP_SEPARADO_UF,
        uri_filtros=lambda **kw: uri_filtros(request.args, **kw),
    )


@notas_bp.route('/<int:nota_id>/erro')
def ver_erro_nota(nota_id):
    """
    Retorna o erro detalhado (persistido) das guias com status ERRO de uma nota.

    Usado pelo botão "Ver erro" na listagem de notas — exibe a mensagem
    completa de rejeição do portal GNRE (código/campo/descrição), sem
    depender do flash (que some após o redirect).
    """
    nota = NotaFiscal.query.get_or_404(nota_id)
    guias_erro = GuiaGNRE.query.filter_by(
        nota_id=nota.id,
        status='ERRO'
    ).all()

    dados = {
        'nota_id': nota.id,
        'numnota': nota.numnota,
        'filial': nota.codfilial,
        'uf': nota.uf_destino,
        'guias': []
    }
    for g in guias_erro:
        dados['guias'].append({
            'guia_id': g.id,
            'uf_favorecida': g.uf_favorecida,
            'codigo_receita': g.codigo_receita,
            'valor_total': float(g.valor_total or 0),
            'tentativas_envio': g.tentativas_envio or 0,
            'recibo_lote': g.recibo_lote,
            'codigo_barras': g.codigo_barras,
            'mensagem_erro': g.mensagem_erro or 'Erro não registrado.',
            # Rejeição definitiva da UF (ex.: 326): a guia só se resolve no
            # Portal GNRE — o modal mostra a orientação antes do importador.
            'exige_emissao_manual': bool(g.exige_emissao_manual),
            'data_atualizacao': g.updated_at.strftime('%d/%m/%Y %H:%M') if g.updated_at else None,
        })
    return jsonify(dados)


@notas_bp.route('/<int:nota_id>/reenviar', methods=['POST'])
def reenviar_nota(nota_id):
    """
    Reenvia ao webservice GNRE as guias com status ERRO de uma nota.

    Usado quando uma guia falhou na primeira tentativa (por exemplo,
    erro de comunicação/SAX do portal) — permite nova tentativa sem
    precisar recriar a guia.
    """
    nota = NotaFiscal.query.get_or_404(nota_id)

    # Verificar se há guias em ERRO para esta nota
    guias_erro = GuiaGNRE.query.filter_by(
        nota_id=nota.id,
        status='ERRO'
    ).all()
    if not guias_erro:
        flash(
            f'Nota {nota.numnota} não possui guias em erro para reenviar.',
            'warning'
        )
        return redirect(url_for('notas.listar'))

    try:
        integracao = GNREIntegracaoService()
        reenviadas = integracao.reenviar_guias_erro(nota_id=nota.id)

        if reenviadas:
            flash(
                f'{len(reenviadas)} guia(s) da nota {nota.numnota} '
                f'reenviada(s) com sucesso.',
                'success'
            )
        else:
            # Verificar o estado atual da guia para informar o erro real
            guia_atual = GuiaGNRE.query.filter_by(nota_id=nota.id).first()
            if guia_atual and guia_atual.status == 'ERRO':
                flash(
                    f'Erro ao reenviar GNRE da nota {nota.numnota}: '
                    f'{guia_atual.mensagem_erro or "erro desconhecido"}.',
                    'danger'
                )
            else:
                flash(
                    f'Nenhuma guia da nota {nota.numnota} foi reenviada.',
                    'info'
                )
    except Exception as e:
        db.session.rollback()
        flash(
            f'Erro ao reenviar GNRE da nota {nota.numnota}: {str(e)}',
            'danger'
        )

    return redirect(url_for('notas.listar'))


@notas_bp.route('/<int:nota_id>/integrar-json', methods=['POST'])
def integrar_nota_json(nota_id):
    """
    Integra manualmente uma nota e retorna JSON (para a animação AJAX).

    Mesmo fluxo da rota ``integrar_nota``, porém SEM redirect — permite que
    o frontend exiba a animação de espera de ~30s e o resultado inline.
    """
    try:
        integracao = GNREIntegracaoService()
        resultado = integracao.integrar_nota_manual(nota_id)
        return jsonify(resultado), (200 if resultado.get('sucesso') else 200)
    except Exception as e:
        db.session.rollback()
        return jsonify({'sucesso': False, 'erro': str(e)}), 500


@notas_bp.route('/integrar-lote', methods=['POST'])
def integrar_notas_lote():
    """
    Integra MÚLTIPLAS notas de uma vez (em lote).

    Recebe JSON: {'nota_ids': [1, 2, 3]}.

    Fluxo com agrupamento multi-documentos (UFs com valor mínimo):
    1. Executa em dry_run: se houver notas abaixo do mínimo, retorna
       ``precisa_agrupamento_ma=True`` + lista (frontend abre o modal de
       confirmação e chama /notas/integrar-lote-confirmado). Se não houver,
       prossegue com a emissão normal dos lotes agrupados.
    """
    data = request.get_json(silent=True) or {}
    nota_ids = data.get('nota_ids', [])
    dry_run = bool(data.get('dry_run', True))

    if not nota_ids or not isinstance(nota_ids, list):
        return jsonify({
            'sucesso': False,
            'erro': 'Nenhuma nota selecionada para integração.'
        }), 400

    # Validar IDs
    try:
        nota_ids = [int(n) for n in nota_ids if str(n).isdigit()]
    except (TypeError, ValueError):
        return jsonify({
            'sucesso': False,
            'erro': 'Lista de notas inválida.'
        }), 400

    if not nota_ids:
        return jsonify({
            'sucesso': False,
            'erro': 'Nenhuma nota selecionada para integração.'
        }), 400

    try:
        integracao = GNREIntegracaoService()
        # Envio em LOTES AGRUPADOS (Manual v2.15): divide automaticamente por
        # UF + teto de guias/lote (config gnre.lote_max_guias), envia cada lote
        # numa única mensagem SOAP e consulta o resultado UMA vez (~35s/lote).
        # O usuário seleciona N notas e o sistema divide os lotes sozinho.
        resultado = integracao.integrar_notas_em_lote_agrupado(
            nota_ids,
            permitir_agrupamento_ma=True,
            dry_run=dry_run
        )
        return jsonify(resultado), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({'sucesso': False, 'erro': str(e)}), 500


@notas_bp.route('/integrar-lote-confirmado', methods=['POST'])
def integrar_notas_lote_confirmado():
    """
    Confirma o agrupamento multi-documentos (tipoGnre=1) e executa a emissão.

    Recebe JSON: {'nota_ids': [1, 2, 3]} — chamado pelo modal de confirmação
    quando há notas abaixo do mínimo da UF. Executa com dry_run=False:
    notas abaixo do mínimo são agrupadas em guias consolidadas (is_multi) e
    as demais seguem o fluxo normal de lotes agrupados.
    """
    data = request.get_json(silent=True) or {}
    nota_ids = data.get('nota_ids', [])

    if not nota_ids or not isinstance(nota_ids, list):
        return jsonify({
            'sucesso': False,
            'erro': 'Nenhuma nota selecionada para integração.'
        }), 400

    try:
        nota_ids = [int(n) for n in nota_ids if str(n).isdigit()]
    except (TypeError, ValueError):
        return jsonify({
            'sucesso': False,
            'erro': 'Lista de notas inválida.'
        }), 400

    if not nota_ids:
        return jsonify({
            'sucesso': False,
            'erro': 'Nenhuma nota selecionada para integração.'
        }), 400

    try:
        integracao = GNREIntegracaoService()
        resultado = integracao.integrar_notas_em_lote_agrupado(
            nota_ids,
            permitir_agrupamento_ma=True,
            dry_run=False
        )
        return jsonify(resultado), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({'sucesso': False, 'erro': str(e)}), 500


@notas_bp.route('/<int:nota_id>/reenviar-json', methods=['POST'])
def reenviar_nota_json(nota_id):
    """
    Reenvia as guias ERRO de uma nota e retorna JSON (para a animação AJAX).

    Mesmo fluxo da rota ``reenviar_nota``, porém SEM redirect — permite que
    o frontend exiba a animação de espera de ~30s e o resultado inline.
    """
    nota = NotaFiscal.query.get_or_404(nota_id)

    guias_erro = GuiaGNRE.query.filter_by(
        nota_id=nota.id,
        status='ERRO'
    ).all()
    if not guias_erro:
        return jsonify({
            'sucesso': False,
            'erro': f'Nota {nota.numnota} não possui guias em erro para reenviar.'
        }), 400

    try:
        integracao = GNREIntegracaoService()
        reenviadas = integracao.reenviar_guias_erro(nota_id=nota.id)

        if reenviadas:
            return jsonify({
                'sucesso': True,
                'mensagem': (
                    f'{len(reenviadas)} guia(s) da nota {nota.numnota} '
                    f'reenviada(s) com sucesso.'
                ),
                'status': 'EMITIDA',
                'quantidade': len(reenviadas),
            })

        # Nenhuma reenviada — verificar estado atual da guia
        guia_atual = GuiaGNRE.query.filter_by(nota_id=nota.id).first()
        if guia_atual and guia_atual.status == 'ERRO':
            return jsonify({
                'sucesso': False,
                'status': 'ERRO',
                'guia_id': guia_atual.id,
                'recibo': guia_atual.recibo_lote,
                'erro': guia_atual.mensagem_erro or 'erro desconhecido',
            })
        return jsonify({
            'sucesso': False,
            'erro': f'Nenhuma guia da nota {nota.numnota} foi reenviada.'
        })
    except Exception as e:
        db.session.rollback()
        return jsonify({'sucesso': False, 'erro': str(e)}), 500


def _flash_resultado_integracao(nota, resultado):
    """Traduz o resultado da integração manual em flash (tela sem JavaScript)."""
    status = (resultado.get('status') or '').upper()
    erro = str(resultado.get('erro') or '').strip()
    mensagem = str(resultado.get('mensagem') or '').strip()

    if resultado.get('sucesso'):
        flash(mensagem or f'GNRE da nota {nota.numnota} gerada com sucesso.', 'success')
    elif status == 'NAO_AUTORIZADO':
        # Trava de segurança: não é falha do sistema, é envio não liberado.
        flash(erro or 'Envio ao webservice GNRE não autorizado.', 'warning')
    elif status in ('EM_PROCESSAMENTO', 'ABAIXO_MINIMO'):
        flash(erro, 'info' if status == 'EM_PROCESSAMENTO' else 'warning')
    elif 'já possui GNRE' in erro:
        flash(erro, 'warning')
    elif erro:
        flash(erro, 'danger')
    else:
        flash(f'Integração da nota {nota.numnota} concluída sem guia emitida.', 'info')


@notas_bp.route('/<int:nota_id>/integrar', methods=['POST'])
def integrar_nota(nota_id):
    """
    Gera a GNRE de uma nota fiscal manualmente (a partir da listagem).

    Delega para ``GNREIntegracaoService.integrar_nota_manual`` — a MESMA fonte
    usada pela rota JSON (``/integrar-json``), para as duas telas não divergirem
    na mensagem. Apenas para notas ainda SEM guia ativa.
    """
    nota = NotaFiscal.query.get_or_404(nota_id)
    try:
        resultado = GNREIntegracaoService().integrar_nota_manual(nota.id)
        _flash_resultado_integracao(nota, resultado)
    except Exception as e:
        db.session.rollback()
        flash(f'Erro ao integrar nota {nota.numnota}: {str(e)}', 'danger')

    return redirect(url_for('notas.listar'))
