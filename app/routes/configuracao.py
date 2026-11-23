"""Blueprint de configuração do sistema."""
import os
from flask import Blueprint, render_template, request, redirect, url_for, flash, send_file
from app.models.configuracao import (
    FornecedorUF,
    ParametroLancamento,
    ConfiguracaoSistema,
    FilialUF,
)
from app.services.modo_operacao import GerenciadorModo, ModoOperacao
from app.services.filiais_service import FiliaisService
from app.services import backup_service
from app.services.config_runtime import (
    get_bool,
    get_int,
    get_list,
    obter_dias_vencimento,
    set_valor,
)
from app.services.scheduler_service import get_scheduler
from app.services.logger_setup import get_logger
from app.services import vinculo_sefaz
from app import db
from config.config import Config

logger = get_logger('configuracao', arquivo='app')

config_bp = Blueprint('configuracao', __name__, url_prefix='/configuracao')

# Inicializar gerenciador de modo
gerenciador_modo = GerenciadorModo()

# Contas de receita possíveis (GNRE)
CONTAS_RECEITA = [
    ('100013', 'ICMS Comunicação'),
    ('100021', 'ICMS Energia Elétrica'),
    ('100030', 'ICMS Transporte'),
    ('100048', 'ICMS Substituição Tributária por Apuração'),
    ('100056', 'ICMS Importação'),
    ('100080', 'ICMS Recolhimentos Especiais'),
    ('100099', 'ICMS Substituição Tributária por Operação'),
    ('100102', 'ICMS Consumidor Final Não Contribuinte Outra UF por Operação'),
    ('100110', 'ICMS Consumidor Final Não Contribuinte Outra UF por Apuração'),
    ('500011', 'Multa p/ infração à obrigação acessória'),
]


@config_bp.route('/')
def index():
    """Página principal de configurações"""
    return render_template('configuracao/index.html')


@config_bp.route('/fornecedores')
def listar_fornecedores():
    """Lista fornecedores por UF e o resultado da última conferência de CNPJ.

    A conferência (``/fornecedores/conferir-cnpj``) é um POST: ela consulta o
    ERP e grava o vínculo/resultado no SQLite local. Esta tela só lê o que
    ficou gravado — nada de abrir conexão Oracle a cada carregamento.
    """
    fornecedores = FornecedorUF.query.order_by(FornecedorUF.uf).all()
    verificacoes = [
        f.cnpj_verificado_em for f in fornecedores if f.cnpj_verificado_em
    ]
    faltantes = [f for f in fornecedores if f.cnpj_situacao == vinculo_sefaz.AUSENTE]
    return render_template(
        'configuracao/fornecedores.html',
        fornecedores=fornecedores,
        faltantes=faltantes,
        total_ausentes=len(faltantes),
        total_divergentes=sum(
            1 for f in fornecedores if f.cnpj_situacao == vinculo_sefaz.DIVERGENTE
        ),
        # UFs sem CNPJ da SEFAZ cadastrado: o catálogo veio da internet com
        # 15 UFs e depende do usuário completar as demais.
        ufs_sem_cnpj=[f.uf for f in fornecedores if not f.cnpj_sefaz],
        ultima_conferencia=max(verificacoes) if verificacoes else None,
        formatar_cnpj=vinculo_sefaz.formatar_cnpj,
    )


@config_bp.route('/fornecedores/conferir-cnpj', methods=['POST'])
def conferir_cnpj_fornecedores():
    """Confere e vincula o fornecedor de cada UF pelo CNPJ da SEFAZ.

    *"Crie um script executável na tela de cadastro para vincular o CNPJ da
    SEFAZ de cada UF e ao cadastro de fornecedor no Oracle/Winthor"* (pedido
    de 23/11/2026).

    Somente leitura no Oracle (PCFORNEC); a gravação é no SQLite local. Em
    divergência, o cadastro da tela prevalece e a tela mostra o CNPJ correto.
    """
    try:
        resumo = vinculo_sefaz.conferir()
    except vinculo_sefaz.ErroConsultaWinthor as e:
        logger.error('Conferência de CNPJ SEFAZ sem acesso ao Winthor: %s', e)
        flash(f'Conferência de CNPJ não executada: {e}', 'danger')
        return redirect(url_for('configuracao.listar_fornecedores'))

    categoria = 'success'
    if resumo.faltantes or resumo.divergentes:
        categoria = 'warning'
    flash(f'Conferência de CNPJ da SEFAZ: {resumo.resumo_texto()}.', categoria)
    return redirect(url_for('configuracao.listar_fornecedores'))


