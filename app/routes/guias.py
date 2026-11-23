"""Blueprint de gestão de guias GNRE."""
import json

from flask import Blueprint, render_template, jsonify, request, Response
from sqlalchemy import or_, func

from app import db
from app.models.guia_gnre import GuiaGNRE
from app.models.nota_fiscal import NotaFiscal
from app.models.lancamento import LancamentoWinthor
from app.models.configuracao import FilialDados, FilialUF
from app.services.gnre_service import GNREService
from app.services.filiais_service import FiliaisService
from app.services.filtros_listagem import parse_filtros, uri_filtros
from app.services.barcode_service import gerar_barcode_base64
from app.services.qrcode_pix_service import gerar_qrcode_pix_base64
from app.services.logger_setup import get_logger
import re
from urllib.parse import urlencode

logger = get_logger('guias', arquivo='app')

guias_bp = Blueprint('guias', __name__)

# Colunas permitidas para ordenação na listagem de guias
CAMPOS_ORDENAVEIS = ['data_vencimento', 'valor_total', 'uf_favorecida', 'status', 'data_emissao']

# Lista de UFs para o filtro (todas as UFs do Brasil)
UFS = ['AC', 'AL', 'AP', 'AM', 'BA', 'CE', 'DF', 'ES', 'GO', 'MA', 'MT', 'MS',
       'MG', 'PA', 'PB', 'PR', 'PE', 'PI', 'RJ', 'RN', 'RS', 'RO', 'RR', 'SC',
       'SP', 'SE', 'TO']

# Limite de guias por lote de impressão (evita travar o navegador/impressora)
LIMITE_IMPRESSAO_LOTE = 50


def _formatadores():
    """Retorna as funções de formatação usadas no template do boleto."""
    def fmt_cnpj_cpf(valor):
        """Formata CNPJ/CPF com máscara (quando o valor tem apenas dígitos)."""
        if not valor:
            return ''
        v = re.sub(r'\D', '', str(valor))
        if len(v) == 11:
            return f"{v[:3]}.{v[3:6]}.{v[6:9]}-{v[9:]}"
        if len(v) == 14:
            return f"{v[:2]}.{v[2:5]}.{v[5:8]}/{v[8:12]}-{v[12:]}"
        return str(valor)

    def fmt_ie(valor):
        """Retorna IE limpa (somente dígitos)."""
        if not valor:
            return ''
        v = re.sub(r'\D', '', str(valor))
        return v

    def fmt_telefone(valor):
        """Formata telefone (11) 99999-9999 / (11) 9999-9999."""
        if not valor:
            return ''
        v = re.sub(r'\D', '', str(valor))
        if len(v) == 11:
            return f"({v[:2]}) {v[2:7]}-{v[7:]}"
        if len(v) == 10:
            return f"({v[:2]}) {v[2:6]}-{v[6:]}"
        return str(valor)

    return fmt_cnpj_cpf, fmt_ie, fmt_telefone


