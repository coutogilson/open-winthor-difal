"""Blueprint do painel de integração GNRE."""
import os

from flask import Blueprint, render_template, request, jsonify
from app.services.gnre_integracao_service import (
    GNREIntegracaoService,
    FluxoJaEmAndamento,
)
from app.services.modo_operacao import GerenciadorModo, ModoOperacao
from app.services.query_registry import QUERIES, validar_bind_variables
from app.services.logger_setup import LOG_DIR, LOG_CAMINHOS
from app.services.filiais_service import FiliaisService
from app.models.nota_fiscal import NotaFiscal
from app.models.guia_gnre import GuiaGNRE
from datetime import datetime

integracao_bp = Blueprint('integracao', __name__, url_prefix='/integracao')

gerenciador_modo = GerenciadorModo()
integracao_service = GNREIntegracaoService()


@integracao_bp.route('/')
def painel():
    """Painel de controle da integração"""
    modo_atual = gerenciador_modo.modo_atual
    return render_template(
        'integracao/painel.html',
        modo_atual=modo_atual,
        modos=ModoOperacao,
        today=datetime.now(),
        log_dir=LOG_DIR,
        log_caminhos=LOG_CAMINHOS
    )


@integracao_bp.route('/executar-automatico', methods=['POST'])
def executar_automatico():
    """
    Executa processamento automático (fluxo completo do dia atual).

    Usa o MESMO método do job agendado do scheduler
    (``SchedulerService.job_integracao_automatica``), garantindo que o botão
    "Processar Automaticamente" execute exatamente a mesma lógica do modo
    automático (sincronizar -> emitir GNRE -> lançar PCLANC -> verificar
    pagamentos/cancelamentos). Evita duplicação de regra.
    """
    from app.services.scheduler_service import get_scheduler
    scheduler = get_scheduler()
    if scheduler is None:
        return jsonify({'erro': 'Scheduler não inicializado. Verifique o serviço.'}), 500

    try:
        resultado = scheduler.job_integracao_automatica()
        # 409 quando o fluxo foi recusado por já existir outro em andamento:
        # o painel exibe o motivo em vez de um erro genérico.
        if resultado.get('ocupado'):
            return jsonify(resultado), 409
        return jsonify(resultado)
    except Exception as e:
        return jsonify({'erro': str(e)}), 500


@integracao_bp.route('/processar-manual', methods=['POST'])
def processar_manual():
    """
    Processamento manual com parâmetros
    ATENÇÃO: Mesmo em manual, a emissão GNRE via webservice requer
    autorização explícita (guard de segurança).
    """
    if not request.is_json:
        return jsonify({
            'erro': 'Content-Type deve ser application/json'
        }), 400

    data = request.get_json()
    if data is None:
        return jsonify({
            'erro': 'Corpo da requisição deve ser um JSON válido'
        }), 400

    try:
        data_inicio = datetime.strptime(data['data_inicio'], '%Y-%m-%d') if data.get('data_inicio') else None
        data_fim = datetime.strptime(data['data_fim'], '%Y-%m-%d') if data.get('data_fim') else None

        if data_inicio and data_fim and data_inicio > data_fim:
            return jsonify({
                'erro': 'Data início não pode ser maior que data fim'
            }), 400

        emitir_guias = data.get('emitir_guias', True)
        gerar_lancamentos = data.get('gerar_lancamentos', True)

        resultado = integracao_service.processar_manual(
            data_inicio=data_inicio,
            data_fim=data_fim,
            emitir_guias=emitir_guias,
            gerar_lancamentos=gerar_lancamentos
        )

        return jsonify(resultado)

    except FluxoJaEmAndamento as e:
        # Já existe um processamento (automático ou manual) rodando: responde
        # na hora, sem deixar o painel pendurado disputando o banco.
        return jsonify({'erro': str(e), 'ocupado': True}), 409
    except (KeyError, ValueError) as e:
        return jsonify({
            'erro': f'Parâmetros inválidos: {str(e)}'
        }), 400
    except Exception as e:
        return jsonify({'erro': str(e)}), 500


@integracao_bp.route('/progresso')
def progresso_integracao():
    """
    Retorna o progresso atual do processamento (para polling no painel).

    O estado é mantido em memória pelo serviço ``progresso_integracao``.
    Permite exibir barra de progresso, etapa atual e tempo decorrido
    enquanto o processamento manual/automático roda de forma síncrona.
    """
    from app.services import progresso_integracao as progresso_svc
    return jsonify(progresso_svc.get_progresso())


@integracao_bp.route('/status')
def status_integracao():
    """Retorna status atual da integração"""
    status = {
        'modo': gerenciador_modo.modo_atual.value,
        'ambiente': gerenciador_modo.get_ambiente(),
        'notas_pendentes': NotaFiscal.query.filter_by(tem_difal=True, status='ATIVA').filter(~NotaFiscal.guias.any()).count(),
        'guias_emitidas': GuiaGNRE.query.filter_by(status='EMITIDA').count(),
        'guias_pagas': GuiaGNRE.query.filter_by(status='PAGA').count(),
        'guias_erro': GuiaGNRE.query.filter_by(status='ERRO').count()
    }

    return jsonify(status)