@config_bp.route('/fornecedores/<int:id>/usar-fornecedor-cnpj', methods=['POST'])
def usar_fornecedor_cnpj(id):
    """Botão **Usar este**: vincula a UF ao fornecedor que tem o CNPJ da SEFAZ.

    Pedido do usuário (23/11/2026): *"Faltou a função de vincular, isto é, o
    sistema identificar o código que está no winthor e vincular no sistema?
    'Usar este'"*.

    O alvo é reconferido no ERP na hora do clique (o formulário não manda
    código nenhum): vale o fornecedor ativo com o CNPJ da SEFAZ da UF —
    ``vinculo_sefaz.aplicar_fornecedor_do_cnpj`` só age quando ele é único.
    """
    fornecedor = FornecedorUF.query.get_or_404(id)
    try:
        resultado = vinculo_sefaz.aplicar_fornecedor_do_cnpj(fornecedor)
    except vinculo_sefaz.ErroConsultaWinthor as e:
        logger.error('Usar este: sem acesso ao Winthor: %s', e)
        flash(f'Não foi possível vincular pelo Winthor: {e}', 'danger')
        return redirect(url_for('configuracao.listar_fornecedores'))

    flash(resultado.mensagem, 'success' if resultado.vinculou else 'warning')
    return redirect(url_for('configuracao.listar_fornecedores'))


@config_bp.route('/fornecedores/novo', methods=['GET', 'POST'])
def cadastrar_fornecedor():
    """Cadastra novo fornecedor por UF"""
    if request.method == 'POST':
        try:
            cnpj_sefaz = _cnpj_do_formulario()
            uf = request.form['uf'].upper()
            if FornecedorUF.query.filter_by(uf=uf).first():
                # UF é única em fornecedores_uf: sem esta checagem o usuário
                # via a mensagem crua do IntegrityError.
                raise ValueError(
                    f'Já existe fornecedor cadastrado para a UF {uf} — edite o '
                    'cadastro existente (cada UF tem um único fornecedor).'
                )
            fornecedor = FornecedorUF(
                uf=uf,
                codfornec=_codfornec_do_formulario(),
                fornecedor=request.form['fornecedor'],
                codconta=request.form['codconta'],
                historico_padrao=request.form.get('historico_padrao', ''),
                cnpj_sefaz=cnpj_sefaz,
            )
            db.session.add(fornecedor)
            db.session.commit()
            flash(f'Fornecedor {fornecedor.uf} cadastrado com sucesso!', 'success')
            return redirect(url_for('configuracao.listar_fornecedores'))
        except ValueError as e:
            flash(f'Erro ao cadastrar: {str(e)}', 'danger')
        except Exception as e:
            db.session.rollback()
            flash(f'Erro ao cadastrar: {str(e)}', 'danger')

    return render_template(
        'configuracao/fornecedor_form.html',
        fornecedor=None,
        formatar_cnpj=vinculo_sefaz.formatar_cnpj,
    )