def _montar_dados_guia(guia):
    """Monta o dicionário de dados renderizáveis de uma guia (boleto).

    Reutilizado pela página individual (``mostrar_codigo_barras``) e pela
    impressão em lote (``imprimir``) — evita duplicação de lógica de
    emitente/destinatário/período/código de barras.

    Returns:
        dict com as chaves: guia, nota, notas_multi, eh_multi, total_notas,
        emitente, destinatario, periodo_ref, barcode_data_uri,
        fmt_cnpj_cpf, fmt_ie, fmt_telefone.
    """
    nota = guia.nota if guia.nota_id else None

    # Código de barras gerado no servidor em Interleaved 2 of 5 (ITF) — padrão
    # FEBRABAN de arrecadação. PNG em 300 DPI e data URI.
    barcode_data_uri = None
    if guia.codigo_barras:
        barcode_data_uri = gerar_barcode_base64(guia.codigo_barras)

    # QR Code PIX (imagem) gerado a partir do copia-e-cola retornado pelo portal.
    qrcode_data_uri = gerar_qrcode_pix_base64(guia.qrcode_payload) if guia.qrcode_payload else None

    # ---- Dados do emitente (pagador) ----
    emitente = None
    if nota and nota.codfilial:
        dados_filial = FiliaisService.get_dados_filial(nota.codfilial)
        if dados_filial:
            ie_filial_uf = FilialUF.get_ie(nota.codfilial, guia.uf_favorecida)
            cnpj_filial = FilialUF.get_cnpj(nota.codfilial) or dados_filial.cnpj
            emitente = {
                'razao_social': dados_filial.razao_social or '',
                'cnpj': cnpj_filial or (nota.cgc_filial or ''),
                'ie': ie_filial_uf or (nota.ie_filial or ''),
                'endereco': dados_filial.endereco or '',
                'municipio': dados_filial.cidade or '',
                'uf': dados_filial.uf or '',
                'cep': dados_filial.cep or '',
                'telefone': '',
            }

    # ---- Dados do destinatário (cliente) ----
    destinatario = None
    if nota:
        destinatario = {
            'nome': nota.cliente or '',
            'cnpj': nota.cnpj_cliente or '',
            'ie': nota.ie_cliente or '',
            'municipio': nota.municipio_destino or '',
            'uf': nota.uf_destino or '',
        }

    # ---- Período de referência (mês/ano da emissão) ----
    periodo_ref = ''
    if nota and nota.data_emissao:
        periodo_ref = f"{nota.data_emissao.month:02d}/{nota.data_emissao.year}"

    # ---- Notas vinculadas (guia consolidada tipoGnre=1) ----
    # Guia simples → [nota âncora]; guia multi → todas as notas do grupo.
    notas_vinculadas = []
    if guia.is_multi:
        notas_vinculadas = [v.nota for v in guia.vinculos.all() if v.nota]
    else:
        notas_vinculadas = [nota] if nota else []
    notas_vinculadas.sort(key=lambda n: n.numnota or 0)

    lista_notas = []
    for n in notas_vinculadas:
        lista_notas.append({
            'numnota': n.numnota,
            'especie': n.especie or '',
            'data_emissao': n.data_emissao.strftime('%d/%m/%Y') if n.data_emissao else '—',
            'valor_total': float(n.valor_total or 0),
            'valor_difal_total': float(n.valor_difal_total or 0),
            'valor_fcp_total': float(getattr(n, 'valor_fcp_total', None) or 0),
            'chave_nfe': n.chave_nfe or '',
            'is_ancora': (guia.nota_id == n.id),
        })

    fmt_cnpj_cpf, fmt_ie, fmt_telefone = _formatadores()

    return {
        'guia': guia,
        'nota': nota,
        'notas_multi': lista_notas,
        'eh_multi': bool(getattr(guia, 'is_multi', False)),
        'total_notas': len(lista_notas),
        'emitente': emitente,
        'destinatario': destinatario,
        'periodo_ref': periodo_ref,
        'barcode_data_uri': barcode_data_uri,
        'qrcode_data_uri': qrcode_data_uri,
        'fmt_cnpj_cpf': fmt_cnpj_cpf,
        'fmt_ie': fmt_ie,
        'fmt_telefone': fmt_telefone,
    }


@guias_bp.route('/')
def listar_guias():
    """Página principal de gestão de guias"""
    f = parse_filtros(request.args, CAMPOS_ORDENAVEIS)

    query = GuiaGNRE.query

    # Filtro por status
    if f['status']:
        query = query.filter_by(status=f['status'])

    # Filtro por UF
    if f['uf']:
        query = query.filter_by(uf_favorecida=f['uf'])

    # Filtro por período (data_emissao) — data única também é aplicada
    # data_emissao é DateTime — converte data_fim para fim do dia
    from datetime import datetime
    if f['data_inicio'] and f['data_fim']:
        inicio = datetime.combine(f['data_inicio'], datetime.min.time())
        fim = datetime.combine(f['data_fim'], datetime.max.time())
        query = query.filter(
            GuiaGNRE.data_emissao.between(inicio, fim)
        )
    elif f['data_inicio']:
        inicio = datetime.combine(f['data_inicio'], datetime.min.time())
        query = query.filter(GuiaGNRE.data_emissao >= inicio)
    elif f['data_fim']:
        fim = datetime.combine(f['data_fim'], datetime.max.time())
        query = query.filter(GuiaGNRE.data_emissao <= fim)

    # Filtro por filial (via nota relacionada)
    if f['filial']:
        query = query.join(NotaFiscal, GuiaGNRE.nota_id == NotaFiscal.id)
        query = query.filter(NotaFiscal.codfilial == f['filial'])

    # Busca por código de barras, número de controle ou nota
    if f['busca']:
        termo = f'%{f["busca"].lower()}%'
        query = query.outerjoin(NotaFiscal, GuiaGNRE.nota_id == NotaFiscal.id)
        query = query.filter(
            or_(
                func.lower(GuiaGNRE.codigo_barras).like(termo),
                func.lower(GuiaGNRE.numero_controle).like(termo),
                func.lower(GuiaGNRE.linha_digitavel).like(termo),
                func.cast(NotaFiscal.numnota, db.String).like(termo),
            )
        )

    # Ordenação (validada contra lista permitida)
    coluna = getattr(GuiaGNRE, f['ordenar_por'])
    if f['ordem'] == 'asc':
        query = query.order_by(coluna.asc())
    else:
        query = query.order_by(coluna.desc())

    # Paginação preservando filtros na URL
    guias = query.paginate(page=f['page'], per_page=20, error_out=False)

    # Obter filiais disponíveis (de notas com guia)
    filiais_query = (
        db.session.query(NotaFiscal.codfilial)
        .join(GuiaGNRE, GuiaGNRE.nota_id == NotaFiscal.id)
        .filter(NotaFiscal.codfilial.isnot(None))
        .distinct()
        .order_by(NotaFiscal.codfilial)
        .all()
    )
    filiais = [fila[0] for fila in filiais_query]

    return render_template(
        'guias/listar.html',
        guias=guias,
        filtros=f,
        ufs=UFS,
        filiais=filiais,
        uri_filtros=lambda **kw: uri_filtros(request.args, **kw),
    )