@integracao_bp.route('/status-reconsulta')
def status_reconsulta():
    """
    Retorna a configuração atual da reconsulta de protocolos (GNRE).

    Usado pelo modal "Recibo / Protocolo GNRE" na tela /notas para informar
    ao usuário se a reconsulta automática está ativa, o intervalo do job e
    o teto de tentativas — além de contar as guias pendentes de reconsulta.
    """
    from config.config import Config
    from app.services.config_runtime import get_int

    # Guias com recibo em estado pendente (EM_PROCESSAMENTO ou ERRO)
    guias_reconsultaveis = GuiaGNRE.query.filter(
        GuiaGNRE.recibo_lote.isnot(None),
        GuiaGNRE.recibo_lote != '',
        GuiaGNRE.status.in_(['EM_PROCESSAMENTO', 'ERRO'])
    ).count()

    # Valores efetivos (overlay em configuracoes_sistema com fallback config.toml).
    # automatica/intervalo_segundos são lidos no startup do scheduler (Grupo B) —
    # exibimos o valor de config.toml como referência; as demais chaves podem ser
    # ajustadas em tempo de execução pela tela /configuracao/parametros.
    return jsonify({
        'automatica': bool(Config.GNRE_RECONSULTA_AUTOMATICA),
        'intervalo_segundos': Config.GNRE_RECONSULTA_INTERVALO_SEGUNDOS,
        'max_tentativas': get_int(
            'gnre_reconsulta_max_tentativas',
            Config.GNRE_RECONSULTA_MAX_TENTATIVAS
        ),
        'intervalo_por_guia_segundos': get_int(
            'gnre_reconsulta_intervalo_por_guia_segundos',
            Config.GNRE_RECONSULTA_INTERVALO_POR_GUIA_SEGUNDOS
        ),
        'guias_reconsultaveis': guias_reconsultaveis,
    })


@integracao_bp.route('/verificar', methods=['GET'])
def verificar_integracao():
    """
    Diagnóstico da integração: conexão Oracle e consulta do dia.
    Exibe a query executada e o local dos logs.
    (SOMENTE LEITURA no Oracle)
    """
    try:
        from app.services.winthor_sync import WinthorSyncService

        data_inicio = request.args.get('data_inicio')
        data_fim = request.args.get('data_fim')

        if not data_inicio or not data_fim:
            hoje = datetime.now()
            data_inicio = hoje.replace(hour=0, minute=0, second=0).strftime('%Y-%m-%d')
            data_fim = hoje.strftime('%Y-%m-%d')

        filiais = request.args.get('filiais')
        if filiais:
            filiais = [f.strip() for f in filiais.split(',') if f.strip()]
        else:
            filiais = None

        # Reutiliza o serviço de sincronização para obter a query e executar
        winthor_service = WinthorSyncService()

        # Tentar conexão e consulta (somente leitura)
        connection = winthor_service.conectar()
        conexao_ok = connection is not None
        if connection:
            winthor_service.liberar_conexao(connection)

        filiais_efetivas = filiais or FiliaisService.get_filiais_ativas()

        resultado = {
            'conexao_oracle': conexao_ok,
            'data_inicio': data_inicio,
            'data_fim': data_fim,
            'filiais': filiais_efetivas,
            'log_dir': LOG_DIR,
            'log_arquivos': {
                'app': LOG_CAMINHOS['app'],
                'sync': LOG_CAMINHOS['sync'],
                'gnre': LOG_CAMINHOS['gnre'],
                'erros': LOG_CAMINHOS['erros'],
            },
        }

        # Executar consulta de notas (somente leitura)
        try:
            notas = winthor_service.sincronizar_notas_difal(
                data_inicio,
                data_fim,
                filiais=filiais
            )
            resultado['query_executada'] = True
            resultado['notas_encontradas'] = len(notas)
        except Exception as e:
            resultado['query_executada'] = False
            resultado['erro_query'] = str(e)

        return jsonify(resultado)

    except Exception as e:
        return jsonify({'erro': str(e)}), 500


@integracao_bp.route('/logs', methods=['GET'])
def ver_logs():
    """
    Retorna o conteúdo dos arquivos de log (últimas N linhas).
    Query params:
        arquivo: 'app' | 'sync' | 'gnre' | 'erros' (default 'sync')
        linhas: número de linhas (default 100)
    """
    arquivo = request.args.get('arquivo', 'sync')
    linhas = request.args.get('linhas', 100, type=int)

    if arquivo not in LOG_CAMINHOS:
        return jsonify({'erro': f'Arquivo de log inválido: {arquivo}'}), 400

    caminho = LOG_CAMINHOS[arquivo]
    if not os.path.exists(caminho):
        return jsonify({'erro': f'Arquivo de log não encontrado: {caminho}'}), 404

    try:
        with open(caminho, 'r', encoding='utf-8', errors='replace') as f:
            todas_linhas = f.readlines()
        ultimas = todas_linhas[-linhas:] if len(todas_linhas) > linhas else todas_linhas
        return jsonify({
            'arquivo': caminho,
            'total_linhas': len(todas_linhas),
            'linhas_exibidas': len(ultimas),
            'conteudo': ''.join(ultimas)
        })
    except Exception as e:
        return jsonify({'erro': f'Erro ao ler log: {str(e)}'}), 500