@config_bp.route('/fornecedores/<int:id>/editar', methods=['GET', 'POST'])
def editar_fornecedor(id):
    """Edita fornecedor existente"""
    fornecedor = FornecedorUF.query.get_or_404(id)

    if request.method == 'POST':
        try:
            cnpj_sefaz = _cnpj_do_formulario()
            codfornec = _codfornec_do_formulario()

            # Mudou o fornecedor ou o CNPJ da SEFAZ? O resultado da última
            # conferência passa a falar de outro par: descarta o badge.
            if cnpj_sefaz != (fornecedor.cnpj_sefaz or '') or codfornec != fornecedor.codfornec:
                fornecedor.limpar_conferencia()

            fornecedor.uf = request.form['uf'].upper()
            fornecedor.codfornec = codfornec
            fornecedor.fornecedor = request.form['fornecedor']
            fornecedor.codconta = request.form['codconta']
            fornecedor.historico_padrao = request.form.get('historico_padrao', '')
            fornecedor.cnpj_sefaz = cnpj_sefaz or None
            fornecedor.ativo = 'ativo' in request.form

            db.session.commit()
            flash('Fornecedor atualizado com sucesso!', 'success')
            return redirect(url_for('configuracao.listar_fornecedores'))
        except ValueError as e:
            flash(f'Erro ao atualizar: {str(e)}', 'danger')
        except Exception as e:
            db.session.rollback()
            flash(f'Erro ao atualizar: {str(e)}', 'danger')

    return render_template(
        'configuracao/fornecedor_form.html',
        fornecedor=fornecedor,
        formatar_cnpj=vinculo_sefaz.formatar_cnpj,
    )


def _cnpj_do_formulario() -> str:
    """Lê e valida o ``cnpj_sefaz`` do formulário (devolve só dígitos).

    Vazio é aceito (a UF pode ainda não ter CNPJ conhecido). Com 14 dígitos,
    o dígito verificador tem de fechar — é ele que dá sentido à conferência
    contra o Winthor.
    """
    informado = (request.form.get('cnpj_sefaz') or '').strip()
    if not informado:
        return ''
    cnpj = vinculo_sefaz.limpar_cnpj(informado)
    if len(cnpj) != 14 or not vinculo_sefaz.cnpj_valido(cnpj):
        raise ValueError(
            f'CNPJ da SEFAZ inválido: {informado!r} (informe os 14 dígitos; '
            'o dígito verificador é conferido).'
        )
    return cnpj


def _codfornec_do_formulario() -> int:
    """Lê o código do fornecedor com mensagem que o usuário entende."""
    bruto = (request.form.get('codfornec') or '').strip()
    try:
        return int(bruto)
    except (TypeError, ValueError):
        raise ValueError(
            'Código do fornecedor (Winthor) deve ser um número inteiro.'
        )