@guias_bp.route('/<int:guia_id>/xml')
def baixar_xml(guia_id):
    """
    Download do XML da GNRE (lote) da guia.

    Gera o XML de lote no formato TLote_GNRE v2.00 (com os campos extras
    da UF/receita) e retorna como attachment para download/inspeção.
    """
    guia = GuiaGNRE.query.get_or_404(guia_id)

    try:
        # Instancia o GNREService com o ambiente do modo de operação
        from app.services.modo_operacao import GerenciadorModo
        ambiente = GerenciadorModo().get_ambiente()
        gnre_service = GNREService(ambiente=ambiente)

        # Garantir que a relação nota->guia esteja carregada
        if guia.nota_id:
            _ = guia.nota  # força lazy load

        xml_bytes = gnre_service.gerar_xml_lote([guia])

        # Nome do arquivo: GNRE_<uf>_<nota>_<id>.xml
        nome_arquivo = f"GNRE_{guia.uf_favorecida or 'UF'}_nota_{guia.nota.numnota if guia.nota else 'X'}_{guia.id}.xml"

        return Response(
            xml_bytes,
            mimetype='application/xml',
            headers={
                'Content-Disposition': f'attachment; filename="{nome_arquivo}"'
            }
        )

    except Exception as e:
        return f"Erro ao gerar XML: {str(e)}", 500


@guias_bp.route('/<int:guia_id>/codigo-barras')
def mostrar_codigo_barras(guia_id):
    """Página do boleto GNRE com código de barras, dados da nota, cliente e emitente."""
    guia = GuiaGNRE.query.get_or_404(guia_id)

    if not guia.codigo_barras:
        return "Código de barras não disponível", 404

    # Medida de segurança (17/08/2026): boletos de notas CANCELADAS/DEVOLVIDAS
    # não podem ser visualizados/reimpressos. A guia da nota cancelada vira
    # CANCELADA (sem código de barras) após a exclusão do PCLANC.
    if guia.nota and guia.nota.status != 'ATIVA':
        return (
            f"Guia da nota {guia.nota.numnota} não disponível para visualização — "
            f"a nota está {guia.nota.status}.",
            403,
        )

    dados = _montar_dados_guia(guia)
    # Query string dos filtros da tela /notas, restaurada no botão "Voltar"
    dados['voltar'] = request.args.get('voltar', '')
    return render_template('guias/codigo_barras.html', **dados)