@integracao_bp.route('/queries', methods=['GET'])
def listar_queries():
    """
    Retorna todas as queries SQL centralizadas no registry.
    As queries de ESCRITA são mascaradas (não exibem o SQL completo em produção).
    """
    # Montar lista segura (sem expor SQL de escrita por padrão)
    queries = []
    for chave, meta in QUERIES.items():
        item = {
            'chave': chave,
            'grupo': meta.get('grupo', ''),
            'nome': meta.get('nome', chave),
            'descricao': meta.get('descricao', ''),
            'permissao': meta.get('permissao', 'LEITURA'),
            'bind_vars': meta.get('bind_vars', []),
            'sql': meta.get('sql', ''),
        }
        # Para queries de escrita, ocultar SQL em produção
        if meta.get('permissao') == 'ESCRITA' and gerenciador_modo.is_producao():
            item['sql'] = '[OCULTO - Query de escrita em ambiente de produção]'
        queries.append(item)

    return jsonify({'queries': queries})


@integracao_bp.route('/validar-xml', methods=['GET'])
def validar_xml_gnre():
    """
    Gera o XML de uma guia/nota e valida contra o XSD oficial (SEM ENVIO).
    Query params:
        nota_id: ID da nota (cria guia em memória, sem persistir).
        guia_id: ID da guia existente no SQLite.
    """
    from app import db
    from app.models.nota_fiscal import NotaFiscal
    from app.models.guia_gnre import GuiaGNRE
    from app.services.gnre_service import GNREService
    from app.services.fcp_separado import valores_gnre_para_nota
    from app.services.config_runtime import data_vencimento_gnre, get_str
    from app.services.validacao_xsd import validar_xml_lote
    from config.config import Config

    nota_id = request.args.get('nota_id', type=int)
    guia_id = request.args.get('guia_id', type=int)

    try:
        amb = gerenciador_modo.get_ambiente()
        svc = GNREService(ambiente=amb)

        if guia_id:
            guia = db.session.get(GuiaGNRE, guia_id)
            if not guia:
                return jsonify({'erro': f'Guia {guia_id} não encontrada'}), 404
            xml = svc.gerar_xml_lote([guia])
            origem = f'guia id={guia.id} uf={guia.uf_favorecida} valor={guia.valor_total}'
        else:
            nota = db.session.get(NotaFiscal, nota_id) if nota_id else None
            if not nota:
                nota = NotaFiscal.query.filter_by(tem_difal=True, status='ATIVA').first()
            if not nota:
                return jsonify({'erro': 'Nenhuma nota encontrada'}), 404

            principal, fecp, total = valores_gnre_para_nota(nota)
            guia = GuiaGNRE(
                nota_id=nota.id,
                uf_favorecida=nota.uf_destino,
                codigo_receita=get_str('gnre_receita_padrao', Config.GNRE_RECEITA_PADRAO),
                valor_principal=principal,
                valor_fecp=fecp,
                valor_total=total,
                data_vencimento=data_vencimento_gnre(nota),
                status='PENDENTE'
            )
            guia.nota = nota
            guia.id = nota.id
            xml = svc.gerar_xml_lote([guia])
            origem = f'nota id={nota.id} numnota={nota.numnota} uf={nota.uf_destino}'

        resultado = validar_xml_lote(xml)
        return jsonify({
            'origem': origem,
            'ambiente': amb,
            'valido': resultado['valido'],
            'erros': resultado['erros'],
            'xml': xml.decode('utf-8'),
        })

    except Exception as e:
        return jsonify({'erro': str(e)}), 500


@integracao_bp.route('/validar-sql', methods=['GET', 'POST'])
def validar_sql():
    """
    Valida bind variables de uma query do registry.
    GET: valida todas as queries e retorna o resumo.
    POST: valida uma query específica (por chave).
    """
    from app.services.query_registry import validar_bind_variables

    if request.method == 'POST':
        data = request.get_json(silent=True) or {}
        chave = data.get('chave', '')
        if chave not in QUERIES:
            return jsonify({'erro': f'Query "{chave}" não encontrada'}), 404

        meta = QUERIES[chave]
        sql = meta.get('sql', '')
        resultado = validar_bind_variables(sql)
        resultado['chave'] = chave
        resultado['nome'] = meta.get('nome', chave)
        return jsonify(resultado)

    # GET - validar todas
    resultados = []
    for chave, meta in QUERIES.items():
        resultado = validar_bind_variables(meta.get('sql', ''))
        resultado['chave'] = chave
        resultado['nome'] = meta.get('nome', chave)
        resultado['permissao'] = meta.get('permissao', 'LEITURA')
        resultados.append(resultado)

    total = len(resultados)
    validas = sum(1 for r in resultados if r['valido'])
    return jsonify({
        'total': total,
        'validas': validas,
        'invalidas': total - validas,
        'resultados': resultados
    })