@config_bp.route('/parametros', methods=['GET', 'POST'])
def configurar_parametros():
    """
    Configura parâmetros do sistema.

    - Parâmetros de lançamento contábil permanecem em ``parametros_lancamento``.
    - Parâmetros de integração GNRE (Grupo A) ficam no overlay
      ``configuracoes_sistema`` (editáveis em runtime, sem alterar config.toml —
      o config.toml permanece como fallback do primeiro deploy).
    """
    params = ParametroLancamento.get_parametros()

    if request.method == 'POST':
        try:
            # ---- Parâmetros de lançamento (PCLANC) ----
            params.codemp = int(request.form.get('codemp', 1))
            params.tiplanc = request.form.get('tiplanc', 'C')
            params.tipoparceiro = request.form.get('tipoparceiro', 'F')
            params.tipopagto = request.form.get('tipopagto', 'C')
            db.session.commit()

            # ---- Parâmetros de integração GNRE (overlay em configuracoes_sistema) ----
            # Dias para vencimento (0 = vencimento hoje, na emissão da guia)
            try:
                dias = int(request.form.get('dias_vencimento', 0))
                if dias < 0:
                    raise ValueError('não pode ser negativo')
            except (TypeError, ValueError):
                raise ValueError('Dias para vencimento deve ser um inteiro >= 0.')
            set_valor(
                'gnre_dias_vencimento',
                dias,
                descricao='Dias para vencimento da GNRE a partir da data atual (0 = hoje)'
            )

            # Lote máximo de guias por lote agrupado
            try:
                lote_max = int(request.form.get('lote_max_guias', 10))
                if lote_max < 1:
                    raise ValueError('não pode ser menor que 1')
            except (TypeError, ValueError):
                raise ValueError('Lote máximo de guias deve ser um inteiro >= 1.')
            set_valor(
                'gnre_lote_max_guias',
                lote_max,
                descricao='Teto de guias por lote no envio agrupado GNRE'
            )

            # Teto de reconsultas automáticas por guia
            try:
                max_reconsulta = int(request.form.get('reconsulta_max_tentativas', 20))
                if max_reconsulta < 1:
                    raise ValueError('não pode ser menor que 1')
            except (TypeError, ValueError):
                raise ValueError('Teto de reconsultas deve ser um inteiro >= 1.')
            set_valor(
                'gnre_reconsulta_max_tentativas',
                max_reconsulta,
                descricao='Teto de reconsultas automáticas por guia GNRE'
            )

            # Intervalo mínimo entre reconsultas da MESMA guia (segundos)
            try:
                intervalo_guia = int(request.form.get('reconsulta_intervalo_por_guia_segundos', 30))
                if intervalo_guia < 0:
                    raise ValueError('não pode ser negativo')
            except (TypeError, ValueError):
                raise ValueError('Intervalo por guia deve ser um inteiro >= 0.')
            set_valor(
                'gnre_reconsulta_intervalo_por_guia_segundos',
                intervalo_guia,
                descricao='Tempo mínimo entre reconsultas da mesma guia GNRE (segundos)'
            )

            # Autorização de envio (guards de segurança)
            set_valor(
                'gnre_autorizar_envio_homologacao',
                'homologacao' in request.form,
                descricao='Autorizar envio ao webservice GNRE em HOMOLOGAÇÃO'
            )
            set_valor(
                'gnre_autorizar_envio_producao',
                'producao' in request.form,
                descricao='Autorizar envio ao webservice GNRE em PRODUÇÃO (guard de segurança)'
            )

            # UFs sem GNRE nacional (separadas por vírgula)
            ufs_texto = request.form.get('ufs_sem_gnre', '')
            ufs_limpas = [
                u.strip().upper()
                for u in ufs_texto.split(',')
                if u.strip()
            ]
            set_valor(
                'gnre_ufs_sem_gnre',
                ','.join(ufs_limpas),
                descricao='UFs que NÃO usam o portal nacional GNRE (integração própria/PCLANC direto)'
            )

            # UFs cuja referência GNRE vem do mês/ano do VENCIMENTO (ex.: SE —
            # erro 700 "Referencia deve ser a mesma do vencimento informado")
            ufs_ref_texto = request.form.get('ufs_referencia_vencimento', '')
            ufs_ref_limpas = [
                u.strip().upper()
                for u in ufs_ref_texto.split(',')
                if u.strip()
            ]
            set_valor(
                'gnre_ufs_referencia_vencimento',
                ','.join(ufs_ref_limpas),
                descricao='UFs cuja <referencia> da GNRE vem do mês/ano do vencimento (ex.: SE)'
            )

            # Janela de verificação de cancelamentos (dias) — 17/08/2026
            try:
                janela_cancelamentos = int(request.form.get('cancelamentos_janela_dias', 15))
                if janela_cancelamentos < 1:
                    raise ValueError('não pode ser menor que 1')
            except (TypeError, ValueError):
                raise ValueError('Janela de cancelamentos deve ser um inteiro >= 1.')
            set_valor(
                'integracao_cancelamentos_janela_dias',
                janela_cancelamentos,
                descricao='Janela (dias) para verificação de cancelamentos no Winthor (PCNFSAID.DTCANCEL)'
            )

            # Intervalo (minutos) do job recorrente de integração automática — Fase 14
            try:
                integracao_intervalo = int(request.form.get('integracao_intervalo_minutos', 5))
                if integracao_intervalo < 1:
                    raise ValueError('não pode ser menor que 1')
            except (TypeError, ValueError):
                raise ValueError('Intervalo da integração automática deve ser um inteiro >= 1.')
            set_valor(
                'integracao_intervalo_minutos',
                integracao_intervalo,
                descricao='Intervalo (minutos) do job recorrente de integração automática (sincroniza/emite/lança/verifica)'
            )

            # Ressincronizar o job do scheduler com o novo intervalo (sem reiniciar)
            scheduler = get_scheduler()
            if scheduler is not None:
                try:
                    with scheduler.app.app_context():
                        scheduler.configurar_jobs()
                except Exception as e:
                    logger.warning(f"Falha ao ressincronizar scheduler: {str(e)}")

            flash('Parâmetros atualizados com sucesso!', 'success')
        except ValueError as e:
            flash(f'Erro ao atualizar: {str(e)}', 'danger')
        except Exception as e:
            db.session.rollback()
            flash(f'Erro ao atualizar: {str(e)}', 'danger')

    # Valores atuais para o template (overlay com fallback no config.toml)
    dias_vencimento = obter_dias_vencimento()
    lote_max_guias = get_int('gnre_lote_max_guias', Config.GNRE_LOTE_MAX_GUIAS)
    reconsulta_max_tentativas = get_int(
        'gnre_reconsulta_max_tentativas',
        Config.GNRE_RECONSULTA_MAX_TENTATIVAS
    )
    reconsulta_intervalo_por_guia = get_int(
        'gnre_reconsulta_intervalo_por_guia_segundos',
        Config.GNRE_RECONSULTA_INTERVALO_POR_GUIA_SEGUNDOS
    )
    autorizar_homologacao = get_bool(
        'gnre_autorizar_envio_homologacao',
        Config.GNRE_AUTORIZAR_ENVIO_HOMOLOGACAO
    )
    autorizar_producao = get_bool(
        'gnre_autorizar_envio_producao',
        Config.GNRE_AUTORIZAR_ENVIO_PRODUCAO
    )
    ufs_sem_gnre = ', '.join(get_list('gnre_ufs_sem_gnre', Config.UFS_SEM_GNRE))
    ufs_referencia_vencimento = ', '.join(
        get_list(
            'gnre_ufs_referencia_vencimento',
            Config.GNRE_UFS_REFERENCIA_VENCIMENTO
        )
    )
    from app.services.config_runtime import obter_janela_cancelamentos_dias
    cancelamentos_janela_dias = obter_janela_cancelamentos_dias()
    integracao_intervalo_minutos = get_int(
        'integracao_intervalo_minutos',
        Config.INTEGRACAO_INTERVALO_MINUTOS
    )

    return render_template(
        'configuracao/parametros.html',
        params=params,
        dias_vencimento=dias_vencimento,
        lote_max_guias=lote_max_guias,
        reconsulta_max_tentativas=reconsulta_max_tentativas,
        reconsulta_intervalo_por_guia=reconsulta_intervalo_por_guia,
        autorizar_homologacao=autorizar_homologacao,
        autorizar_producao=autorizar_producao,
        ufs_sem_gnre=ufs_sem_gnre,
        ufs_referencia_vencimento=ufs_referencia_vencimento,
        cancelamentos_janela_dias=cancelamentos_janela_dias,
        integracao_intervalo_minutos=integracao_intervalo_minutos,
    )