@guias_bp.route('/imprimir')
def imprimir_guias():
    """
    Impressão de MULTIPLAS guias GNRE (boleto via única por guia — 25/08/2026:
    removida a 2ª via; pagamentos feitos pela internet).

    Duas formas de uso:
    - ``?ids=1,2,3``: imprime apenas as guias selecionadas (até
      ``LIMITE_IMPRESSAO_LOTE``); guias sem código de barras são ignoradas.
    - sem ``ids`` (ou ``?ids=all``): imprime TODAS as guias do resultado
      filtrado atual (período, UF, filial, status, busca) — ignora a
      paginação da listagem.

    Returns:
        Página HTML com os boletos renderizados (pronta para ``window.print()``).
    """
    ids_raw = request.args.get('ids', '').strip()

    if ids_raw and ids_raw.lower() != 'all':
        # ---- Seleção explícita por IDs ----
        try:
            ids = [int(i) for i in ids_raw.split(',') if i.strip().isdigit()]
        except (TypeError, ValueError):
            ids = []

        if not ids:
            return "Nenhuma guia válida selecionada para impressão.", 400

        # Limite de segurança
        ids_unicos = list(dict.fromkeys(ids))[:LIMITE_IMPRESSAO_LOTE]
        # Medida de segurança (17/08/2026): guias de notas CANCELADAS/DEVOLVIDAS
        # não são impressas — apenas notas ATIVAS.
        guias = (
            GuiaGNRE.query.join(NotaFiscal, GuiaGNRE.nota_id == NotaFiscal.id)
            .filter(
                GuiaGNRE.id.in_(ids_unicos),
                GuiaGNRE.codigo_barras.isnot(None),
                GuiaGNRE.codigo_barras != '',
                NotaFiscal.status == 'ATIVA',
            )
            .order_by(GuiaGNRE.data_vencimento, GuiaGNRE.uf_favorecida)
            .all()
        )
    else:
        # ---- Todas as guias com os filtros atuais (ignora paginação) ----
        f = parse_filtros(request.args, CAMPOS_ORDENAVEIS)

        # Medida de segurança (17/08/2026): excluir guias de notas
        # CANCELADAS/DEVOLVIDAS da impressão em lote (apenas ATIVAS).
        query = (
            GuiaGNRE.query.join(NotaFiscal, GuiaGNRE.nota_id == NotaFiscal.id)
            .filter(
                GuiaGNRE.codigo_barras.isnot(None),
                GuiaGNRE.codigo_barras != '',
                NotaFiscal.status == 'ATIVA',
            )
        )

        # Filtro por status
        if f['status']:
            query = query.filter_by(status=f['status'])

        # Filtro por UF
        if f['uf']:
            query = query.filter_by(uf_favorecida=f['uf'])

        # Filtro por período (data_emissao) — data única também é aplicada
        from datetime import datetime
        if f['data_inicio'] and f['data_fim']:
            inicio = datetime.combine(f['data_inicio'], datetime.min.time())
            fim = datetime.combine(f['data_fim'], datetime.max.time())
            query = query.filter(
                GuiaGNRE.data_emissao.between(inicio, fim)
            )
        elif f['data_inicio']:
            inicio = datetime.combine(f['data_inicio'], datetime.min.time())
            query = query.filter(GuiaGNRE.data_emissao >= inicio)
        elif f['data_fim']:
            fim = datetime.combine(f['data_fim'], datetime.max.time())
            query = query.filter(GuiaGNRE.data_emissao <= fim)

        # Filtro por filial (via nota relacionada)
        if f['filial']:
            query = query.join(NotaFiscal, GuiaGNRE.nota_id == NotaFiscal.id)
            query = query.filter(NotaFiscal.codfilial == f['filial'])

        # Busca por código de barras, número de controle ou nota
        if f['busca']:
            termo = f'%{f["busca"].lower()}%'
            query = query.outerjoin(NotaFiscal, GuiaGNRE.nota_id == NotaFiscal.id)
            query = query.filter(
                or_(
                    func.lower(GuiaGNRE.codigo_barras).like(termo),
                    func.lower(GuiaGNRE.numero_controle).like(termo),
                    func.lower(GuiaGNRE.linha_digitavel).like(termo),
                    func.cast(NotaFiscal.numnota, db.String).like(termo),
                )
            )

        # Ordenação padrão por vencimento/UF
        query = query.order_by(GuiaGNRE.data_vencimento, GuiaGNRE.uf_favorecida)

        guias = query.limit(LIMITE_IMPRESSAO_LOTE).all()

    if not guias:
        return "Nenhuma guia com código de barras disponível para impressão.", 404

    # Montar dados renderizáveis de cada guia
    dados_guias = [_montar_dados_guia(g) for g in guias]

    # Query string dos filtros da tela /notas, restaurada no botão "Voltar"
    voltar = request.args.get('voltar', '')

    return render_template(
        'guias/imprimir.html',
        dados_guias=dados_guias,
        total_guias=len(dados_guias),
        limite=LIMITE_IMPRESSAO_LOTE,
        ids_query=urlencode({'ids': ','.join(str(g.id) for g in guias)}),
        voltar=voltar,
    )


@guias_bp.route('/api/guias/<int:guia_id>/consultar', methods=['POST'])
def consultar_guia(guia_id):
    """Consulta situação da guia no webservice GNRE"""
    guia = GuiaGNRE.query.get_or_404(guia_id)

    if not guia.codigo_barras:
        return jsonify({'error': 'Guia sem código de barras'}), 400

    try:
        gnre_service = GNREService()
        resultado = gnre_service.consultar_gnre_por_barras(guia.codigo_barras)

        if resultado:
            # Processar resposta (a implementação completa depende do schema)
            return jsonify({'success': True, 'resposta': resultado.decode('utf-8', errors='replace')})
        return jsonify({'error': 'Falha ao consultar'}), 500

    except Exception as e:
        return jsonify({'error': str(e)}), 500


@guias_bp.route('/<int:guia_id>/pclanc-excluir', methods=['POST'])
def guia_pclanc_excluir(guia_id):
    """
    Exclui do PCLANC o lançamento de UMA nota CANCELADA e NÃO paga (via sistema).

    Acionado pelo botão "Excluir PCLANC" na tela /notas para casos avulsos —
    a exclusão automática já é feita pelo ``reconciliar_pclanc()`` nos fluxos
    manual/automático da integração.

    SEGURANÇA/INTEGRIDADE:
    - A IA NUNCA executa DELETE no Oracle por conta própria; quem aciona é o
      USUÁRIO no botão (confirmação explícita no browser antes da escrita).
    - O serviço LancamentoWinthorService possui guard ``autorizar_escrita=False``
      por padrão; esta rota é um dos pontos autorizados que libera a escrita.
    - TRAVA: só exclui se houver UMA linha no PCLANC e ``DTPAG IS NULL``.
      Se houver mais de uma linha, NÃO exclui — orienta exclusão manual no ERP.

    Returns:
        JSON: {'sucesso': True, 'acao': str, 'recnum': int|None, 'mensagem': str}
              ou {'sucesso': False, 'erro': str}.
    """
    from app.services.lancamento_winthor import LancamentoWinthorService

    guia = GuiaGNRE.query.get_or_404(guia_id)
    nota = guia.nota

    if not nota:
        return jsonify({
            'sucesso': False,
            'erro': f'Guia #{guia.id} não possui nota associada.'
        }), 400

    if nota.status != 'CANCELADA':
        return jsonify({
            'sucesso': False,
            'erro': (
                f'Nota {nota.numnota} está {nota.status} — a exclusão do '
                f'PCLANC é permitida apenas para notas CANCELADAS.'
            )
        }), 400

    lancamento_service = LancamentoWinthorService()
    if not lancamento_service.conectar():
        return jsonify({
            'sucesso': False,
            'erro': 'Falha ao conectar no Oracle (Winthor). Verifique o .env / credenciais.'
        }), 500

    try:
        resultado = lancamento_service.excluir_lancamento_nao_pago(
            nota,
            autorizar_escrita=True
        )
        return jsonify({
            'sucesso': resultado.get('acao') in ('EXCLUIDO', 'PAGO'),
            'acao': resultado.get('acao'),
            'recnum': resultado.get('recnum'),
            'mensagem': resultado.get('mensagem', ''),
        })
    except PermissionError as e:
        return jsonify({'sucesso': False, 'erro': str(e)}), 403
    except Exception as e:
        return jsonify({'sucesso': False, 'erro': str(e)}), 500
    finally:
        lancamento_service.fechar()


@guias_bp.route('/<int:guia_id>/pclanc-sql')
def guia_pclanc_sql(guia_id):
    """
    Monta o script SQL de integração PCLANC de uma guia (valores preenchidos
    pelos dados reais) — pronto para copiar e colar no DBeaver.

    ATENÇÃO: Somente LEITURA — nenhuma escrita é feita no Oracle.
    """
    from app.services.pclanc_sql_service import gerar_pclanc_sql

    guia = GuiaGNRE.query.get_or_404(guia_id)
    try:
        dados = gerar_pclanc_sql(guia)
        return jsonify(dados)
    except Exception as e:
        return jsonify({'erro': str(e)}), 500


@guias_bp.route('/<int:guia_id>/pclanc-lancar', methods=['POST'])
def guia_pclanc_lancar(guia_id):
    """
    Lança a guia no PCLANC do Winthor VIA SISTEMA (INSERT + UPDATE + COMMIT).

    Diferente do modal SQL (somente leitura / copiar-colar), esta rota executa
    a escrita no Oracle de forma CONTROLADA, acionada pelo botão "Lançar no
    PCLANC" na interface — SEMPRE com ``autorizar_escrita=True`` explícito.

    SEGURANÇA (regra mantida do .clinerules):
    - A IA NUNCA executa INSERT/UPDATE/DELETE no Oracle por conta própria.
    - Somente o clique do usuário no sistema aciona esta rota.
    - O serviço LancamentoWinthorService possui guard ``autorizar_escrita=False``
      por padrão; esta rota é o único ponto que libera a escrita autorizada.

    Returns:
        JSON: {'sucesso': True, 'recnum': int} ou {'sucesso': False, 'erro': str}.
    """
    from app.services.lancamento_winthor import LancamentoWinthorService

    guia = GuiaGNRE.query.get_or_404(guia_id)

    # Liberar/verificar a conexão Oracle
    lancamento_service = LancamentoWinthorService()
    if not lancamento_service.conectar():
        return jsonify({
            'sucesso': False,
            'erro': 'Falha ao conectar no Oracle (Winthor). Verifique o .env / credenciais.'
        }), 500

    try:
        # ÚNICO ponto de escrita autorizada no Oracle (acionado pelo usuário)
        recnum = lancamento_service.inserir_lancamento_difal(
            guia,
            autorizar_escrita=True
        )
        return jsonify({
            'sucesso': True,
            'recnum': recnum,
            'mensagem': (
                f'Lançamento realizado com sucesso no PCLANC (RECNUM '
                f'{recnum}) para a guia #{guia.id}.'
            ),
        })

    except PermissionError as e:
        # Guard de segurança bloqueou (não deveria ocorrer nesta rota)
        return jsonify({'sucesso': False, 'erro': str(e)}), 403

    except Exception as e:
        return jsonify({'sucesso': False, 'erro': str(e)}), 500

    finally:
        lancamento_service.fechar()