@config_bp.route('/receita', methods=['GET', 'POST'])
def configurar_receita():
    """
    Configura a conta de receita padrão para integração GNRE.
    O código é persistido na tabela configuracoes_sistema para
    permitir alteração em runtime (sem editar config.toml).
    """
    receita_atual = ConfiguracaoSistema.get_valor('gnre_receita_padrao', Config.GNRE_RECEITA_PADRAO)

    if request.method == 'POST':
        nova_receita = request.form.get('receita', '')
        # Validar se a receita informada é válida
        codigos_validos = [c for c, _ in CONTAS_RECEITA]
        if nova_receita in codigos_validos:
            ConfiguracaoSistema.set_valor(
                'gnre_receita_padrao',
                nova_receita,
                descricao='Conta de receita padrão para integração GNRE (c02_receita)'
            )
            flash(f'Receita padrão alterada para: {nova_receita}', 'success')
            return redirect(url_for('configuracao.configurar_receita'))
        flash(f'Receita inválida: {nova_receita}', 'danger')

    return render_template(
        'configuracao/receita.html',
        receita_atual=receita_atual,
        contas_receita=CONTAS_RECEITA
    )


@config_bp.route('/modo-operacao')
def configurar_modo():
    """Tela de configuração do modo de operação"""
    modo_atual = gerenciador_modo.modo_atual
    return render_template(
        'configuracao/modo_operacao.html',
        modo_atual=modo_atual,
        modos=ModoOperacao
    )