@guias_bp.route('/pclanc-lancar-lote', methods=['POST'])
def guia_pclanc_lancar_lote():
    """
    Lança MÚLTIPLAS guias no PCLANC do Winthor VIA SISTEMA (INSERT + UPDATE + COMMIT).

    Recebe JSON: {'guia_ids': [1, 2, 3]}.

    Diferente do modal individual, esta rota processa as guias em lote
    (ex.: seleção de várias notas na tela /notas com o botão "Lançar Guias
    no Winthor"). Usa uma ÚNICA conexão Oracle para todas as guias.

    SEGURANÇA (regra mantida do .clinerules):
    - A IA NUNCA executa INSERT/UPDATE/DELETE no Oracle por conta própria.
    - Somente o clique do usuário no sistema aciona esta rota.
    - O serviço LancamentoWinthorService possui guard ``autorizar_escrita=False``
      por padrão; esta rota é outro ponto controlado que libera a escrita
      autorizada (além de ``pclanc-lancar`` individual).

    Returns:
        JSON: {'sucesso': True, 'lancados': [...], 'erros': [...]}
              ou {'sucesso': False, 'erro': str}.
    """
    from app.services.lancamento_winthor import LancamentoWinthorService

    data = request.get_json(silent=True) or {}
    guia_ids = data.get('guia_ids', [])

    if not guia_ids or not isinstance(guia_ids, list):
        return jsonify({
            'sucesso': False,
            'erro': 'Nenhuma guia selecionada para lançamento no PCLANC.'
        }), 400

    try:
        guia_ids = [int(g) for g in guia_ids if str(g).isdigit()]
    except (TypeError, ValueError):
        return jsonify({'sucesso': False, 'erro': 'Lista de guias inválida.'}), 400

    if not guia_ids:
        return jsonify({
            'sucesso': False,
            'erro': 'Nenhuma guia válida selecionada para lançamento.'
        }), 400

    # Liberar/verificar a conexão Oracle UMA vez para todo o lote
    lancamento_service = LancamentoWinthorService()
    if not lancamento_service.conectar():
        return jsonify({
            'sucesso': False,
            'erro': 'Falha ao conectar no Oracle (Winthor). Verifique o .env / credenciais.'
        }), 500

    lancados = []
    erros = []
    try:
        for guia_id in guia_ids:
            guia = GuiaGNRE.query.get(guia_id)
            if not guia:
                erros.append({'guia_id': guia_id, 'erro': 'Guia não encontrada.'})
                continue
            try:
                recnum = lancamento_service.inserir_lancamento_difal(
                    guia,
                    autorizar_escrita=True
                )
                lancados.append({
                    'guia_id': guia.id,
                    'numnota': guia.nota.numnota if guia.nota else None,
                    'recnum': recnum,
                })
            except PermissionError as e:
                erros.append({'guia_id': guia.id, 'erro': str(e)})
            except Exception as e:
                erros.append({'guia_id': guia.id, 'erro': str(e)})

        return jsonify({
            'sucesso': len(lancados) > 0,
            'total': len(guia_ids),
            'lancados': lancados,
            'erros': erros,
            'mensagem': (
                f'{len(lancados)} guia(s) lançada(s) no PCLANC '
                f'(de {len(guia_ids)} selecionada(s)).'
            ),
        })

    except Exception as e:
        return jsonify({'sucesso': False, 'erro': str(e)}), 500

    finally:
        lancamento_service.fechar()


@guias_bp.route('/<int:guia_id>/recibo')
def detalhes_recibo(guia_id):
    """
    Retorna os dados persistidos do recibo/protocolo GNRE de uma guia
    (SEM chamar o webservice — apenas o que já foi salvo no banco).

    Usado pelo modal "Recibo / Protocolo GNRE" na tela /notas para exibir:
    - Número do protocolo, data/hora de recepção, tempo estimado;
    - Situação do lote (código + descrição);
    - Guias do lote: receita, UF, CNPJ, valor, versão, situação e motivos
      (o JSON salvo em ``resultado_processamento`` espelha o portal).
    """
    guia = GuiaGNRE.query.get_or_404(guia_id)

    # Parse do JSON preservado (resultado da última consulta do lote)
    resultado_parseado = None
    if guia.resultado_processamento:
        try:
            resultado_parseado = json.loads(guia.resultado_processamento)
        except (ValueError, TypeError):
            resultado_parseado = None

    nota = guia.nota if guia.nota_id else None

    return jsonify({
        'guia_id': guia.id,
        'numnota': nota.numnota if nota else None,
        'filial': nota.codfilial if nota else None,
        'uf': guia.uf_favorecida,
        'codigo_receita': guia.codigo_receita,
        'status': guia.status,
        'ambiente_integracao': guia.ambiente_integracao,
        'recibo_lote': guia.recibo_lote,
        'data_hora_recibo': guia.data_hora_recibo,
        'tempo_estimado_proc': guia.tempo_estimado_proc,
        'situacao_lote_codigo': guia.situacao_lote_codigo,
        'situacao_lote_descricao': guia.situacao_lote_descricao,
        'tentativas_envio': guia.tentativas_envio or 0,
        'ultima_consulta': guia.ultima_consulta.strftime('%d/%m/%Y %H:%M:%S') if guia.ultima_consulta else None,
        'mensagem_erro': guia.mensagem_erro,
        'codigo_barras': guia.codigo_barras,
        'linha_digitavel': guia.linha_digitavel,
        # ``arquivo_pdf`` é BLOB (bytes) e não pode ir no JSON do modal — o
        # importador grava o PDF/TXT original ali. Só o indicador vai para a tela.
        'arquivo_importado': bool(guia.arquivo_pdf),
        # Rejeição definitiva da UF (ex.: 326): a guia só se resolve emitindo
        # no Portal GNRE — o modal mostra a orientação + o bloco de importação.
        'exige_emissao_manual': bool(guia.exige_emissao_manual),
        'resultado_processamento': resultado_parseado,
    })


@guias_bp.route('/<int:guia_id>/importar-guia', methods=['POST'])
def importar_guia(guia_id):
    """
    Registra manualmente uma guia emitida FORA do webservice (PDF do portal ou
    TXT do lote) — plano B quando o retorno da UF falha.

    Origem (07/11/2026, NF 3424/RR): o portal processou a guia com sucesso
    (protocolo 26000553918119), mas o lote devolvido ao webservice fechou em
    erro 703 ("Falha na validação do retorno da UF") e a guia ficava presa em
    ERRO sem código de barras para pagamento e lançamento no PCLANC.

    O arquivo é conferido contra a guia (valor, UF, chave da NF-e, nº de
    controle) por ``app.services.importacao_guia``; qualquer divergência
    recusa a importação sem alterar nada.

    Returns:
        JSON: {'sucesso': True, 'mensagem': str, 'dados': {...}} ou
              {'sucesso': False, 'erro': str} com HTTP 400/409/500.
    """
    from sqlalchemy.exc import IntegrityError

    from app.services.importacao_guia import ImportacaoInvalida, registrar_guia_importada

    guia = GuiaGNRE.query.get_or_404(guia_id)
    arquivo = request.files.get('arquivo')
    if arquivo is None or not (arquivo.filename or '').strip():
        return jsonify({
            'sucesso': False,
            'erro': 'Selecione o PDF da guia ou o TXT do lote.',
        }), 400

    try:
        dados = registrar_guia_importada(guia, arquivo.filename, arquivo.read())
        db.session.commit()
    except ImportacaoInvalida as erro:
        db.session.rollback()
        return jsonify({'sucesso': False, 'erro': str(erro)}), 400
    except IntegrityError:
        db.session.rollback()
        logger.error(
            f'Importação recusada: código de barras já registrado | guia_id={guia_id}'
        )
        return jsonify({
            'sucesso': False,
            'erro': (
                'O código de barras deste arquivo já está registrado em outra guia — '
                'provavelmente a guia já foi importada antes.'
            ),
        }), 409
    except Exception as erro:
        db.session.rollback()
        logger.error(f'Erro ao importar guia {guia_id}: {erro}')
        return jsonify({'sucesso': False, 'erro': f'Falha ao importar a guia: {erro}'}), 500

    logger.info(
        f'Guia importada de arquivo | guia_id={guia.id} | '
        f'nota={guia.nota.numnota if guia.nota else "?"} | uf={guia.uf_favorecida} | '
        f'codigo_barras={guia.codigo_barras} | arquivo={dados.get("arquivo_nome")} '
        f'({dados.get("arquivo_tamanho", 0)} bytes)'
    )

    mensagem = (
        f'Guia #{guia.id} registrada como EMITIDA com o código de barras '
        f'{guia.codigo_barras}.'
    )

    return jsonify({'sucesso': True, 'mensagem': mensagem, 'dados': dados})