@config_bp.route('/modo-operacao/alterar', methods=['POST'])
def alterar_modo():
    """Altera modo de operação"""
    try:
        novo_modo = ModoOperacao(request.form['modo'])
        gerenciador_modo.alterar_modo(novo_modo)
        flash(f'Modo alterado para: {novo_modo.value}', 'success')
    except Exception as e:
        flash(f'Erro ao alterar modo: {str(e)}', 'danger')

    return redirect(url_for('configuracao.configurar_modo'))


@config_bp.route('/filiais', methods=['GET', 'POST'])
def configurar_filiais():
    """
    Seleção de filiais ativas usadas na integração.

    A lista de filiais é consultada no Oracle (PCFILIAL, SOMENTE LEITURA).
    Se o Oracle estiver indisponível, a tela usa o cache local
    (``filiais_dados``) para continuar utilizável. A seleção salva é
    persistida na tabela local configuracoes_sistema (chave ``filiais_ativas``).

    Sem seleção salva, o sistema usa ``Config.FILIAIS`` (config.toml); se ele
    também estiver vazio, usa TODAS as filiais do ERP. A tela sinaliza qual
    regra está valendo.
    """
    filiais = FiliaisService.listar_filiais_oracle()
    origem_lista = 'oracle'
    if not filiais:
        filiais = FiliaisService.listar_filiais_cache()
        origem_lista = 'cache' if filiais else 'vazio'
        if not filiais:
            flash(
                'Não foi possível carregar as filiais do Oracle e não há cache '
                'local. Verifique a conexão e tente novamente.',
                'warning'
            )

    if request.method == 'POST':
        selecionadas = request.form.getlist('filiais')
        FiliaisService.set_filiais_ativas(selecionadas)
        selecao_salva = FiliaisService.get_filiais_salvas()
        filiais_ativas = FiliaisService.get_filiais_ativas()
        if selecao_salva:
            flash(
                f'{len(filiais_ativas)} filial(is) ativa(s) configurada(s): '
                f'{", ".join(filiais_ativas)}.',
                'success'
            )
        elif Config.FILIAIS:
            flash(
                'Nenhuma filial marcada — mantido o padrão do config.toml '
                f'({", ".join(filiais_ativas)}).',
                'info'
            )
        else:
            flash(
                'Nenhuma filial marcada — a integração usará TODAS as filiais '
                f'do ERP ({len(filiais_ativas)} encontrada(s)).',
                'info'
            )
        return redirect(url_for('configuracao.configurar_filiais'))

    selecao_salva = FiliaisService.get_filiais_salvas()
    filiais_ativas = FiliaisService.get_filiais_ativas()

    return render_template(
        'configuracao/filiais.html',
        filiais=filiais,
        filiais_ativas=filiais_ativas,
        selecao_salva=selecao_salva,
        usando_padrao=not selecao_salva,
        padrao_config=Config.FILIAIS,
        origem_lista=origem_lista,
        # Data da última sincronização do cache local (exibida quando a lista
        # vem do cache, para o usuário saber o quão antiga ela pode estar).
        cache_sincronizado_em=FiliaisService.ultima_sincronizacao_cache(),
    )


@config_bp.route('/filiais-uf', methods=['GET'])
def listar_filiais_uf():
    """
    Lista as Inscrições Estaduais (IE) cadastradas por filial/UF.

    Cada filial pode ter IE em uma ou mais UFs favorecidas. A ausência de
    registro para (filial, UF) significa que a filial NÃO é inscrita naquela
    UF — a GNRE envia apenas o CNPJ (Tipo de Identificação), atendendo ao
    Quadro II, código 202 do Manual v2.11.
    """
    filiais = FiliaisService.listar_filiais_oracle()
    registros = FilialUF.query.order_by(
        FilialUF.codfilial, FilialUF.uf
    ).all()

    # Dicionário: codfilial -> lista de UFs já cadastradas (para o select)
    ufs_cadastradas_por_filial = {}
    for reg in registros:
        ufs_cadastradas_por_filial.setdefault(reg.codfilial, []).append(reg.uf)

    return render_template(
        'configuracao/filiais_uf.html',
        filiais=filiais,
        registros=registros,
        ufs_cadastradas_por_filial=ufs_cadastradas_por_filial
    )