@guias_bp.route('/<int:guia_id>/cancelar', methods=['POST'])
def cancelar_guia(guia_id):
    """
    Cancela uma guia GNRE (status CANCELADA), permitindo nova integração
    da mesma nota.

    Regras:
    - Recusa guias PAGA ou CANCELADA.
    - Se houver lançamento PCLANC ATIVO (status != 'CANCELADO'):
        * DTPAGTO preenchido (pago) → bloqueia cancelamento (erro 400).
        * DTPAGTO IS NULL (não pago) → exclui do PCLANC (Oracle) e marca
          local CANCELADO, permitindo o cancelamento da guia.
    - Grava o motivo de cancelamento (opcional, enviado pelo usuário).
    - Limpa código de barras / linha digitável / PIX (campo é UNIQUE no
      banco — sem isso, a reemissão da mesma nota colidiria com o valor).
    - Mantém recibo_lote / resultado_processamento para auditoria.

    Returns:
        JSON: {'sucesso': True, 'mensagem': str} ou {'sucesso': False, 'erro': str}.
    """
    from app.services.lancamento_winthor import LancamentoWinthorService

    guia = GuiaGNRE.query.get_or_404(guia_id)

    if guia.status == 'CANCELADA':
        return jsonify({
            'sucesso': False,
            'erro': f'Guia #{guia.id} já está cancelada.'
        }), 400

    if guia.status == 'PAGA':
        return jsonify({
            'sucesso': False,
            'erro': f'Guia #{guia.id} já foi paga — não é possível cancelar.'
        }), 400

    # Verificar lançamentos PCLANC ativos (25/08/2026):
    # - Se houver lançamento PAGO (DTPAGTO preenchido) → bloqueia cancelamento.
    # - Se houver lançamento NÃO PAGO → exclui do PCLANC e permite cancelamento.
    lancamentos_ativos = guia.lancamentos.filter(LancamentoWinthor.status != 'CANCELADO').all()
    pclanc_excluidos = []

    if lancamentos_ativos:
        # Instanciar serviço e conectar ao Oracle
        lancamento_service = LancamentoWinthorService()
        try:
            if not lancamento_service.conectar():
                return jsonify({
                    'sucesso': False,
                    'erro': 'Oracle indisponível — não foi possível verificar lançamentos PCLANC.'
                }), 500

            # Excluir lançamentos não pagos (clique do usuário = autorização explícita)
            resultado = lancamento_service.excluir_lancamentos_guia(
                guia,
                autorizar_escrita=True
            )

            # Se houver lançamentos PAGOS → bloqueia cancelamento
            if resultado['pagos']:
                return jsonify({
                    'sucesso': False,
                    'erro': (
                        f'Guia #{guia.id} possui lançamento PCLANC PAGO '
                        f'(DTPAGTO preenchido, RECNUM={resultado["pagos"]}) — '
                        f'não é possível cancelar.'
                    )
                }), 400

            # Lançamentos não pagos foram excluídos com sucesso
            pclanc_excluidos = resultado['excluidos']

        except Exception as e:
            db.session.rollback()
            logger.error(f"Erro ao excluir lançamentos PCLANC da guia #{guia.id}: {e}")
            return jsonify({
                'sucesso': False,
                'erro': f'Erro ao excluir lançamentos PCLANC: {str(e)}'
            }), 500
        finally:
            lancamento_service.fechar()

    try:
        data = request.get_json(silent=True) or {}
        motivo = (data.get('motivo') or '').strip()[:200]

        guia.status = 'CANCELADA'
        guia.motivo_cancelamento = motivo or 'Cancelada pelo usuário'
        # Limpa campos de cobrança (UNIQUE no banco) para permitir a reemissão
        guia.codigo_barras = None
        guia.linha_digitavel = None
        guia.qrcode_payload = None
        # Mantém recibo_lote / resultado_processamento para auditoria
        guia.data_pagamento = None
        db.session.commit()

        logger.info(
            f"Guia cancelada | guia_id={guia.id} | nota={guia.nota.numnota if guia.nota else '?'} | "
            f"uf={guia.uf_favorecida} | motivo={guia.motivo_cancelamento} | "
            f"pclanc_excluidos={pclanc_excluidos}"
        )

        mensagem = (
            f'Guia #{guia.id} da nota {guia.nota.numnota if guia.nota else "?"} '
            f'cancelada. A nota ficou disponível para nova integração.'
        )
        if pclanc_excluidos:
            mensagem += f' Lançamento(s) PCLANC RECNUM={pclanc_excluidos} excluído(s) (não pago).'

        return jsonify({
            'sucesso': True,
            'mensagem': mensagem,
        })

    except Exception as e:
        db.session.rollback()
        return jsonify({'sucesso': False, 'erro': str(e)}), 500


@guias_bp.route('/<int:guia_id>/reconsultar', methods=['POST'])
def reconsultar_recibo(guia_id):
    """
    Reconsulta o protocolo (recibo) de uma guia no portal GNRE.

    Esse endpoint usa o método central ``GNREIntegracaoService.reconsultar_recibo``
    (mesmo caminho usado pela reconsulta automática do scheduler) e retorna o
    resultado estruturado para o frontend atualizar o modal e a tabela.
    """
    from app.services.gnre_integracao_service import GNREIntegracaoService

    guia = GuiaGNRE.query.get_or_404(guia_id)
    if not guia.recibo_lote:
        return jsonify({
            'sucesso': False,
            'erro': 'Guia sem protocolo (recibo) para reconsultar.'
        }), 400

    try:
        integracao = GNREIntegracaoService()
        resultado = integracao.reconsultar_recibo(guia_id, origem='manual')

        # Os campos são serializáveis (dict simples) — retornar diretamente.
        http_status = 200 if resultado.get('sucesso') or resultado.get('skipped') else 200
        return jsonify(resultado), http_status

    except Exception as e:
        db.session.rollback()
        return jsonify({'sucesso': False, 'erro': str(e)}), 500