@config_bp.route('/filiais-uf/novo', methods=['POST'])
def cadastrar_filial_uf():
    """Cadastra IE de uma filial para uma UF favorecida."""
    try:
        codfilial = request.form.get('codfilial', '').strip()
        uf = request.form.get('uf', '').strip().upper()
        ie = request.form.get('ie', '').strip()
        cnpj = request.form.get('cnpj', '').strip() or None

        if not codfilial or not uf or not ie:
            flash('Preencha filial, UF e IE.', 'danger')
            return redirect(url_for('configuracao.listar_filiais_uf'))

        # Validar IE (XSD TIe: apenas dígitos, 2 a 16)
        ie_limpo = ie.replace('.', '').replace('/', '').replace('-', '')
        if not (ie_limpo.isdigit() and 2 <= len(ie_limpo) <= 16):
            flash('IE inválida: deve conter apenas números (2 a 16 dígitos).', 'danger')
            return redirect(url_for('configuracao.listar_filiais_uf'))

        # Verificar duplicidade (codfilial + uf)
        existente = FilialUF.query.filter_by(
            codfilial=codfilial,
            uf=uf
        ).first()
        if existente:
            flash(f'Já existe IE cadastrada para a filial {codfilial} na UF {uf}.', 'warning')
            return redirect(url_for('configuracao.listar_filiais_uf'))

        reg = FilialUF(
            codfilial=codfilial,
            uf=uf,
            ie=ie_limpo,
            cnpj=cnpj,
            ativo=True
        )
        db.session.add(reg)
        db.session.commit()
        flash(f'IE da filial {codfilial} na UF {uf} cadastrada com sucesso!', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Erro ao cadastrar: {str(e)}', 'danger')

    return redirect(url_for('configuracao.listar_filiais_uf'))


@config_bp.route('/filiais-uf/<int:id>/excluir', methods=['POST'])
def excluir_filial_uf(id):
    """Exclui registro de IE de filial/UF."""
    try:
        reg = FilialUF.query.get_or_404(id)
        codfilial = reg.codfilial
        uf = reg.uf
        db.session.delete(reg)
        db.session.commit()
        flash(f'Registro da filial {codfilial} na UF {uf} excluído.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Erro ao excluir: {str(e)}', 'danger')

    return redirect(url_for('configuracao.listar_filiais_uf'))


# ==========================================================================
# Backup e Restauração do SQLite
# ==========================================================================
@config_bp.route('/backup')
def configurar_backup():
    """Página de backup: configuração de periodicidade + lista de backups."""
    cfg = backup_service.obter_configuracao()
    backups = backup_service.listar_backups()

    return render_template(
        'configuracao/backup.html',
        cfg=cfg,
        backups=backups,
        dias_semana=backup_service.pares_dias_semana(),
        confirmacao=backup_service.CONFIRMACAO_RESTAURACAO,
        agendamento=backup_service.info_backup_agendado(),
        em_andamento=backup_service.backup_em_andamento(),
        ultima=backup_service.ultima_operacao(),
        descricao_periodicidade=backup_service.descricao_periodicidade(cfg),
        resumo=backup_service.resumo_ultimo_backup(),
    )


@config_bp.route('/backup/salvar', methods=['POST'])
def salvar_config_backup():
    """Salva as configurações de backup e re-agenda o job automático."""
    try:
        dados = {
            'habilitado': 'habilitado' in request.form,
            'periodicidade': request.form.get('periodicidade', 'diario'),
            'hora': request.form.get('hora', '23:00'),
            'dia_semana': request.form.get('dia_semana', 0),
            'dia_mes': request.form.get('dia_mes', 1),
            'reter': request.form.get('reter', 10),
        }
        cfg = backup_service.salvar_configuracao(dados)
        if isinstance(cfg, dict) and cfg.get('sucesso') is False:
            flash(f'Erro ao salvar: {cfg.get("erro")}', 'danger')
        else:
            # Re-agendar o job no scheduler em runtime
            scheduler = get_scheduler()
            if scheduler:
                try:
                    scheduler.agendar_backup()
                except Exception as e:
                    flash(f'Configuração salva, mas erro ao re-agendar: {e}', 'warning')
            flash('Configuração de backup salva com sucesso!', 'success')
    except Exception as e:
        flash(f'Erro ao salvar configuração: {str(e)}', 'danger')

    return redirect(url_for('configuracao.configurar_backup'))


@config_bp.route('/backup/criar', methods=['POST'])
def criar_backup_agora():
    """Cria um backup manual imediatamente (consolida o WAL).

    Se já existir um backup em andamento, a resposta é imediata com aviso
    (``ocupado``) — a requisição NÃO fica pendurada esperando o lock.
    """
    try:
        resultado = backup_service.executar_backup_seguro()
        if resultado.get('sucesso'):
            flash(
                f'Backup criado com sucesso: {resultado.get("arquivo")} '
                f'({resultado.get("tamanho_formatado") or str(resultado.get("tamanho_bytes", 0)) + " bytes"}) '
                f'em {resultado.get("duracao_segundos", 0):.1f}s.',
                'success'
            )
            if resultado.get('removidos'):
                flash(
                    f'Backups antigos removidos: {", ".join(resultado["removidos"])}',
                    'info'
                )
        elif resultado.get('ocupado'):
            flash(resultado.get('erro'), 'warning')
        else:
            flash(f'Erro ao criar backup: {resultado.get("erro")}', 'danger')
    except Exception as e:
        flash(f'Erro ao criar backup: {str(e)}', 'danger')

    return redirect(url_for('configuracao.configurar_backup'))


@config_bp.route('/backup/restaurar', methods=['POST'])
def restaurar_backup_agora():
    """Restaura um backup com confirmação obrigatória "confirmo".

    A confirmação é validada DUAS vezes: no front-end (modal que só
    libera o botão quando o texto digitado é exatamente "confirmo") e
    novamente aqui no servidor.
    """
    caminho = request.form.get('caminho', '')
    confirmacao = request.form.get('confirmacao', '')

    scheduler = get_scheduler()

    try:
        # Pausa o scheduler para evitar acesso concorrente ao banco
        if scheduler:
            scheduler.pausar()

        # LIBERA a engine do SQLAlchemy para que o arquivo .db possa ser
        # substituído (o pool mantém conexões abertas com o arquivo)
        db.session.remove()
        db.engine.dispose()

        resultado = backup_service.restaurar_backup(caminho, confirmacao)

        if resultado.get('sucesso'):
            # Re-agenda o backup (a configuração veio junto no backup restaurado)
            if scheduler:
                try:
                    scheduler.agendar_backup()
                except Exception:
                    pass

            flash(
                f'Backup restaurado com sucesso! '
                f'Backup de segurança: {resultado.get("backup_seguranca")}',
                'success'
            )
        else:
            flash(f'Falha na restauração: {resultado.get("erro")}', 'danger')
    except Exception as e:
        flash(f'Erro ao restaurar backup: {str(e)}', 'danger')
    finally:
        if scheduler:
            scheduler.retomar()

    return redirect(url_for('configuracao.configurar_backup'))


@config_bp.route('/backup/excluir', methods=['POST'])
def excluir_backup_agora():
    """Exclui um arquivo de backup."""
    caminho = request.form.get('caminho', '')
    resultado = backup_service.excluir_backup(caminho)
    if resultado.get('sucesso'):
        flash(resultado.get('mensagem'), 'success')
    else:
        flash(f'Erro ao excluir: {resultado.get("erro")}', 'danger')
    return redirect(url_for('configuracao.configurar_backup'))


@config_bp.route('/backup/download')
def baixar_backup():
    """Baixa (download) de um arquivo de backup.

    Aceita o nome do arquivo (formato enviado pela tela) ou o caminho
    completo dentro do diretório de backups.
    """
    caminho = request.args.get('caminho', '')
    caminho_abs, erro = backup_service._resolver_caminho_backup(caminho)
    if erro:
        flash(f'Erro ao baixar: {erro}', 'danger')
        return redirect(url_for('configuracao.configurar_backup'))

    return send_file(
        caminho_abs,
        as_attachment=True,
        download_name=os.path.basename(caminho_abs),
        mimetype='application/octet-stream'
    )
