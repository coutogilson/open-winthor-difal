"""Serviço principal de integração GNRE - orquestra todo o fluxo."""
import json
import threading
import time
from datetime import datetime

from app import db
from app.models.nota_fiscal import NotaFiscal
from app.models.guia_gnre import GuiaGNRE
from app.models.lancamento import LancamentoWinthor
from app.services.modo_operacao import GerenciadorModo, ModoOperacao
from app.services.winthor_sync import WinthorSyncService
from app.services.gnre_service import GNREService, formatar_motivos
from app.services.fcp_separado import valores_gnre_para_nota
from app.services.config_runtime import (
    data_vencimento_gnre,
    get_bool,
    get_int,
    get_list,
    get_str,
)
from app.services.lancamento_winthor import LancamentoWinthorService
from app.services.logger_setup import get_logger, LOG_CAMINHOS
from app.services.sqlite_retry import commit_retry
from app.services.situacao_gnre import liberar_reservas_abaixo_minimo_obsoletas
from app.services.gnre_uf_config import aplicar_retorno_uf
from app.services import progresso_integracao
from config.config import Config

logger = get_logger('gnre_integracao', arquivo='app')

# ---------------------------------------------------------------------------
# SERIALIZAÇÃO DO FLUXO COMPLETO (14/09/2026)
# ---------------------------------------------------------------------------
# O fluxo completo (sincronizar -> emitir GNRE -> lançar PCLANC) pode ser
# disparado por DOIS caminhos no mesmo processo:
#   1. job recorrente do APScheduler (thread própria);
#   2. botão "Processar Automaticamente" / "Processar Manual" na tela
#      (thread da requisição Flask).
# Rodando juntos, os dois escrevem no MESMO SQLite e o "database is locked"
# aparecia em cascata (ex.: erro ao inserir lançamento no espelho local).
# Este semáforo garante UM fluxo pesado por vez; o segundo chamador recebe
# resposta imediata em vez de disputar o banco.
_lock_fluxo_completo = threading.Semaphore(1)

# Tempo máximo que uma execução automática aguarda a outra terminar antes de
# desistir nesta rodada (o job roda novamente no próximo intervalo).
ESPERA_FLUXO_AUTOMATICO_SEGUNDOS = 120


def fluxo_em_andamento() -> bool:
    """True se um fluxo completo de integração está em execução agora."""
    if _lock_fluxo_completo.acquire(blocking=False):
        _lock_fluxo_completo.release()
        return False
    return True


# ---------------------------------------------------------------------------
# REJEIÇÃO DEFINITIVA: só se resolve no Portal GNRE (02/12/2026)
# ---------------------------------------------------------------------------
# Motivos em que repetir envio/reconsulta NÃO muda o resultado: a UF/PORTAL
# recusou a guia por uma regra da receita. O caminho é emitir a GNRE Simples no
# portal e registrar o PDF/TXT (``importacao_guia``).
#
# 326 (NF 4029/PE, receita 100102): "Esta receita exige o minimo de 5 itens de
# pagamento na emissao via webservice, caso queira gerar uma guia com Documento
# de Origem abaixo dessa quantidade, por favor gerar a GNRE SIMPLES atraves do
# Portal GNRE." O sistema antes reconsultava até o teto (20), CANCELAVA a guia e
# gerava outra automaticamente — que voltava com o MESMO 326: três lotes para a
# mesma nota, com risco de guia duplicada.
#
# Só entram aqui motivos em que a saída é "emitir no portal". Um 303/304 do
# portal (tipo de guia não habilitado para a receita/UF) NÃO é deste grupo: a
# saída seria emitir individualmente, não manualmente.
MOTIVOS_EMISSAO_MANUAL = {
    '326': (
        'a UF exige um mínimo de documentos de origem na emissão via '
        'webservice (receita com regra própria)'
    ),
}

MENSAGEM_EMISSAO_MANUAL = (
    'Emissão via webservice recusada pela UF: {detalhe}. '
    'Gere a GNRE SIMPLES no PORTAL GNRE ({uf}, receita {receita}) e registre o '
    'PDF/TXT no bloco "Registrar guia emitida no portal". '
    'Motivos do portal: {motivos}.'
)


def motivos_exigem_emissao_manual(motivos):
    """Lista os motivos (códigos) que caracterizam rejeição DEFINITIVA.

    Vazia = a rejeição pode ser transitória (comunicação, processamento, dados
    a corrigir) e a reconsulta automática continua valendo.
    """
    codigos = []
    for motivo in motivos or []:
        codigo = str(motivo.get('codigo') or '').strip()
        if codigo in MOTIVOS_EMISSAO_MANUAL and codigo not in codigos:
            codigos.append(codigo)
    return codigos


def mensagem_emissao_manual(guia, motivos=None):
    """Texto persistido na guia quando a UF exige emissão manual no portal."""
    codigos = motivos_exigem_emissao_manual(motivos)
    detalhes = [
        f'{codigo} — {MOTIVOS_EMISSAO_MANUAL[codigo]}' for codigo in codigos
    ]
    return MENSAGEM_EMISSAO_MANUAL.format(
        detalhe='; '.join(detalhes) or 'regra da receita',
        uf=getattr(guia, 'uf_favorecida', None) or '—',
        receita=getattr(guia, 'codigo_receita', None) or '—',
        motivos=' / '.join(formatar_motivos(motivos)) or 'sem descrição',
    )


def autorizacao_envio_liberada(modo_service=None) -> bool:
    """Diz se o guard permite enviar ao webservice GNRE no ambiente ATUAL.

    Fonte única usada pelo fluxo de emissão e pelo dashboard. Lê o overlay
    (``configuracoes_sistema``, gravado pela tela /configuracao/parametros)
    com fallback no ``config.toml`` — exatamente como ``_obter_autorizacao_envio``.

    Ter a função fora da classe evita que a tela precise instanciar o serviço
    inteiro (Oracle/certificado) só para mostrar a situação da trava.
    """
    modo_service = modo_service or GerenciadorModo()
    if modo_service.is_homologacao():
        return get_bool(
            'gnre_autorizar_envio_homologacao',
            Config.GNRE_AUTORIZAR_ENVIO_HOMOLOGACAO,
        )
    return get_bool(
        'gnre_autorizar_envio_producao',
        Config.GNRE_AUTORIZAR_ENVIO_PRODUCAO,
    )


class FluxoJaEmAndamento(RuntimeError):
    """Levantada quando já existe um processamento completo em andamento."""


class GNREIntegracaoService:
    """
    Serviço principal de integração
    Orquestra todo o fluxo: sincronização -> emissão -> lançamento

    ATENÇÃO: A emissão de guias via webservice exige autorização explícita.
    O GNREService.emitir_gnre_individual possui guard de segurança
    (autorizar_envio=False por padrão).
    """

    def __init__(self):
        self.modo_service = GerenciadorModo()
        self.winthor_service = WinthorSyncService()

        # SEGURANÇA: o ambiente GNRE é derivado do modo de operação.
        # Em produção, o envio real ao webservice só ocorre com
        # autorização explícita (guard do GNREService).
        ambiente = self.modo_service.get_ambiente()
        self.gnre_service = GNREService(ambiente=ambiente)

        self.lancamento_service = LancamentoWinthorService()

    def _escrita_pclanc_autorizada(self) -> bool:
        """
        Retorna se a escrita no Oracle (PCLANC) está autorizada.

        SEGURANÇA (Fase 14 — opção A "Automático COMPLETO"):
        A escrita real no PCLANC (INSERT/UPDATE/DELETE) só é autorizada
        automaticamente em ``AUTOMATICO_PRODUCAO``. Em:
        - ``AUTOMATICO_HOMOLOGACAO``: emissão GNRE liberada (homologação),
          mas NUNCA escrita no PCLANC real (guarda dados de produção).
        - ``MANUAL_*``: escrita bloqueada — só pelo botão "Lançar no PCLANC"
          (guard ``autorizar_escrita=True`` explícito na rota).

        Os fluxos MANUAIS existentes (painel /integracao, botões /notas)
        permanecem intactos e continuam respeitando este guard.
        """
        return self.modo_service.modo_atual == ModoOperacao.AUTOMATICO_PRODUCAO

    def _obter_autorizacao_envio(self):
        """
        Retorna se o envio ao webservice GNRE está autorizado.

        Lê do overlay (configuracoes_sistema) com fallback no config.toml.
        - Em HOMOLOGAÇÃO: gnre_autorizar_envio_homologacao (default true).
        - Em PRODUÇÃO: gnre_autorizar_envio_producao (guard mantido).
        """
        return autorizacao_envio_liberada(self.modo_service)

    def processar_dia_atual(self, force=False):
        """
        Processa notas do dia atual para integração GNRE
        Evita processar notas antigas

        Execução SERIALIZADA: se outro fluxo completo já estiver rodando
        (job automático x botão manual), aguarda até
        ``ESPERA_FLUXO_AUTOMATICO_SEGUNDOS``; se ainda estiver ocupado,
        retorna sem executar — evitando a disputa pelo banco SQLite que
        gerava "database is locked" em cascata.
        """
        if not force and not self.modo_service.is_automatico():
            logger.warning(
                f"Modo {self.modo_service.modo_atual.value} - Operação não executada automaticamente"
            )
            print(f"Aviso: Modo {self.modo_service.modo_atual.value} - Operação não executada automaticamente")
            return {
                'executado': False,
                'motivo': f'Modo {self.modo_service.modo_atual.value} - Necessário execução manual'
            }

        if not _lock_fluxo_completo.acquire(timeout=ESPERA_FLUXO_AUTOMATICO_SEGUNDOS):
            logger.warning(
                "Fluxo completo ignorado: já existe um processamento em andamento"
            )
            print(
                "Aviso: já existe um processamento em andamento — "
                "esta execução foi ignorada para não disputar o banco."
            )
            return {
                'executado': False,
                'ocupado': True,
                'motivo': (
                    'Já existe um processamento (automático ou manual) em '
                    'andamento. Aguarde a conclusão para executar novamente.'
                ),
            }

        try:
            return self._processar_dia_atual_interno(force=force)
        finally:
            _lock_fluxo_completo.release()

    def _processar_dia_atual_interno(self, force=False):
        """Corpo real do processamento do dia (já sob o lock de fluxo)."""
        # Iniciar progresso (automático)
        progresso_integracao.iniciar('automatico', 'Processamento automático do dia...')
        progresso_integracao.set_etapa('sincronizando', 'Sincronizando notas do dia...')

        print(f"\n{'='*60}")
        print(f"[{datetime.now()}] Iniciando processamento do dia...")
        logger.info(f"Iniciando processamento do dia | Modo: {self.modo_service.modo_atual.value}")

        try:
            data_atual = datetime.now()
            data_inicio = data_atual.replace(hour=0, minute=0, second=0, microsecond=0)
            data_fim = data_atual.replace(hour=23, minute=59, second=59)

            print(f"Buscando notas de {data_inicio.strftime('%d/%m/%Y')}...")

            # Verificar cancelamentos no Winthor (janela configurável) e
            # reconciliar PCLANC (excluir não-pagos de notas canceladas /
            # marcar PAGO). Independente do período de sincronização.
            try:
                notas_canceladas = self.winthor_service.verificar_cancelamentos()
                if notas_canceladas:
                    print(f"{len(notas_canceladas)} nota(s) cancelada(s) no Winthor")
                    logger.info(
                        f"{len(notas_canceladas)} nota(s) cancelada(s) detectada(s)"
                        f" no processamento diário"
                    )
                self.reconciliar_pclanc()
            except Exception as e:
                logger.error(
                    f"Erro ao verificar cancelamentos/reconciliar PCLANC "
                    f"no processamento diário: {str(e)}"
                )
                print(f"Aviso: falha na verificação de cancelamentos/PCLANC: {str(e)}")

            # Liberar reservas ABAIXO_MINIMO órfãs (16/09/2026): a nota já foi
            # consolidada numa guia tipoGnre=1 ativa ou já tem guia própria
            # PAGA/EMITIDA/PENDENTE — a reserva não representa mais a situação
            # dela e inflava o card "Notas aguardando consolidação". NUNCA
            # envia nada ao portal (só remove reservas sem barcode/recibo).
            try:
                liberadas = liberar_reservas_abaixo_minimo_obsoletas()
                if liberadas:
                    print(
                        f"{len(liberadas)} reserva(s) ABAIXO_MINIMO obsoleta(s) "
                        f"liberada(s)"
                    )
                    logger.info(
                        f"Reservas ABAIXO_MINIMO liberadas | guias="
                        f"{[r['guia_id'] for r in liberadas]}"
                    )
            except Exception as e:
                logger.error(
                    f"Erro ao liberar reservas ABAIXO_MINIMO obsoletas: {str(e)}"
                )
                print(f"Aviso: falha ao liberar reservas ABAIXO_MINIMO: {str(e)}")

            notas_processadas = self.winthor_service.sincronizar_notas_difal(
                data_inicio,
                data_fim,
                filiais=self._get_filiais_configuradas()
            )

            print(f"{len(notas_processadas)} notas sincronizadas")

            # SEGURANÇA (28/08/2026): o job recorrente do scheduler e o botão
            # "Processar Automaticamente" chamam este método com force=True —
            # que antes pulava o guard de modo e EMITIA guias mesmo em
            # MANUAL_*. Agora a emissão/escrita só ocorre em modo AUTOMATICO.
            # Em MANUAL_* o job apenas faz o housekeeping (cancelamentos +
            # reconciliação PCLANC = badge PAGA) — NÃO integraliza notas nem
            # lança no PCLANC automaticamente.
            if self.modo_service.is_automatico():
                guias_emitidas = self._emitir_guias_pendentes(force)
                lancamentos_gerados = self._gerar_lancamentos_pendentes(force)
            else:
                guias_emitidas = []
                lancamentos_gerados = []

            resultado = {
                'executado': True,
                'modo': self.modo_service.modo_atual.value,
                'notas_processadas': len(notas_processadas),
                'guias_emitidas': len(guias_emitidas),
                'lancamentos_gerados': len(lancamentos_gerados)
            }

            print(f"\nResumo do Processamento:")
            print(f"   Notas: {resultado['notas_processadas']}")
            print(f"   Guias: {resultado['guias_emitidas']}")
            print(f"   Lancamentos: {resultado['lancamentos_gerados']}")
            logger.info(
                f"Processamento do dia concluído | Notas: {resultado['notas_processadas']} | "
                f"Guias: {resultado['guias_emitidas']} | Lançamentos: {resultado['lancamentos_gerados']}"
            )

            progresso_integracao.finalizar(erro=None, resultado=resultado)
            return resultado

        except Exception as e:
            print(f"Erro no processamento: {str(e)}")
            logger.error(f"Erro no processamento do dia: {str(e)}")
            progresso_integracao.finalizar(erro=str(e))
            return {
                'executado': False,
                'erro': str(e)
            }

    def processar_manual(self, data_inicio=None, data_fim=None, emitir_guias=True, gerar_lancamentos=True):
        """
        Processamento manual para homologação/testes
        Permite selecionar período e operações

        Serializado com o fluxo automático: em modo automático o job do
        scheduler e o botão da tela podem ser acionados quase juntos; rodar
        os dois ao mesmo tempo provocava disputa pelo lock do SQLite.

        Raises:
            FluxoJaEmAndamento: se outro processamento completo estiver
                rodando e não terminar dentro da espera.
            Exception: propagada para que o painel /integracao exiba o erro real.
        """
        if not _lock_fluxo_completo.acquire(timeout=ESPERA_FLUXO_AUTOMATICO_SEGUNDOS):
            logger.warning(
                "Processamento manual recusado: já existe um fluxo em andamento"
            )
            raise FluxoJaEmAndamento(
                'Já existe um processamento (automático ou manual) em andamento. '
                'Aguarde a conclusão e tente novamente.'
            )

        try:
            return self._processar_manual_interno(
                data_inicio=data_inicio,
                data_fim=data_fim,
                emitir_guias=emitir_guias,
                gerar_lancamentos=gerar_lancamentos,
            )
        finally:
            _lock_fluxo_completo.release()

    def _processar_manual_interno(self, data_inicio=None, data_fim=None,
                                  emitir_guias=True, gerar_lancamentos=True):
        """Corpo real do processamento manual (já sob o lock de fluxo)."""
        # Iniciar progresso
        progresso_integracao.iniciar('manual', 'Iniciando processamento manual...')
        progresso_integracao.set_etapa('sincronizando', 'Sincronizando notas do período...')

        print(f"\n{'='*60}")
        print(f"[{datetime.now()}] Iniciando processamento MANUAL...")
        logger.info(f"Iniciando processamento manual | emitir_guias={emitir_guias} | gerar_lancamentos={gerar_lancamentos}")

        if not data_inicio:
            data_inicio = datetime.now().replace(hour=0, minute=0, second=0)
        if not data_fim:
            data_fim = datetime.now()

        print(f"Buscando notas de {data_inicio.strftime('%d/%m/%Y')} a {data_fim.strftime('%d/%m/%Y')}...")
        logger.info(
            f"Período da consulta: {data_inicio.strftime('%d/%m/%Y')} a "
            f"{data_fim.strftime('%d/%m/%Y')} | filiais: {self._get_filiais_configuradas()}"
        )

        try:
            # Verificar cancelamentos no Winthor (janela configurável) e
            # reconciliar PCLANC — independente do período de sincronização.
            # ATENÇÃO (17/08/2026): a integração manual/automática PODE
            # executar DELETE/UPDATE no Oracle (regra do .clinerules — só a
            # IA não escreve por conta própria). A exclusão do PCLANC ocorre
            # APENAS para notas CANCELADAS e não-pagas, com trava de 1 linha.
            resumo_cancelamento = None
            resumo_reconciliacao = None
            try:
                notas_canceladas = self.winthor_service.verificar_cancelamentos()
                resumo_cancelamento = len(notas_canceladas)
                if notas_canceladas:
                    print(f"{len(notas_canceladas)} nota(s) cancelada(s) no Winthor")
                    logger.info(
                        f"{len(notas_canceladas)} nota(s) cancelada(s) detectada(s)"
                        f" no processamento manual"
                    )
                resumo_reconciliacao = self.reconciliar_pclanc()
            except Exception as e:
                logger.error(
                    f"Erro ao verificar cancelamentos/reconciliar PCLANC "
                    f"no processamento manual: {str(e)}"
                )
                print(f"Aviso: falha na verificação de cancelamentos/PCLANC: {str(e)}")

            notas = self.winthor_service.sincronizar_notas_difal(
                data_inicio,
                data_fim,
                filiais=self._get_filiais_configuradas()
            )

            resultado = {
                'notas_sincronizadas': len(notas),
                'guias_emitidas': 0,
                'lancamentos_gerados': 0,
                'detalhes': []
            }

            if resumo_cancelamento is not None:
                resultado['notas_canceladas'] = resumo_cancelamento
            if resumo_reconciliacao is not None:
                resultado['pclanc'] = resumo_reconciliacao

            logger.info(f"Notas sincronizadas: {len(notas)}")

            if emitir_guias:
                progresso_integracao.set_etapa('emitindo', 'Emitindo guias GNRE...')
                guias = self._emitir_guias_pendentes(force=True)
                resultado['guias_emitidas'] = len(guias)

                if gerar_lancamentos and guias:
                    progresso_integracao.set_etapa('lancando', 'Gerando lançamentos PCLANC...')
                    progresso_integracao.set_item(0, len(guias))

                    # CORREÇÃO (18/08/2026): abrir conexão Oracle antes de lançar
                    # (mesmo padrão das rotas manuais — o inserir_lancamento_difal
                    # usa self.connection; sem conectar() o fluxo falhava silencioso).
                    if not self.lancamento_service.conectar():
                        logger.error("Falha ao conectar no Oracle para gerar lançamentos PCLANC (manual)")
                    else:
                        try:
                            for idx, guia in enumerate(guias, start=1):
                                progresso_integracao.set_item(idx, len(guias), 'Guia #' + str(guia.id))
                                # Gera lançamento para guias EMITIDA (GNRE no portal) e
                                # SEM_GNRE (UFs ES/SP — importação direta para PCLANC).
                                if guia.status in ('EMITIDA', 'SEM_GNRE'):
                                    try:
                                        # SEGURANÇA: fluxo automático/manual SEM escrita
                                        # autorizada — o guard de segurança bloqueia.
                                        # (Em AUTOMATICO_PRODUCAO o _gerar_lancamentos_pendentes
                                        # autoriza a escrita; aqui no manual assistido o guard
                                        # continua ativo — escrita só pelo botão.)
                                        recnum = self.lancamento_service.inserir_lancamento_difal(
                                            guia,
                                            autorizar_escrita=False
                                        )
                                        resultado['lancamentos_gerados'] += 1
                                        resultado['detalhes'].append({
                                            'guia_id': guia.id,
                                            'codigo_barras': guia.codigo_barras,
                                            'recnum': recnum,
                                            'valor': float(guia.valor_total)
                                        })
                                        logger.info(
                                            f"Lançamento gerado | guia_id={guia.id} | RECNUM={recnum} | "
                                            f"valor={float(guia.valor_total):.2f}"
                                        )
                                    except Exception as e:
                                        logger.error(f"Erro ao lançar guia {guia.id}: {str(e)}")
                                        resultado['detalhes'].append({
                                            'guia_id': guia.id,
                                            'erro': str(e)
                                        })
                        finally:
                            self.lancamento_service.fechar()

            progresso_integracao.finalizar(erro=None, resultado=resultado)
            return resultado

        except Exception as e:
            progresso_integracao.finalizar(erro=str(e))
            raise

    def _emitir_guias_pendentes(self, force=False, nota_id=None, nota_ids=None):
        """
        Emite guias pendentes para notas com DIFAL.

        Args:
            force: ignora o modo de operação (vem do painel manual).
            nota_id: se informado, processa APENAS a nota específica
                (usado na integração manual em /notas).
            nota_ids: lista de IDs de notas para processar em lote
                (usado na integração em lote em /notas).
        """
        notas_pendentes = NotaFiscal.query.filter_by(
            tem_difal=True,
            status='ATIVA'
        ).filter(
            # Nota disponível quando NÃO possui guia ou quando TODAS as guias
            # existentes estão CANCELADAS (permite reintegrar após cancelamento).
            ~NotaFiscal.guias.any(GuiaGNRE.status != 'CANCELADA')
        )
        if nota_id:
            notas_pendentes = notas_pendentes.filter(NotaFiscal.id == nota_id)
        if nota_ids:
            notas_pendentes = notas_pendentes.filter(NotaFiscal.id.in_(nota_ids))
        notas_pendentes = notas_pendentes.all()

        # Resultado bruto do envio por nota. A rota /notas usa isto para dizer
        # o MOTIVO real quando a guia não fica persistida (ex.: guard de envio
        # apagou a guia) — antes o chamador só via "criada como pendente".
        self.resultados_envio = {}

        # Excluir notas não-âncora de guias multi ativas (vínculo N:N — sem
        # GuiaGNRE própria, cobertas pela guia consolidada).
        notas_pendentes = [n for n in notas_pendentes if not self._nota_em_guia_multi_ativa(n)]

        guias_emitidas = []

        # ---- Agrupamento multi-documentos (UFs com valor mínimo) ----
        # Em modo LOTE (sem nota_id específica), tenta combinar notas abaixo do
        # mínimo com guias ABAIXO_MINIMO acumuladas em execuções anteriores
        # (mesma UF + filial + receita + período). Notas que continuam abaixo do
        # mínimo ficam reservadas (status ABAIXO_MINIMO) até o acúmulo atingir
        # o mínimo da UF — nunca são enviadas individualmente (portal rejeita
        # com erro 700).
        if nota_id is None:
            emitidas_multi, notas_pendentes = self._agrupar_e_emitir_abaixo_minimo(
                notas_pendentes
            )
            guias_emitidas.extend(emitidas_multi)

        # Progresso de emissão
        total_notas = len(notas_pendentes)
        progresso_integracao.set_etapa('emitindo', 'Emitindo guias GNRE...')
        progresso_integracao.set_item(0, total_notas)

        for idx, nota in enumerate(notas_pendentes, start=1):
            progresso_integracao.set_item(idx, total_notas, 'Nota ' + str(nota.numnota))
            try:
                # UFs sem GNRE nacional (ES/SP): importa a nota e lança direto no
                # PCLANC, sem passar pelo portal GNRE (integração própria da UF).
                if (nota.uf_destino or '').upper() in get_list('gnre_ufs_sem_gnre', Config.UFS_SEM_GNRE):
                    principal, fecp, total = valores_gnre_para_nota(nota)
                    guia = GuiaGNRE(
                        nota_id=nota.id,
                        uf_favorecida=nota.uf_destino,
                        codigo_receita=get_str('gnre_receita_padrao', Config.GNRE_RECEITA_PADRAO),
                        valor_principal=principal,
                        valor_fecp=fecp,
                        valor_total=total,
                        data_vencimento=data_vencimento_gnre(nota),
                        status='SEM_GNRE',
                        ambiente_integracao=self.modo_service.get_ambiente()
                    )
                    db.session.add(guia)
                    db.session.commit()
                    print(f"  UF {nota.uf_destino} sem GNRE nacional - pronta para PCLANC (guia {guia.id})")
                    logger.info(
                        f"Guia SEM_GNRE (PCLANC direto) | nota={nota.numnota} | "
                        f"uf={nota.uf_destino} | valor={float(guia.valor_total):.2f}"
                    )
                    continue

                principal, fecp, total = valores_gnre_para_nota(nota)

                # ---- Nota abaixo do mínimo da UF (ex.: MA R$ 10,00) ----
                # Em modo INDIVIDUAL (nota_id), sem possibilidade de agrupar, a
                # nota é RESERVADA como ABAIXO_MINIMO — o fluxo automático a
                # agrupa com outras notas em execuções futuras (nunca envia
                # sozinha, pois o portal rejeita com erro 700).
                uf_nota = (nota.uf_destino or '').strip().upper()
                receita = get_str('gnre_receita_padrao', Config.GNRE_RECEITA_PADRAO)
                from app.services.config_uf_gnre import obter_valor_minimo_guia
                valor_minimo_nota = obter_valor_minimo_guia(uf_nota, receita)
                if valor_minimo_nota and float(total or 0) < valor_minimo_nota:
                    guia_abaixo = GuiaGNRE(
                        nota_id=nota.id,
                        uf_favorecida=nota.uf_destino,
                        codigo_receita=receita,
                        valor_principal=principal,
                        valor_fecp=fecp,
                        valor_total=total,
                        data_vencimento=data_vencimento_gnre(nota),
                        status='ABAIXO_MINIMO',
                        ambiente_integracao=self.modo_service.get_ambiente()
                    )
                    db.session.add(guia_abaixo)
                    db.session.commit()
                    print(
                        f"  Nota {nota.numnota} abaixo do mínimo da UF {uf_nota} "
                        f"(R$ {float(total or 0):.2f} < R$ {valor_minimo_nota:.2f}) — "
                        f"reservada (ABAIXO_MINIMO)"
                    )
                    logger.info(
                        f"Nota reservada ABAIXO_MINIMO | nota={nota.numnota} | "
                        f"uf={uf_nota} | valor={float(total or 0):.2f} | mínimo={valor_minimo_nota:.2f}"
                    )
                    continue

                guia = GuiaGNRE(
                    nota_id=nota.id,
                    uf_favorecida=nota.uf_destino,
                    codigo_receita=get_str('gnre_receita_padrao', Config.GNRE_RECEITA_PADRAO),
                    valor_principal=principal,
                    valor_fecp=fecp,
                    valor_total=total,
                    data_vencimento=data_vencimento_gnre(nota),
                    status='EM_PROCESSAMENTO',
                    ambiente_integracao=self.modo_service.get_ambiente()
                )
                db.session.add(guia)
                db.session.flush()

                autorizar_envio = self._obter_autorizacao_envio()

                resultado = self.gnre_service.emitir_gnre_individual(
                    guia,
                    autorizar_envio=autorizar_envio
                )
                self.resultados_envio[nota.id] = resultado

                if resultado.get('sucesso'):
                    guia.codigo_barras = resultado['codigo_barras']
                    guia.linha_digitavel = resultado['linha_digitavel']
                    guia.qrcode_payload = resultado.get('qrcode_payload')
                    guia.status = 'EMITIDA'
                    # Vencimento/valor efetivos devolvidos pela UF (ex.: TO mínimo R$ 3,00)
                    aplicar_retorno_uf(guia, resultado)
                    guia.data_emissao = datetime.now()
                    guias_emitidas.append(guia)

                    print(f"  Guia emitida: {guia.codigo_barras} - R$ {guia.valor_total:.2f}")
                    logger.info(
                        f"Guia emitida | nota={nota.numnota} | uf={nota.uf_destino} | "
                        f"código_barras={guia.codigo_barras} | valor={float(guia.valor_total):.2f}"
                    )
                else:
                    # Se o envio foi bloqueado (guard de segurança), remove a guia
                    # para não poluir o banco (semelhante à rota /notas).
                    erro = (resultado.get('erro') or '').lower()
                    if 'autorizado' in erro:
                        db.session.delete(guia)
                        db.session.commit()
                        print(f"  Envio bloqueado (guard): {resultado.get('erro')}")
                        logger.warning(
                            f"Envio GNRE bloqueado | nota={nota.numnota} | "
                            f"erro={resultado.get('erro')}"
                        )
                        continue

                    # Tratamento por situação:
                    # - EM_PROCESSAMENTO (Lote 4): guia aguardando processamento —
                    #   NÃO é erro definitivo; recibo salvo para reconsulta.
                    # - demais erros: status ERRO + mensagem detalhada.
                    if resultado.get('situacao') == 'EM_PROCESSAMENTO':
                        guia.status = 'EM_PROCESSAMENTO'
                        guia.mensagem_erro = resultado.get('erro')
                    else:
                        guia.status = 'ERRO'
                        guia.mensagem_erro = resultado.get('erro')
                        # Rejeição DEFINITIVA da UF (ex.: 326 — receita exige
                        # mínimo de documentos via webservice): a guia só se
                        # resolve no Portal GNRE. Marca para a reconsulta
                        # automática não insistir nem recriar a guia.
                        if motivos_exigem_emissao_manual(resultado.get('motivos')):
                            guia.exige_emissao_manual = True
                            guia.mensagem_erro = mensagem_emissao_manual(
                                guia, resultado.get('motivos')
                            )
                    # Armazenar recibo + dados do protocolo (mesmo em erro de
                    # consulta, para permitir reconsulta manual/automática).
                    self._persistir_dados_recibo(guia, resultado)
                    print(f"  Erro ao emitir: {resultado.get('erro')}")
                    logger.error(f"Erro ao emitir guia | nota={nota.numnota} | erro={resultado.get('erro')}")

                db.session.commit()

            except Exception as e:
                db.session.rollback()
                print(f"  Erro ao emitir guia para nota {nota.numnota}: {str(e)}")
                logger.error(f"Erro ao emitir guia para nota {nota.numnota}: {str(e)}")

        return guias_emitidas

    def _agrupar_e_emitir_abaixo_minimo(self, notas_pendentes):
        """
        Agrupa notas abaixo do valor mínimo da UF em guias multi-documentos (tipoGnre=1).

        Combina guias ABAIXO_MINIMO acumuladas com novas notas pendentes abaixo
        do mínimo (mesma UF + filial + receita + período de apuração). Grupos
        com soma >= mínimo geram uma guia consolidada (is_multi=True) enviada ao
        portal; notas que continuam abaixo do mínimo ficam reservadas como
        ABAIXO_MINIMO para acúmulo em execuções futuras.

        Returns:
            tuple (guias_multi_emitidas, notas_restantes):
                guias_multi_emitidas: guias multi EMITIDAS com sucesso.
                notas_restantes: notas que seguem o fluxo individual
                    (UFs sem valor mínimo OU valor >= mínimo).
        """
        from app.services.config_uf_gnre import obter_valor_minimo_guia

        receita = get_str('gnre_receita_padrao', Config.GNRE_RECEITA_PADRAO)
        guias_emitidas = []

        # ---- Separar pendentes: abaixo do mínimo vs normais ----
        notas_abaixo = []
        notas_normais = []
        for nota in notas_pendentes:
            uf = (nota.uf_destino or '').strip().upper()
            valor_minimo = obter_valor_minimo_guia(uf, receita)
            if not valor_minimo:
                notas_normais.append(nota)
                continue
            _, _, total = valores_gnre_para_nota(nota)
            if float(total or 0) < valor_minimo:
                notas_abaixo.append(nota)
            else:
                notas_normais.append(nota)

        # ---- Guias ABAIXO_MINIMO acumuladas (notas já reservadas) ----
        notas_acumuladas = []
        for g in GuiaGNRE.query.filter_by(status='ABAIXO_MINIMO').all():
            if g.nota and g.nota.status == 'ATIVA':
                notas_acumuladas.append(g.nota)

        # ---- Montar grupos por (uf, filial, receita, mês/ano) ----
        # Quando há pelo menos UMA nota abaixo do mínimo no grupo, TODAS as
        # notas do grupo (abaixo E acima do mínimo pendentes) são consolidadas
        # numa única guia (tipoGnre=1) — ex.: reservada R$ 6,00 + pendente
        # R$ 12,00 → guia única de R$ 18,00 (não perde a chance de agrupar).
        grupos = {}
        for nota in notas_abaixo + notas_acumuladas:
            if self._nota_em_guia_multi_ativa(nota):
                continue  # já coberta por guia multi ativa (EMITIDA/EM_PROCESSAMENTO/ERRO)
            uf = (nota.uf_destino or '').strip().upper()
            mes = nota.data_emissao.month if nota.data_emissao else 0
            ano = nota.data_emissao.year if nota.data_emissao else 0
            chave = (uf, str(nota.codfilial or ''), receita, mes, ano)
            grupos.setdefault(chave, {'abaixo': [], 'normais': []})['abaixo'].append(nota)

        notas_fluxo_normal = list(notas_normais)  # saída para o fluxo individual
        for nota in notas_normais:
            uf = (nota.uf_destino or '').strip().upper()
            mes = nota.data_emissao.month if nota.data_emissao else 0
            ano = nota.data_emissao.year if nota.data_emissao else 0
            chave = (uf, str(nota.codfilial or ''), receita, mes, ano)
            if chave in grupos:
                grupos[chave]['normais'].append(nota)

        # ---- Criar guias multi quando soma >= mínimo ----
        para_reservar = []  # notas que continuarão ABAIXO_MINIMO (apenas as abaixo)
        for chave, dados in grupos.items():
            uf = chave[0]
            receita_g = chave[2]
            grupo = dados['abaixo'] + dados['normais']
            if len(grupo) < 2:
                para_reservar.extend(dados['abaixo'])
                continue
            valor_minimo = obter_valor_minimo_guia(uf, receita_g)
            soma = sum(float(valores_gnre_para_nota(n)[2] or 0) for n in grupo)
            if not valor_minimo or soma < valor_minimo:
                para_reservar.extend(dados['abaixo'])
                continue

            guia_multi = self._criar_guia_multi_documentos(grupo, uf, receita_g)
            if not guia_multi:
                para_reservar.extend(dados['abaixo'])
                continue
            db.session.commit()

            # Emitir a guia consolidada (tipoGnre=1) — mesmo fluxo individual
            autorizar_envio = self._obter_autorizacao_envio()
            resultado = self.gnre_service.emitir_gnre_individual(
                guia_multi,
                autorizar_envio=autorizar_envio
            )

            if resultado.get('sucesso'):
                guia_multi.codigo_barras = resultado['codigo_barras']
                guia_multi.linha_digitavel = resultado['linha_digitavel']
                guia_multi.qrcode_payload = resultado.get('qrcode_payload')
                guia_multi.status = 'EMITIDA'
                # Vencimento/valor efetivos devolvidos pela UF (ex.: TO mínimo R$ 3,00)
                aplicar_retorno_uf(guia_multi, resultado)
                guia_multi.data_emissao = datetime.now()
                guia_multi.mensagem_erro = None
                guias_emitidas.append(guia_multi)
                print(
                    f"  Guia multi emitida: {guia_multi.codigo_barras} - "
                    f"R$ {guia_multi.valor_total:.2f} "
                    f"(notas {[n.numnota for n in grupo]})"
                )
                logger.info(
                    f"Guia multi emitida | guia={guia_multi.id} | "
                    f"notas={[n.numnota for n in grupo]} | valor=R$ {soma:.2f}"
                )
                db.session.commit()

                # Guia consolidada EMITIDA: remove as guias ABAIXO_MINIMO antigas
                # do grupo (nunca enviadas ao portal — sem recibo/barcode).
                for nota in grupo:
                    for g_antiga in GuiaGNRE.query.filter_by(
                        nota_id=nota.id, status='ABAIXO_MINIMO'
                    ).all():
                        db.session.delete(g_antiga)
                db.session.commit()
                # Normais do grupo foram consolidadas — fora do fluxo individual
                notas_fluxo_normal = [n for n in notas_fluxo_normal if n not in grupo]
                continue

            erro = (resultado.get('erro') or '').lower()
            if 'autorizado' in erro:
                db.session.delete(guia_multi)
                db.session.commit()
                # Re-reserva apenas as abaixo do mínimo; as normais do grupo
                # continuam em notas_fluxo_normal (fluxo individual).
                para_reservar.extend(dados['abaixo'])
                print(f"  Envio guia multi bloqueado (guard): {resultado.get('erro')}")
                logger.warning(f"Envio guia multi bloqueado | erro={resultado.get('erro')}")
                continue

            if resultado.get('situacao') == 'EM_PROCESSAMENTO':
                guia_multi.status = 'EM_PROCESSAMENTO'
                guia_multi.mensagem_erro = resultado.get('erro')
            else:
                guia_multi.status = 'ERRO'
                guia_multi.mensagem_erro = resultado.get('erro')
            self._persistir_dados_recibo(guia_multi, resultado)
            db.session.commit()
            print(f"  Erro ao emitir guia multi: {resultado.get('erro')}")
            logger.error(
                f"Erro ao emitir guia multi | guia={guia_multi.id} | "
                f"erro={resultado.get('erro')}"
            )

        # ---- Reservar notas que continuam abaixo do mínimo ----
        # (cria guia ABAIXO_MINIMO individual para cada nota ainda sem guia ativa)
        for nota in para_reservar:
            if self._nota_tem_guia_ativa(nota):
                continue  # já reservada (ABAIXO_MINIMO acumulada)
            principal, fecp, total = valores_gnre_para_nota(nota)
            guia_abaixo = GuiaGNRE(
                nota_id=nota.id,
                uf_favorecida=nota.uf_destino,
                codigo_receita=receita,
                valor_principal=principal,
                valor_fecp=fecp,
                valor_total=total,
                data_vencimento=data_vencimento_gnre(nota),
                status='ABAIXO_MINIMO',
                ambiente_integracao=self.modo_service.get_ambiente()
            )
            db.session.add(guia_abaixo)
            db.session.commit()
            logger.info(
                f"Nota reservada ABAIXO_MINIMO (agrupamento) | nota={nota.numnota} | "
                f"uf={(nota.uf_destino or '').upper()} | valor=R$ {float(total or 0):.2f}"
            )

        return guias_emitidas, notas_fluxo_normal

    def reenviar_guias_erro(self, guia_id=None, nota_id=None):
        """
        Reenvia guias que ficaram com status ERRO para o webservice GNRE.

        Args:
            guia_id: se informado, reenvia APENAS esta guia.
            nota_id: se informado, reenvia as guias ERRO desta nota.

        Retorna lista de guias reemitidas com sucesso.
        """
        query = GuiaGNRE.query.filter_by(status='ERRO')
        if guia_id:
            query = query.filter(GuiaGNRE.id == guia_id)
        if nota_id:
            query = query.filter(GuiaGNRE.nota_id == nota_id)
        guias_erro = query.all()

        if not guias_erro:
            return []

        # Autorização de envio (mesma regra da emissão)
        autorizar_envio = self._obter_autorizacao_envio()

        reenviadas = []
        for guia in guias_erro:
            try:
                nota = guia.nota
                print(f"  Reenviando guia {guia.id} da nota {nota.numnota if nota else '?'} ...")

                resultado = self.gnre_service.emitir_gnre_individual(
                    guia,
                    autorizar_envio=autorizar_envio
                )

                if resultado.get('sucesso'):
                    guia.codigo_barras = resultado['codigo_barras']
                    guia.linha_digitavel = resultado['linha_digitavel']
                    guia.qrcode_payload = resultado.get('qrcode_payload')
                    guia.status = 'EMITIDA'
                    # Vencimento/valor efetivos devolvidos pela UF (ex.: TO mínimo R$ 3,00)
                    aplicar_retorno_uf(guia, resultado)
                    guia.data_emissao = datetime.now()
                    guia.mensagem_erro = None
                    # tentativas_envio NÃO é incrementado aqui: o GNREService já
                    # conta a tentativa no início do envio (ela entra no
                    # identificadorGuia) — incrementar de novo duplicaria.
                    guia.recibo_lote = resultado.get('recibo')
                    guia.ambiente_integracao = self.modo_service.get_ambiente()
                    reenviadas.append(guia)

                    print(f"  Guia reemitida: {guia.codigo_barras} - R$ {guia.valor_total:.2f}")
                    logger.info(
                        f"Guia reenviada com sucesso | guia_id={guia.id} | "
                        f"nota={nota.numnota if nota else '?'} | código_barras={guia.codigo_barras}"
                    )
                else:
                    # Se o envio foi bloqueado (guard), mantém status ERRO e atualiza mensagem
                    erro = (resultado.get('erro') or '').lower()
                    if 'autorizado' in erro:
                        print(f"  Envio bloqueado (guard): {resultado.get('erro')}")
                        logger.warning(
                            f"Reenvio GNRE bloqueado | guia_id={guia.id} | "
                            f"erro={resultado.get('erro')}"
                        )
                        # Não alterar status — permanece ERRO para tentativa futura
                        continue

                    guia.mensagem_erro = resultado.get('erro')
                    # Rejeição definitiva da UF (326/303/304): marca a guia como
                    # "emissão manual no portal" — a reconsulta automática para.
                    if motivos_exigem_emissao_manual(resultado.get('motivos')):
                        guia.exige_emissao_manual = True
                        guia.mensagem_erro = mensagem_emissao_manual(
                            guia, resultado.get('motivos')
                        )
                    # Persistir recibo + dados do protocolo (mesmo em erro de
                    # consulta, para permitir reconsulta manual/automática).
                    self._persistir_dados_recibo(guia, resultado)
                    print(f"  Erro no reenvio: {resultado.get('erro')}")
                    logger.error(
                        f"Erro ao reenviar guia | guia_id={guia.id} | "
                        f"nota={nota.numnota if nota else '?'} | erro={resultado.get('erro')}"
                    )

                db.session.commit()

            except Exception as e:
                db.session.rollback()
                guia.mensagem_erro = str(e)
                db.session.commit()
                print(f"  Erro no reenvio da guia {guia.id}: {str(e)}")
                logger.error(f"Erro no reenvio da guia {guia.id}: {str(e)}")

        return reenviadas

    # ============================================================
    # Reconsulta de protocolo (manual OU automática)
    # ============================================================

    def integrar_nota_manual(self, nota_id):
        """
        Integra manualmente UMA nota (gera a GNRE e envia ao webservice).

        Centraliza a lógica usada pelas rotas de /notas (tanto a rota
        tradicional por redirect quanto as novas rotas JSON usadas pela
        animação AJAX de espera de ~30s).

        Args:
            nota_id: ID da nota fiscal.

        Returns:
            dict com o resultado estruturado:
            {
                'sucesso': bool,
                'mensagem': str,
                'status': str,          # status da guia ao final
                'recibo': str | None,
                'guia_id': int | None,
                'erro': str | None,
            }
        """
        nota = NotaFiscal.query.get_or_404(nota_id)

        # Verificar se a nota já possui guia NÃO cancelada
        guia_existente = GuiaGNRE.query.filter(
            GuiaGNRE.nota_id == nota.id,
            GuiaGNRE.status != 'CANCELADA'
        ).first()
        if guia_existente:
            return {
                'sucesso': False,
                'status': guia_existente.status,
                'guia_id': guia_existente.id,
                'recibo': guia_existente.recibo_lote,
                'erro': f'Nota {nota.numnota} já possui GNRE ({guia_existente.status}) — integração manual ignorada.',
            }

        if nota.status != 'ATIVA':
            return {
                'sucesso': False,
                'status': None,
                'erro': f'Nota {nota.numnota} está {nota.status} — não é possível integrar.',
            }

        # Antes de tentar, remover guias ERRO de tentativas anteriores do guard
        # (permite tentar novamente quando autorizado, sem poluir o banco)
        guias_erro_guard = GuiaGNRE.query.filter(
            GuiaGNRE.nota_id == nota.id,
            GuiaGNRE.status == 'ERRO'
        ).all()
        for g in guias_erro_guard:
            if g.mensagem_erro and 'autorizado' in (g.mensagem_erro or '').lower():
                db.session.delete(g)
        db.session.commit()

        try:
            # Emitir guia pendente apenas para esta nota
            guias_geradas = self._emitir_guias_pendentes(force=True, nota_id=nota.id)

            # Encontrar a guia criada para esta nota (ignora guias CANCELADAS
            # antigas — a nova guia é a de maior id, não cancelada)
            guia = (
                GuiaGNRE.query.filter(
                    GuiaGNRE.nota_id == nota.id,
                    GuiaGNRE.status != 'CANCELADA'
                )
                .order_by(GuiaGNRE.id.desc())
                .first()
            )

            if guia and guia.status == 'EMITIDA':
                return {
                    'sucesso': True,
                    'mensagem': f'GNRE emitida com sucesso para a nota {nota.numnota} ({guia.codigo_barras}).',
                    'status': 'EMITIDA',
                    'guia_id': guia.id,
                    'codigo_barras': guia.codigo_barras,
                    'recibo': guia.recibo_lote,
                }
            elif guia and guia.status == 'ERRO':
                # Se o erro for o guard de segurança (envio não autorizado),
                # remove a guia para permitir nova tentativa quando autorizado.
                erro = (guia.mensagem_erro or '').lower()
                if 'autorizado' in erro:
                    db.session.delete(guia)
                    db.session.commit()
                    return {
                        'sucesso': False,
                        'status': None,
                        'erro': (
                            f'Integração da nota {nota.numnota} não autorizada para '
                            f'envio ao webservice GNRE. Nenhuma guia foi persistida.'
                        ),
                    }
                db.session.commit()
                return {
                    'sucesso': False,
                    'status': 'ERRO',
                    'guia_id': guia.id,
                    'recibo': guia.recibo_lote,
                    'mensagem_erro': guia.mensagem_erro or 'erro desconhecido',
                    'erro': guia.mensagem_erro or f'Erro ao emitir GNRE da nota {nota.numnota}.',
                }
            elif guia and guia.status == 'EM_PROCESSAMENTO':
                db.session.commit()
                return {
                    'sucesso': False,
                    'status': 'EM_PROCESSAMENTO',
                    'guia_id': guia.id,
                    'recibo': guia.recibo_lote,
                    'mensagem_erro': guia.mensagem_erro or '',
                    'erro': (
                        f'Lote da nota {nota.numnota} recebido (protocolo '
                        f'{guia.recibo_lote or "—"}). Aguardando processamento — '
                        f'reconsulte em alguns minutos.'
                    ),
                }
            elif guia and guia.status == 'ABAIXO_MINIMO':
                # Guia multi-documentos (tipoGnre=1): nota reservada com valor
                # abaixo do mínimo da UF — aguarda acúmulo automático.
                db.session.commit()
                return {
                    'sucesso': False,
                    'status': 'ABAIXO_MINIMO',
                    'guia_id': guia.id,
                    'erro': (
                        f'Nota {nota.numnota} com valor abaixo do mínimo da UF '
                        f'{guia.uf_favorecida} — reservada (ABAIXO_MINIMO). O '
                        f'processamento automático agrupa com outras notas até '
                        f'atingir o mínimo e emite uma guia consolidada '
                        f'(tipoGnre=1).'
                    ),
                }
            elif guia and guia.status == 'SEM_GNRE':
                # UF sem portal nacional (ES/SP): a guia nasce pronta para o
                # PCLANC — não existe envio ao webservice.
                db.session.commit()
                return {
                    'sucesso': True,
                    'mensagem': (
                        f'Nota {nota.numnota} é de UF sem GNRE nacional '
                        f'({guia.uf_favorecida}) — guia criada para lançamento '
                        f'direto no PCLANC. Não há envio ao webservice.'
                    ),
                    'status': 'SEM_GNRE',
                    'guia_id': guia.id,
                }
            else:
                db.session.commit()
                # O envio pode ter sido bloqueado pelo guard, que APAGA a guia
                # (para permitir nova tentativa). Nesse caso ``guia`` é None e
                # a resposta tem de dizer o MOTIVO real — antes ela dizia
                # "criada como pendente" e escondia a trava de segurança
                # (foi o que confundiu a nota 3829 em 23/11/2026).
                resultado_envio = (
                    getattr(self, 'resultados_envio', {}) or {}
                ).get(nota.id) or {}
                motivo = str(resultado_envio.get('erro') or '').strip()
                if 'autorizado' in motivo.lower():
                    return {
                        'sucesso': False,
                        'status': 'NAO_AUTORIZADO',
                        'guia_id': None,
                        'erro': (
                            f'Integração da nota {nota.numnota} não autorizada '
                            f'para envio ao webservice GNRE. Nenhuma guia foi '
                            f'persistida. {motivo}'
                        ).strip(),
                    }
                if motivo:
                    return {
                        'sucesso': False,
                        'status': 'PENDENTE',
                        'guia_id': None,
                        'erro': motivo,
                    }
                return {
                    'sucesso': False,
                    'status': 'PENDENTE',
                    'guia_id': guia.id if guia else None,
                    'erro': (
                        f'GNRE da nota {nota.numnota} criada como pendente e '
                        f'aguardando autorização de envio ao webservice.'
                    ),
                }
        except Exception as e:
            db.session.rollback()
            return {'sucesso': False, 'erro': f'Erro ao integrar nota {nota.numnota}: {str(e)}'}

    def integrar_notas_em_lote(self, nota_ids):
        """Integra multiplas notas em lote (max 50 por vez)."""

        if not nota_ids:
            return {'sucesso': False, 'erro': 'Nenhuma nota selecionada.'}

        if len(nota_ids) > 50:
            return {
                'sucesso': False,
                'erro': (
                    'Selecao excede o limite de 50 guias por lote do portal '
                    'GNRE. Selecione no maximo 50 notas por vez.'
                )
            }

        notas_validas = NotaFiscal.query.filter(
            NotaFiscal.id.in_(nota_ids),
            NotaFiscal.tem_difal == True,
            NotaFiscal.status == 'ATIVA'
        ).filter(
            # Nota disponível quando NÃO possui guia ou quando TODAS as guias
            # existentes estão CANCELADAS (permite reintegrar após cancelamento).
            ~NotaFiscal.guias.any(GuiaGNRE.status != 'CANCELADA')
        ).all()

        if not notas_validas:
            return {
                'sucesso': False,
                'erro': (
                    'Nenhuma das notas selecionadas esta disponivel para '
                    'integracao (ja possuem guia, nao tem DIFAL ou nao estao ativas).'
                )
            }

        ids_validos = [n.id for n in notas_validas]

        try:
            guias_emitidas = self._emitir_guias_pendentes(
                force=True,
                nota_ids=ids_validos
            )

            emitidas = len(guias_emitidas)
            quantas_processadas = len(ids_validos)

            guias_erro = GuiaGNRE.query.filter(
                GuiaGNRE.nota_id.in_(ids_validos),
                GuiaGNRE.status == 'ERRO'
            ).all()
            erros = []
            for g in guias_erro:
                nota = NotaFiscal.query.get(g.nota_id)
                erros.append({
                    'nota_id': g.nota_id,
                    'numnota': nota.numnota if nota else '?',
                    'erro': g.mensagem_erro or 'erro desconhecido',
                })

            db.session.commit()

            mensagem = (
                f'{emitidas} guia(s) emitida(s) de {quantas_processadas} '
                f'nota(s) processada(s).'
            )
            if erros:
                mensagem += f' {len(erros)} nota(s) com erro.'

            return {
                'sucesso': emitidas > 0,
                'mensagem': mensagem,
                'quantidade': quantas_processadas,
                'emitidas': emitidas,
                'erros': erros,
            }

        except Exception as e:
            db.session.rollback()
            logger.error(f"Erro ao integrar notas em lote: {str(e)}")
            return {'sucesso': False, 'erro': f'Erro ao integrar notas: {str(e)}'}

    def integrar_notas_em_lote_agrupado(self, nota_ids, permitir_agrupamento_ma=True, dry_run=False):
        """
        Integra múltiplas notas em LOTES AGRUPADOS (Manual v2.15).

        Divide automaticamente as notas em lotes de até
        ``Config.GNRE_LOTE_MAX_GUIAS`` (default 10), agrupando por UF
        (isolamento de falhas: se a BA falhar, o lote da BA não derruba o
        lote de outra UF). Cada lote é enviado numa ÚNICA mensagem SOAP e
        consultado UMA vez (~35s por lote, independente da quantidade).

        O usuário NÃO precisa se preocupar com divisão: seleciona 12 notas,
        o sistema divide sozinho (ex.: 10+2; ou 6 BA + 6 PR → 2 lotes).

        Fallback automático:
        - Se o lote for rejeitado na RECEPÇÃO (código != 100) ou tiver erro
          de processamento do lote inteiro (404/156), as guias daquele lote
          são reenviadas INDIVIDUALMENTE (fallback nota a nota) — limita o
          impacto a um grupo e dá mensagem de erro por nota.

        Agrupamento multi-documentos (UFs com valor mínimo — ex.: MA R$ 10,00):
        - Quando ``permitir_agrupamento_ma=True``, notas com valor abaixo do
          mínimo configurado no perfil da UF (``valorMinimoGuia`` em
          ``config/gnre_uf/<receita>/<UF>.json``) são agrupadas em uma única
          guia (tipoGnre=1) com outras notas abaixo do mínimo (mesma filial +
          receita + período de apuração), se a soma >= mínimo.
        - Com ``dry_run=True`` (rota /notas/integrar-lote), a detecção retorna
          ``precisa_agrupamento_ma=True`` + lista de notas abaixo do mínimo
          SEM emitir nada — o frontend exibe o modal de confirmação. Se não há
          notas abaixo do mínimo, o dry_run prossegue com a emissão normal.

        Args:
            nota_ids: lista de IDs de notas (até 50).
            permitir_agrupamento_ma: se True, permite agrupar notas abaixo do mínimo.
            dry_run: se True, apenas detecta e retorna as notas abaixo do mínimo
                (sem emitir) quando houver agrupamento necessário.

        Returns:
            dict: {
                'sucesso': bool,
                'mensagem': str,
                'quantidade': int,
                'emitidas': int,
                'lotes': int,
                'erros': [{'nota_id', 'numnota', 'erro'}],
                'precisa_agrupamento_ma': bool,  # True se há notas abaixo do mínimo
                'notas_abaixo_minimo_ma': [{'nota_id', 'numnota', 'valor', 'valor_minimo'}],
                'guias_multi': int,  # guias consolidadas criadas
            }
        """
        MAX_NOTAS = 50
        if not nota_ids:
            return {'sucesso': False, 'erro': 'Nenhuma nota selecionada.'}
        if len(nota_ids) > MAX_NOTAS:
            return {
                'sucesso': False,
                'erro': (
                    f'Seleção excede o limite de {MAX_NOTAS} guias por execução '
                    f'do portal GNRE. Selecione no máximo {MAX_NOTAS} notas por vez.'
                )
            }

        notas_validas = NotaFiscal.query.filter(
            NotaFiscal.id.in_(nota_ids),
            NotaFiscal.tem_difal == True,
            NotaFiscal.status == 'ATIVA'
        ).filter(
            ~NotaFiscal.guias.any(GuiaGNRE.status != 'CANCELADA')
        ).all()

        # Excluir notas não-âncora já vinculadas a uma guia multi ativa
        # (elas não possuem GuiaGNRE própria — o vínculo é N:N).
        notas_validas = [n for n in notas_validas if not self._nota_em_guia_multi_ativa(n)]

        if not notas_validas:
            return {
                'sucesso': False,
                'erro': (
                    'Nenhuma das notas selecionadas está disponível para '
                    'integração (já possuem guia, não têm DIFAL ou não estão ativas).'
                )
            }

        # Autorização de envio
        autorizar_envio = self._obter_autorizacao_envio()
        receita = get_str('gnre_receita_padrao', Config.GNRE_RECEITA_PADRAO)

        # ---- Detecção de notas abaixo do mínimo (qualquer UF com valorMinimoGuia) ----
        # A regra de negócio (valor mínimo por UF) vive no perfil declarativo
        # config/gnre_uf/<receita>/<UF>.json — NÃO hardcoded no código.
        notas_abaixo_minimo = []   # dicts para o retorno (confirmação/modal)
        notas_abaixo = []          # objetos NotaFiscal abaixo do mínimo
        notas_normais = []         # objetos NotaFiscal sem mínimo (fluxo normal)
        if permitir_agrupamento_ma:
            from app.services.config_uf_gnre import obter_valor_minimo_guia
            for nota in notas_validas:
                uf = (nota.uf_destino or '').strip().upper()
                valor_minimo = obter_valor_minimo_guia(uf, receita)
                if not valor_minimo:
                    notas_normais.append(nota)
                    continue
                _, _, total = valores_gnre_para_nota(nota)
                if float(total or 0) < valor_minimo:
                    notas_abaixo_minimo.append({
                        'nota_id': nota.id,
                        'numnota': nota.numnota,
                        'valor': float(total or 0),
                        'valor_minimo': valor_minimo,
                        'uf': uf,
                    })
                    notas_abaixo.append(nota)
                else:
                    notas_normais.append(nota)
        else:
            # Agrupamento desabilitado: TODAS seguem o fluxo normal (antigo
            # comportamento — notas abaixo do mínimo seriam enviadas e o
            # portal as rejeitaria; usado apenas se o usuário desativar).
            notas_normais = list(notas_validas)

        # ---- Dry run: retorna para confirmação SEM emitir nada ----
        if dry_run and notas_abaixo_minimo:
            return {
                'sucesso': False,
                'precisa_agrupamento_ma': True,
                'notas_abaixo_minimo_ma': notas_abaixo_minimo,
                'mensagem': (
                    f'{len(notas_abaixo_minimo)} nota(s) com valor abaixo do mínimo '
                    f'da UF (mínimo R$ {notas_abaixo_minimo[0]["valor_minimo"]:.2f}). '
                    'É necessário agrupar em uma única guia (tipoGnre=1) — '
                    'confirme o agrupamento para emitir a guia consolidada.'
                ),
            }

        # ---- Agrupar notas abaixo do mínimo em guias multi-documentos ----
        # Critério de grupo: mesma UF + filial + receita + período de apuração
        # (mês/ano da data de emissão da nota).
        #
        # IMPORTANTE (25/08/2026): quando há PELO MENOS UMA nota abaixo do
        # mínimo no grupo, TODAS as notas do grupo (abaixo E acima do mínimo)
        # são consolidadas numa única guia (tipoGnre=1). Ex.: selecionar MA
        # R$ 6,00 + MA R$ 12,00 → UMA guia de R$ 18,00. Antes, a nota acima do
        # mínimo era emitida individualmente primeiro e a abaixo ficava
        # reservada — perdendo a oportunidade de agrupar (erro 700 no portal).
        guias_multi = []
        emitidas_multi = 0
        erros_multi = []
        notas_fluxo_normal = list(notas_normais)  # alimenta o fluxo de lotes normais
        if notas_abaixo and permitir_agrupamento_ma:
            def _chave_grupo(nota):
                uf_n = (nota.uf_destino or '').strip().upper()
                mes = nota.data_emissao.month if nota.data_emissao else 0
                ano = nota.data_emissao.year if nota.data_emissao else 0
                return (uf_n, str(nota.codfilial or ''), receita, mes, ano)

            grupos_abaixo = {}
            for nota in notas_abaixo:
                chave = _chave_grupo(nota)
                grupos_abaixo.setdefault(chave, {'abaixo': [], 'normais': []})
                grupos_abaixo[chave]['abaixo'].append(nota)
            for nota in notas_normais:
                chave = _chave_grupo(nota)
                if chave in grupos_abaixo:
                    grupos_abaixo[chave]['normais'].append(nota)

            for chave, dados in grupos_abaixo.items():
                uf = chave[0]
                receita_g = chave[2]
                grupo = dados['abaixo'] + dados['normais']
                valor_minimo = obter_valor_minimo_guia(uf, receita_g)
                soma = sum(float(valores_gnre_para_nota(n)[2] or 0) for n in grupo)

                if len(grupo) >= 2 and valor_minimo and soma >= valor_minimo:
                    guia_multi = self._criar_guia_multi_documentos(grupo, uf, receita_g)
                    if guia_multi:
                        db.session.commit()
                        guias_multi.append(guia_multi)
                        # Normais do grupo foram consolidadas — fora do fluxo individual
                        notas_fluxo_normal = [n for n in notas_fluxo_normal if n not in grupo]
                        continue

                # Grupo insuficiente (grupo de 1 nota ou soma < mínimo): reserva
                # APENAS as notas abaixo do mínimo como ABAIXO_MINIMO — as
                # normais do grupo seguem o fluxo individual (>= mínimo, podem
                # ser emitidas sozinhas).
                for nota in dados['abaixo']:
                    principal, fecp, total = valores_gnre_para_nota(nota)
                    guia_abaixo = GuiaGNRE(
                        nota_id=nota.id,
                        uf_favorecida=nota.uf_destino,
                        codigo_receita=receita,
                        valor_principal=principal,
                        valor_fecp=fecp,
                        valor_total=total,
                        data_vencimento=data_vencimento_gnre(nota),
                        status='ABAIXO_MINIMO',
                        ambiente_integracao=self.modo_service.get_ambiente()
                    )
                    db.session.add(guia_abaixo)
                    erros_multi.append({
                        'nota_id': nota.id,
                        'numnota': nota.numnota,
                        'erro': (
                            f'Valor abaixo do mínimo da UF {uf} '
                            f'(R$ {valor_minimo:.2f}) e soma do grupo '
                            f'(R$ {soma:.2f}) insuficiente — nota reservada '
                            f'aguardando acúmulo (ABAIXO_MINIMO).'
                        ),
                    })
                db.session.commit()

            # ---- Emitir guias multi (lote próprio, tipoGnre=1) ----
            if guias_multi:
                retornos_multi = self.gnre_service.emitir_lote_agrupado(
                    guias_multi,
                    autorizar_envio=autorizar_envio
                )
                retornos_por_guia = {}
                for r in retornos_multi or []:
                    if r and r.get('guia_id'):
                        retornos_por_guia[r['guia_id']] = r

                for guia in guias_multi:
                    r = retornos_por_guia.get(guia.id)
                    if r is None:
                        guia.status = 'ERRO'
                        guia.mensagem_erro = 'Sem retorno do lote agrupado para esta guia multi.'
                        db.session.commit()
                        erros_multi.append({
                            'nota_id': guia.nota_id,
                            'numnota': guia.nota.numnota if guia.nota else '?',
                            'erro': guia.mensagem_erro,
                        })
                        continue

                    if r.get('sucesso'):
                        guia.codigo_barras = r.get('codigo_barras')
                        guia.linha_digitavel = r.get('linha_digitavel')
                        guia.qrcode_payload = r.get('qrcode_payload')
                        guia.status = 'EMITIDA'
                        # Vencimento/valor efetivos devolvidos pela UF (ex.: TO mínimo R$ 3,00)
                        aplicar_retorno_uf(guia, r)
                        guia.data_emissao = datetime.now()
                        guia.mensagem_erro = None
                        self._persistir_dados_recibo(guia, r)
                        db.session.commit()
                        emitidas_multi += 1
                        logger.info(
                            f"Guia multi emitida | guia={guia.id} | "
                            f"notas={[v.nota.numnota for v in guia.vinculos.all() if v.nota]} | "
                            f"código_barras={guia.codigo_barras}"
                        )
                        continue

                    erro = (r.get('erro') or '').lower()
                    if 'autorizado' in erro:
                        db.session.delete(guia)
                        db.session.commit()
                        erros_multi.append({
                            'nota_id': guia.nota_id,
                            'numnota': guia.nota.numnota if guia.nota else '?',
                            'erro': r.get('erro'),
                        })
                        continue

                    if r.get('situacao') == 'EM_PROCESSAMENTO':
                        guia.status = 'EM_PROCESSAMENTO'
                        guia.mensagem_erro = r.get('erro')
                    else:
                        guia.status = 'ERRO'
                        guia.mensagem_erro = r.get('erro')
                        if motivos_exigem_emissao_manual(r.get('motivos')):
                            guia.exige_emissao_manual = True
                            guia.mensagem_erro = mensagem_emissao_manual(
                                guia, r.get('motivos')
                            )
                    self._persistir_dados_recibo(guia, r)
                    db.session.commit()
                    erros_multi.append({
                        'nota_id': guia.nota_id,
                        'numnota': guia.nota.numnota if guia.nota else '?',
                        'erro': r.get('erro') or 'erro desconhecido',
                    })

        # ---- Agrupamento: 1º por UF, 2º por teto de guias/lote ----
        max_lote = max(1, get_int('gnre_lote_max_guias', Config.GNRE_LOTE_MAX_GUIAS))
        # Notas com valor mínimo configurado que NÃO precisam agrupar + notas
        # de UFs sem mínimo seguem o fluxo normal de lotes agrupados.
        notas_ordenadas = sorted(notas_fluxo_normal, key=lambda n: n.id)

        grupos = []  # lista de listas de NotaFiscal (cada grupo = 1 lote)
        por_uf = {}
        for nota in notas_ordenadas:
            uf = (nota.uf_destino or '').strip().upper() or '?'
            por_uf.setdefault(uf, []).append(nota)

        for uf in sorted(por_uf.keys()):
            lista_uf = por_uf[uf]
            for i in range(0, len(lista_uf), max_lote):
                grupos.append(lista_uf[i:i + max_lote])

        resultado_geral = {
            'sucesso': False,
            'quantidade': len(notas_validas),
            'emitidas': emitidas_multi,
            'lotes': len(grupos),
            'erros': list(erros_multi),
            'precisa_agrupamento_ma': False,
            'notas_abaixo_minimo_ma': notas_abaixo_minimo,
            'guias_multi': len(guias_multi),
        }

        # ---- Processar cada lote agrupado ----
        for idx_grupo, grupo in enumerate(grupos, start=1):
            uf_lote = (grupo[0].uf_destino or '').strip().upper()
            logger.info(
                f"Lote agrupado {idx_grupo}/{len(grupos)} | UF {uf_lote} | "
                f"guias={len(grupo)} | notas={[n.numnota for n in grupo]}"
            )

            # Criar as guias do lote (flush para obter id → identificadorGuia)
            guias_lote = []
            try:
                for nota in grupo:
                    if (nota.uf_destino or '').upper() in get_list('gnre_ufs_sem_gnre', Config.UFS_SEM_GNRE):
                        # UFs sem GNRE (ES/SP): PCLANC direto, fora do portal
                        principal, fecp, total = valores_gnre_para_nota(nota)
                        guia = GuiaGNRE(
                            nota_id=nota.id,
                            uf_favorecida=nota.uf_destino,
                            codigo_receita=get_str('gnre_receita_padrao', Config.GNRE_RECEITA_PADRAO),
                            valor_principal=principal,
                            valor_fecp=fecp,
                            valor_total=total,
                            data_vencimento=data_vencimento_gnre(nota),
                            status='SEM_GNRE',
                            ambiente_integracao=self.modo_service.get_ambiente()
                        )
                        db.session.add(guia)
                        db.session.flush()
                        # Não entra no lote do portal
                        continue

                    principal, fecp, total = valores_gnre_para_nota(nota)
                    guia = GuiaGNRE(
                        nota_id=nota.id,
                        uf_favorecida=nota.uf_destino,
                        codigo_receita=get_str('gnre_receita_padrao', Config.GNRE_RECEITA_PADRAO),
                        valor_principal=principal,
                        valor_fecp=fecp,
                        valor_total=total,
                        data_vencimento=data_vencimento_gnre(nota),
                        status='EM_PROCESSAMENTO',
                        ambiente_integracao=self.modo_service.get_ambiente()
                    )
                    db.session.add(guia)
                    db.session.flush()
                    guias_lote.append(guia)
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                for nota in grupo:
                    resultado_geral['erros'].append({
                        'nota_id': nota.id,
                        'numnota': nota.numnota,
                        'erro': f'Erro ao criar guia: {str(e)}',
                    })
                continue

            if not guias_lote:
                continue

            # ---- Enviar lote agrupado ----
            retornos = self.gnre_service.emitir_lote_agrupado(
                guias_lote,
                autorizar_envio=autorizar_envio
            )

            # ---- Se TODOS foram bloqueados pelo guard, remove as guias ----
            if retornos and all(
                ('autorizado' in (r.get('erro') or '').lower()) for r in retornos if r
            ):
                for guia in guias_lote:
                    db.session.delete(guia)
                db.session.commit()
                for nota in grupo:
                    resultado_geral['erros'].append({
                        'nota_id': nota.id,
                        'numnota': nota.numnota,
                        'erro': 'Envio ao webservice GNRE não autorizado (guard).',
                    })
                continue

            # ---- Persistir resultado por guia ----
            retornos_por_guia = {}
            for r in retornos or []:
                if r and r.get('guia_id'):
                    retornos_por_guia[r['guia_id']] = r

            for guia in guias_lote:
                r = retornos_por_guia.get(guia.id)
                nota = guia.nota

                if r is None:
                    guia.status = 'ERRO'
                    guia.mensagem_erro = 'Sem retorno do lote agrupado para esta guia.'
                    db.session.commit()
                    resultado_geral['erros'].append({
                        'nota_id': nota.id,
                        'numnota': nota.numnota,
                        'erro': guia.mensagem_erro,
                    })
                    continue

                if r.get('sucesso'):
                    guia.codigo_barras = r.get('codigo_barras')
                    guia.linha_digitavel = r.get('linha_digitavel')
                    guia.qrcode_payload = r.get('qrcode_payload')
                    guia.status = 'EMITIDA'
                    # Vencimento/valor efetivos devolvidos pela UF (ex.: TO mínimo R$ 3,00)
                    aplicar_retorno_uf(guia, r)
                    guia.data_emissao = datetime.now()
                    guia.mensagem_erro = None
                    self._persistir_dados_recibo(guia, r)
                    db.session.commit()
                    resultado_geral['emitidas'] += 1
                    logger.info(
                        f"Guia emitida (lote agrupado) | guia={guia.id} | "
                        f"nota={nota.numnota if nota else '?'} | "
                        f"código_barras={guia.codigo_barras}"
                    )
                    continue

                # Erro — persiste recibo/dados e mantém para reconsulta
                erro = (r.get('erro') or '').lower()
                if 'autorizado' in erro:
                    db.session.delete(guia)
                    db.session.commit()
                    resultado_geral['erros'].append({
                        'nota_id': nota.id,
                        'numnota': nota.numnota,
                        'erro': r.get('erro'),
                    })
                    continue

                if r.get('situacao') == 'EM_PROCESSAMENTO':
                    guia.status = 'EM_PROCESSAMENTO'
                    guia.mensagem_erro = r.get('erro')
                else:
                    guia.status = 'ERRO'
                    guia.mensagem_erro = r.get('erro')
                    if motivos_exigem_emissao_manual(r.get('motivos')):
                        guia.exige_emissao_manual = True
                        guia.mensagem_erro = mensagem_emissao_manual(
                            guia, r.get('motivos')
                        )
                self._persistir_dados_recibo(guia, r)
                db.session.commit()
                resultado_geral['erros'].append({
                    'nota_id': nota.id,
                    'numnota': nota.numnota,
                    'erro': r.get('erro') or 'erro desconhecido',
                })

            # ---- Fallback: lote rejeitado na recepção ou erro de lote (404/156) ----
            # Se o retorno indicar rejeição do LOTE INTEIRO (mensagens comuns
            # entre todas as guias e sem recibo válido), as guias do grupo são
            # reprocessadas individualmente.
            if retornos:
                tem_recibo = any(r.get('recibo') for r in retornos if r)
                rejeicao_lote = (
                    not tem_recibo
                    and len(retornos) == len(guias_lote)
                    and len({(r.get('codigo') or r.get('erro') or '') for r in retornos}) == 1
                )
                if rejeicao_lote:
                    logger.warning(
                        f"Lote agrupado {idx_grupo} rejeitado na recepção — "
                        f"fallback individual. UF {uf_lote} | guias={len(guias_lote)}"
                    )
                    guias_erro_lote = [g for g in guias_lote if g.status == 'ERRO']
                    if guias_erro_lote:
                        # Remove guias ERRO do lote rejeitado (serão recriadas)
                        for g in guias_erro_lote:
                            db.session.delete(g)
                        db.session.commit()
                        nota_ids_fallback = [g.nota_id for g in guias_erro_lote if g.nota_id]
                        # Reprocessa individualmente (novas guias com novo id)
                        self._emitir_guias_pendentes(force=True, nota_ids=nota_ids_fallback)
                        # Contabiliza as recém-emitidas
                        novas = GuiaGNRE.query.filter(
                            GuiaGNRE.nota_id.in_(nota_ids_fallback),
                            GuiaGNRE.status == 'EMITIDA'
                        ).all()
                        resultado_geral['emitidas'] += len(novas)
                        # Remove erros do fallback da lista (foram reprocessados)
                        resultado_geral['erros'] = [
                            e for e in resultado_geral['erros']
                            if e['nota_id'] not in nota_ids_fallback
                        ]

        resultado_geral['sucesso'] = resultado_geral['emitidas'] > 0
        mensagem = (
            f"{resultado_geral['emitidas']} guia(s) emitida(s) de "
            f"{resultado_geral['quantidade']} nota(s) em "
            f"{resultado_geral['lotes']} lote(s)."
        )
        if resultado_geral.get('guias_multi'):
            mensagem += (
                f" {resultado_geral['guias_multi']} guia(s) consolidada(s) "
                f"(tipoGnre=1)."
            )
        if resultado_geral['erros']:
            mensagem += f" {len(resultado_geral['erros'])} nota(s) com erro."
        resultado_geral['mensagem'] = mensagem
        logger.info(mensagem)
        return resultado_geral

    def _persistir_dados_recibo(self, guia, resultado):
        """
        Persiste no GuiaGNRE os dados do protocolo/recibo retornados pelo
        portal (recibo, data/hora, tempo estimado, situação do lote e JSON
        do resultado de processamento).

        Esse método é chamado nos fluxos de emissão, reenvio e reconsulta —
        garante que a guia sempre tenha o recibo visível para o usuário e que
        seja possível reconsultar mesmo após falhas.
        """
        recibo = resultado.get('recibo') or guia.recibo_lote
        if recibo:
            guia.recibo_lote = recibo
        if resultado.get('data_hora_recibo'):
            guia.data_hora_recibo = resultado.get('data_hora_recibo')
        if resultado.get('tempo_estimado'):
            guia.tempo_estimado_proc = resultado.get('tempo_estimado')
        if resultado.get('situacao_lote_codigo') is not None:
            guia.situacao_lote_codigo = resultado.get('situacao_lote_codigo')
        if resultado.get('situacao_lote_descricao'):
            guia.situacao_lote_descricao = resultado.get('situacao_lote_descricao')

        # Retorno BRUTO do portal (texto do envelope SOAP). É a única fonte de
        # certas falhas: em 07/11/2026 a guia 2254/RR voltou 703 com descrição
        # VAZIA e o motivo real só existia no XML do portal. Fica fora do JSON
        # abaixo para não inflar resultado_processamento.
        xml_retorno_bruto = resultado.pop('_xml_retorno', None)
        if xml_retorno_bruto:
            guia.xml_retorno = xml_retorno_bruto

        # Preservar o JSON do resultado de processamento (espelha o portal:
        # situação do lote + guias + motivos) para exibição no modal.
        resultado_json = dict(resultado)
        # Remove chaves não serializáveis (objetos SQLAlchemy etc.)
        resultado_json.pop('guias_emitidas', None)
        try:
            guia.resultado_processamento = json.dumps(
                resultado_json, ensure_ascii=False, default=str
            )
        except (TypeError, ValueError):
            pass

    def reconsultar_recibo(self, guia_id, origem='manual'):
        """
        Reconsulta o protocolo (recibo) de uma guia no portal GNRE.

        Esse é o método central usado tanto pela reconsulta MANUAL (botão na
        tela /notas) quanto pela reconsulta AUTOMÁTICA (job do scheduler).

        Args:
            guia_id: ID da guia.
            origem: 'manual' ou 'automatica'.

        Returns:
            dict estruturado:
            {
                'sucesso': bool,
                'skipped': bool,       # True se pulado (respeitou intervalo por guia)
                'status': str,         # status da guia após a reconsulta
                'guia_id': int,
                'recibo': str | None,
                'mensagem': str | None,
                'erro': str | None,
                'resultado': dict | None,  # resposta do portal (parcial)
            }

        Regras:
        - Nota da guia CANCELADA no Winthor → cancela a guia localmente e
          retorna sem consultar o portal (nunca reconsulta nem regenera);
        - Só processa guias COM recibo;
        - Respeita ``GNRE_RECONSULTA_INTERVALO_POR_GUIA_SEGUNDOS`` (tempo
          mínimo entre reconsultas da mesma guia);
        - Se ``origem='automatica'`` e a guia atingir o teto
          ``GNRE_RECONSULTA_MAX_TENTATIVAS``, a guia é CANCELADA e uma NOVA
          guia é gerada automaticamente (protocolo antigo não aprovado);
        - Situação da guia no retorno:
            0 → EMITIDA (com código de barras)
            1/2 → ERRO (rejeitada pelo portal/UF, com motivos)
            3 → ERRO comunicação (recibo mantido para nova reconsulta)
            4 → EM_PROCESSAMENTO (aguardando — recibo mantido)
        """
        guia = GuiaGNRE.query.get_or_404(guia_id)

        # Nota CANCELADA no Winthor (09/12/2026, NF 4178/BA): reconsultar
        # esta guia só pode ressuscitá-la (EMITIDA) ou, no teto de tentativas,
        # gerar guia NOVA para a mesma nota cancelada — o loop observado em
        # produção. Nota cancelada cancela a guia localmente e ponto: sem
        # consulta ao portal, sem incrementar tentativas, sem regenerar.
        # (A guia com PCLANC ativo preservada por verificar_cancelamentos
        # também cai aqui — reconciliar_pclanc é quem trata o lançamento.)
        nota_da_guia = guia.nota
        if nota_da_guia is not None and nota_da_guia.status == 'CANCELADA':
            motivo = (
                f'Nota fiscal {nota_da_guia.numnota} cancelada no Winthor — '
                f'guia cancelada localmente, sem reconsulta/regeneração.'
            )
            if guia.status not in ('CANCELADA', 'PAGA'):
                guia.status = 'CANCELADA'
                guia.motivo_cancelamento = motivo
                guia.mensagem_erro = motivo
                guia.ultima_consulta = datetime.utcnow()
                commit_retry(operacao='cancelar guia de nota cancelada na reconsulta')
            logger.warning(
                f"Reconsulta ignorada: nota {nota_da_guia.numnota} cancelada | "
                f"guia_id={guia.id} | status={guia.status}"
            )
            return {
                'sucesso': False,
                'skipped': True,
                'status': guia.status,
                'guia_id': guia.id,
                'recibo': guia.recibo_lote,
                'mensagem': motivo,
                'erro': motivo,
            }

        # Rejeição DEFINITIVA da UF (ex.: 326 — receita exige mínimo de
        # documentos no webservice): o lote voltou recusado pela regra da
        # receita e reconsultar não muda nada. A reconsulta AUTOMÁTICA para
        # aqui — sem isso a guia esgota o teto (20), é CANCELADA e o sistema
        # gera outra, que volta com o mesmo 326 (02/12/2026, NF 4029/PE: três
        # lotes para a mesma nota). A reconsulta MANUAL continua permitida.
        if getattr(guia, 'exige_emissao_manual', False) and origem == 'automatica':
            return {
                'sucesso': False,
                'skipped': True,
                'guia_id': guia.id,
                'status': guia.status,
                'recibo': guia.recibo_lote,
                'mensagem': guia.mensagem_erro,
                'erro': (
                    'Guia com rejeição definitiva da UF (emissão manual no '
                    'Portal GNRE) — reconsulta automática desligada.'
                ),
            }

        if not guia.recibo_lote:
            return {
                'sucesso': False,
                'skipped': True,
                'guia_id': guia.id,
                'status': guia.status,
                'recibo': None,
                'erro': 'Guia sem protocolo (recibo) para reconsultar.',
            }

        # Respeitar tempo mínimo entre reconsultas da MESMA guia
        intervalo = get_int(
            'gnre_reconsulta_intervalo_por_guia_segundos',
            Config.GNRE_RECONSULTA_INTERVALO_POR_GUIA_SEGUNDOS
        )
        if intervalo > 0 and guia.ultima_consulta:
            delta = datetime.utcnow() - guia.ultima_consulta
            if delta.total_seconds() < intervalo:
                return {
                    'sucesso': False,
                    'skipped': True,
                    'guia_id': guia.id,
                    'status': guia.status,
                    'recibo': guia.recibo_lote,
                    'erro': (
                        f'Reconsulta recente demais — aguarde o intervalo mínimo de '
                        f'{intervalo}s entre consultas da mesma guia.'
                    ),
                }

        # Controle de tentativas automáticas
        guia.tentativas_envio = (guia.tentativas_envio or 0) + 1
        max_tentativas = get_int(
            'gnre_reconsulta_max_tentativas',
            Config.GNRE_RECONSULTA_MAX_TENTATIVAS
        )
        # Regra ESTABELECIDA (mantida): após o teto de tentativas infrutíferas
        # (ex.: erro/indisponibilidade do portal GNRE), a guia é CANCELADA e
        # uma NOVA é gerada automaticamente (identificadorGuia único
        # numnota+novoid → recibo novo no portal).
        if origem == 'automatica' and guia.tentativas_envio >= max_tentativas:
            # Teto atingido (modo AUTOMÁTICO): por experiência empírica (nota
            # 2291/BA, 13/08/2026), após ~20 reconsultas o protocolo NÃO é
            # aprovado. O fluxo correto é CANCELAR a guia e GERAR UMA NOVA
            # (identificadorGuia único numnota+novoid → recibo novo no portal).
            #
            # SEGURANÇA/INTEGRIDADE:
            # - A guia NÃO é deletada (id monotônico - reuso causaria erro 197);
            # - O recibo_lote/resultado_processamento são MANTIDOS p/ auditoria;
            # - Campos UNIQUE (codigo_barras/linha_digitavel/qrcode_payload) são
            #   limpos para permitir a reemissão da mesma nota.
            motivo_teto = (
                f'Esgotadas {max_tentativas} reconsultas '
                f'automáticas do protocolo {guia.recibo_lote} — não aprovado. '
                f'Nova guia gerada automaticamente.'
            )
            nova_guia_id = None
            guia.status = 'CANCELADA'
            guia.motivo_cancelamento = motivo_teto
            guia.codigo_barras = None
            guia.linha_digitavel = None
            guia.qrcode_payload = None
            guia.mensagem_erro = motivo_teto
            guia.ultima_consulta = datetime.utcnow()
            db.session.commit()
            logger.warning(
                f"Teto de reconsultas automáticas atingido — cancelando e regenerando | "
                f"guia_id={guia.id} | recibo={guia.recibo_lote} | tentativas={guia.tentativas_envio}"
            )

            try:
                # Regenera automaticamente (nova guia p/ a mesma nota). Em modo
                # automático o guard de envio segue as flags autorizar_envio_*.
                if guia.nota_id:
                    self._emitir_guias_pendentes(force=True, nota_id=guia.nota_id)
                    nova_guia = (
                        GuiaGNRE.query.filter(
                            GuiaGNRE.nota_id == guia.nota_id,
                            GuiaGNRE.status != 'CANCELADA'
                        )
                        .order_by(GuiaGNRE.id.desc())
                        .first()
                    )
                    nova_guia_id = nova_guia.id if nova_guia else None
            except Exception as e:
                db.session.rollback()
                logger.error(
                    f"Erro ao regenerar guia após teto | guia_id={guia.id} | "
                    f"nota_id={guia.nota_id} | erro={str(e)}"
                )

            return {
                'sucesso': False,
                'skipped': False,
                'status': 'CANCELADA',
                'guia_id': guia.id,
                'recibo': guia.recibo_lote,
                'nova_guia_id': nova_guia_id,
                'erro': motivo_teto,
            }

        try:
            resultado = self.gnre_service.consultar_resultado_lote(guia.recibo_lote)

            if not resultado:
                guia.mensagem_erro = (
                    f'Não foi possível consultar o protocolo {guia.recibo_lote} '
                    f'(lote ainda processando ou indisponibilidade do portal).'
                )
                guia.ultima_consulta = datetime.utcnow()
                guia.ambiente_integracao = self.modo_service.get_ambiente()
                db.session.commit()
                return {
                    'sucesso': False,
                    'skipped': False,
                    'status': guia.status,
                    'guia_id': guia.id,
                    'recibo': guia.recibo_lote,
                    'erro': guia.mensagem_erro,
                }

            # Persistir dados do protocolo no GuiaGNRE (recibo, situação, JSON)
            self._persistir_dados_recibo(guia, resultado)
            guia.ultima_consulta = datetime.utcnow()
            guia.ambiente_integracao = self.modo_service.get_ambiente()

            situacao_lote = resultado.get('situacao')
            descricao_lote = resultado.get('descricao')

            guias_result = resultado.get('guias') or []
            if not guias_result:
                # Lote sem retorno de guia (situação real do lote)
                guia.situacao_lote_codigo = situacao_lote
                guia.situacao_lote_descricao = descricao_lote
                # 25/08/2026: lote ainda em PROCESSAMENTO (400/401) → guia
                # volta para EM_PROCESSAMENTO (não fica ERRO congelada) — o
                # portal pode levar HORAS para liberar (observado 25/08/2026).
                if situacao_lote in ('400', '401'):
                    guia.status = 'EM_PROCESSAMENTO'
                    guia.mensagem_erro = (
                        f'Lote ainda em processamento no portal (código '
                        f'{situacao_lote} - {descricao_lote or "sem descrição"}). '
                        f'Protocolo {guia.recibo_lote} salvo — reconsulte em alguns minutos.'
                    )
                else:
                    guia.mensagem_erro = (
                        f'Lote processado sem retorno de guia (código '
                        f'{situacao_lote or "—"} - {descricao_lote or "sem descrição"}). '
                        f'Protocolo {guia.recibo_lote} salvo — reconsulte em alguns minutos.'
                    )
                db.session.commit()
                return {
                    'sucesso': False,
                    'skipped': False,
                    'status': guia.status,
                    'guia_id': guia.id,
                    'recibo': guia.recibo_lote,
                    'mensagem': guia.mensagem_erro,
                    'resultado': resultado,
                }

            guia_result = guias_result[0]
            situacao_guia = guia_result.get('situacao_guia')

            if situacao_guia == '0':
                # Processada com sucesso → EMITIDA
                guia.codigo_barras = guia_result.get('codigo_barras')
                guia.linha_digitavel = guia_result.get('linha_digitavel')
                guia.qrcode_payload = guia_result.get('qrcode_payload')
                guia.status = 'EMITIDA'
                # Vencimento/valor efetivos devolvidos pela UF (ex.: TO mínimo R$ 3,00)
                aplicar_retorno_uf(guia, guia_result)
                guia.data_emissao = datetime.now()
                guia.mensagem_erro = None
                guia.situacao_lote_codigo = situacao_lote
                guia.situacao_lote_descricao = descricao_lote
                db.session.commit()
                logger.info(
                    f"Reconsulta: guia EMITIDA | guia_id={guia.id} | "
                    f"recibo={guia.recibo_lote} | código_barras={guia.codigo_barras}"
                )
                return {
                    'sucesso': True,
                    'skipped': False,
                    'status': 'EMITIDA',
                    'guia_id': guia.id,
                    'recibo': guia.recibo_lote,
                    'codigo_barras': guia.codigo_barras,
                    'mensagem': f'GNRE processada com sucesso! Código de barras: {guia.codigo_barras}.',
                    'resultado': resultado,
                }

            if situacao_guia == '4':
                # Aguardando processamento → EM_PROCESSAMENTO (recibo mantido)
                guia.status = 'EM_PROCESSAMENTO'
                guia.situacao_lote_codigo = situacao_lote
                guia.situacao_lote_descricao = descricao_lote
                guia.mensagem_erro = (
                    f'Guia ainda AGUARDANDO PROCESSAMENTO no portal '
                    f'(protocolo {guia.recibo_lote}). Situação do lote: '
                    f'{situacao_lote or "—"} - {descricao_lote or ""}. '
                    f'Reconsulte em alguns minutos.'
                )
                db.session.commit()
                return {
                    'sucesso': False,
                    'skipped': False,
                    'status': 'EM_PROCESSAMENTO',
                    'guia_id': guia.id,
                    'recibo': guia.recibo_lote,
                    'mensagem': guia.mensagem_erro,
                    'resultado': resultado,
                }

            if situacao_guia == '3':
                # Falha de comunicação com a UF → ERRO, mas recibo mantido.
                # Os motivos (Quadro III: 701/703/708...) dizem o que a UF
                # devolveu — antes eram descartados e a guia ficava só com
                # "Falha na comunicação com a UF" (07/11/2026, NF 3424/RR).
                motivos_uf = guia_result.get('motivos') or []
                linhas_uf = formatar_motivos(motivos_uf)
                detalhe_uf = (
                    ' Motivos: ' + ' / '.join(linhas_uf) + '.'
                    if linhas_uf else ''
                )
                guia.status = 'ERRO'
                guia.situacao_lote_codigo = situacao_lote
                guia.situacao_lote_descricao = descricao_lote
                guia.mensagem_erro = (
                    f'Falha na comunicação com a UF (protocolo {guia.recibo_lote}). '
                    f'Situação do lote: {situacao_lote or "—"} - {descricao_lote or ""}.'
                    f'{detalhe_uf} Recibo mantido — reconsulte; se o erro persistir, '
                    f'reenvie a guia (novo identificador).'
                )
                db.session.commit()
                return {
                    'sucesso': False,
                    'skipped': False,
                    'status': 'ERRO',
                    'guia_id': guia.id,
                    'recibo': guia.recibo_lote,
                    'mensagem': guia.mensagem_erro,
                    'resultado': resultado,
                }

            # Rejeitada pelo portal/UF (situações 1/2) → ERRO com motivos
            motivos = guia_result.get('motivos') or []
            linhas_motivos = []
            for m in motivos:
                cod = m.get('codigo') or ''
                campo = m.get('campo') or ''
                desc = m.get('descricao') or ''
                if cod or campo or desc:
                    partes = [f"Código: {cod}"] if cod else []
                    if campo:
                        partes.append(f"Campo: {campo}")
                    if desc:
                        partes.append(f"Descrição: {desc}")
                    linhas_motivos.append(' | '.join(partes))
            desc_motivos = '\n'.join(linhas_motivos) or f"Situação da guia: {situacao_guia}"

            guia.status = 'ERRO'
            guia.situacao_lote_codigo = situacao_lote
            guia.situacao_lote_descricao = descricao_lote
            guia.mensagem_erro = f'Guia não processada:\n{desc_motivos}'
            # Rejeição DEFINITIVA (326/303/304): a guia só se resolve emitindo
            # a GNRE Simples no Portal GNRE. Marca para sair da reconsulta
            # automática e mostra na mensagem o caminho (emitir no portal e
            # importar o PDF/TXT no bloco "Registrar guia emitida no portal").
            if motivos_exigem_emissao_manual(motivos):
                guia.exige_emissao_manual = True
                guia.mensagem_erro = mensagem_emissao_manual(guia, motivos)
            db.session.commit()
            logger.error(
                f"Reconsulta: guia rejeitada | guia_id={guia.id} | "
                f"recibo={guia.recibo_lote} | motivos={desc_motivos}"
            )
            return {
                'sucesso': False,
                'skipped': False,
                'status': 'ERRO',
                'guia_id': guia.id,
                'recibo': guia.recibo_lote,
                'mensagem': guia.mensagem_erro,
                'motivos': motivos,
                'resultado': resultado,
            }

        except Exception as e:
            db.session.rollback()
            guia.mensagem_erro = str(e)
            guia.ultima_consulta = datetime.utcnow()
            db.session.commit()
            logger.error(f"Erro ao reconsultar guia {guia.id}: {str(e)}")
            return {
                'sucesso': False,
                'skipped': False,
                'status': guia.status,
                'guia_id': guia.id,
                'recibo': guia.recibo_lote,
                'erro': str(e),
            }

    def reconciliar_pclanc(self):
        """
        Reconcilia o PCLANC das notas integradas (17/08/2026).

        Executado nos fluxos MANUAL e AUTOMÁTICO (logo após a verificação de
        cancelamentos) — não se limita ao período selecionado na integração.

        Regras:
        - NOTAS CANCELADAS no Winthor (DTCANCEL NOT NULL):
            * Se PCLANC.DTPAG IS NULL (não paga) → DELETE no PCLANC
              (exclusivo p/ canceladas, com TRAVA de 1 linha)
              + LancamentoWinthor local → CANCELADO.
            * Se DTPAG preenchido → NÃO exclui (já paga); marca PAGO.
            * Se >1 linha no PCLANC → NÃO exclui; orienta exclusão manual no ERP.
        - NOTAS ATIVAS com lançamento local:
            * Se PCLANC.DTPAG preenchido → LancamentoWinthor status='PAGO'
              + GuiaGNRE status='PAGA' (badge "Paga" na coluna GNRE).

        ATENÇÃO (regra do .clinerules esclarecida em 17/08/2026): a IA NÃO
        escreve no Oracle por conta própria, mas a INTEGRAÇÃO manual/automática
        PODE. Por isso este orquestrador chama a exclusão com
        ``autorizar_escrita=True``.

        Returns:
            dict: {
                'excluidos': [{'numnota', 'recnum'}],
                'pagos': [{'numnota', 'recnum'}],
                'pendentes_manual': [{'numnota', 'recnum', 'mensagem'}],
            }
        """
        from app.models.nota_fiscal import NotaFiscal

        resumo = {
            'excluidos': [],
            'pagos': [],
            'pendentes_manual': [],
        }

        if not self.lancamento_service.conectar():
            logger.error("Falha ao conectar no Oracle para reconciliar PCLANC")
            raise RuntimeError("Falha ao conectar no Oracle para reconciliar PCLANC")

        try:
            # ---- 1) Notas CANCELADAS com lançamento PCLANC registrado ----
            # 17/08/2026: ignora lançamentos já CANCELADOS (excluídos/estornados)
            # para não processar repetidamente a mesma nota (ex.: 2272).
            notas_canceladas = (
                NotaFiscal.query.filter(NotaFiscal.status == 'CANCELADA')
                .join(LancamentoWinthor, LancamentoWinthor.guia_id == GuiaGNRE.id)
                .join(GuiaGNRE, GuiaGNRE.nota_id == NotaFiscal.id)
                .filter(LancamentoWinthor.status != 'CANCELADO')
                .all()
            )

            autorizar_escrita_excluir = self._escrita_pclanc_autorizada()

            for nota in notas_canceladas:
                try:
                    resultado = self.lancamento_service.excluir_lancamento_nao_pago(
                        nota,
                        autorizar_escrita=autorizar_escrita_excluir
                    )
                    acao = resultado.get('acao', 'SEM_LANCAMENTO')
                    item = {
                        'numnota': nota.numnota,
                        'recnum': resultado.get('recnum'),
                        'mensagem': resultado.get('mensagem', ''),
                    }
                    if acao == 'EXCLUIDO':
                        resumo['excluidos'].append(item)
                    elif acao == 'PAGO':
                        resumo['pagos'].append(item)
                    elif acao == 'MANUAL':
                        resumo['pendentes_manual'].append(item)
                    # Fecha a transação local A CADA nota: o lock de escrita do
                    # SQLite fica limitado a um round-trip do Oracle em vez de
                    # permanecer aberto durante toda a reconciliação (era o que
                    # travava o backup e o lançamento local das outras threads).
                    commit_retry(operacao='reconciliar o lançamento da nota cancelada')
                except Exception as e:
                    logger.error(
                        f"Erro ao reconciliar PCLANC da nota cancelada "
                        f"{nota.numnota}: {str(e)}"
                    )
                    resumo['pendentes_manual'].append({
                        'numnota': nota.numnota,
                        'recnum': None,
                        'mensagem': f'Erro: {str(e)}',
                    })

            # ---- 2) Notas ATIVAS com lançamento PCLANC (marca PAGO se DTPAG) ----
            # 17/08/2026: ignora lançamentos já CANCELADOS (excluídos/estornados).
            notas_ativas = (
                NotaFiscal.query.filter(NotaFiscal.status == 'ATIVA')
                .join(LancamentoWinthor, LancamentoWinthor.guia_id == GuiaGNRE.id)
                .join(GuiaGNRE, GuiaGNRE.nota_id == NotaFiscal.id)
                .filter(LancamentoWinthor.status != 'CANCELADO')
                .all()
            )

            for nota in notas_ativas:
                try:
                    resultado = self.lancamento_service.sincronizar_status_pagamento_pclanc(
                        nota,
                        autorizar_escrita=False
                    )
                    if resultado.get('status') == 'PAGO':
                        resumo['pagos'].append({
                            'numnota': nota.numnota,
                            'recnum': resultado.get('recnum'),
                            'mensagem': 'PCLANC.DTPAG preenchido — marcado PAGO.',
                        })
                    # Libera o lock local a cada nota (ver comentário acima).
                    commit_retry(operacao='sincronizar o pagamento da nota')
                except Exception as e:
                    logger.error(
                        f"Erro ao sincronizar status PCLANC da nota ativa "
                        f"{nota.numnota}: {str(e)}"
                    )

            logger.info(
                f"Reconciliação PCLANC concluída | excluídos="
                f"{len(resumo['excluidos'])} | pagos={len(resumo['pagos'])} | "
                f"pendentes_manual={len(resumo['pendentes_manual'])}"
            )
            return resumo

        finally:
            self.lancamento_service.fechar()

    def _gerar_lancamentos_pendentes(self, force=False):
        """Gera lançamentos no PCLANC para guias emitidas (e SEM_GNRE)"""
        # 17/08/2026: lançamentos CANCELADOS (excluídos/estornados) NÃO
        # bloqueiam nova emissão — apenas lançamentos ATIVOS (ABERTO/PAGO).
        #
        # 25/08/2026 (PCLANC individual): guia consolidada (tipoGnre=1) gera UM
        # lançamento POR nota vinculada. A guia só é considerada "sem
        # lançamento pendente" quando TODAS as notas têm lançamento ativo —
        # falha parcial (1 de N) é retomada na próxima execução.
        guias_candidatas = GuiaGNRE.query.filter(
            GuiaGNRE.status.in_(['EMITIDA', 'SEM_GNRE'])
        ).all()

        guias_sem_lancamento = [
            g for g in guias_candidatas
            if self._guia_necessita_lancamento(g)
        ]

        lancamentos_gerados = []

        # Fase 14 (opção A): a escrita no PCLANC é autorizada automaticamente
        # APENAS em AUTOMATICO_PRODUCAO. Em homologação/manual o guard bloqueia
        # (escrita só pelo botão "Lançar no PCLANC").
        autorizar_escrita = self._escrita_pclanc_autorizada()

        # ------------------------------------------------------------------
        # CORREÇÃO (18/08/2026): o fluxo automático NÃO abria a conexão Oracle
        # antes de inserir/verificar lançamento — o `inserir_lancamento_difal`
        # usa `self.connection`, que estava `None` → falha silenciosa (nenhum
        # registro local criado, botão "Lançar" continuava). As rotas MANUAIS
        # (/guias/pclanc-lancar e /guias/pclanc-lancar-lote) chamam
        # `conectar()`/`fechar()` — o automático precisa do mesmo.
        # ------------------------------------------------------------------
        # CORREÇÃO (28/08/2026): o bloco abaixo estava INDENTADO por engano
        # dentro de `_guia_necessita_lancamento`, após o `return`, virava
        # código morto — por isso o lançamento automático no PCLANC nunca era
        # gerado em AUTOMATICO_PRODUCAO. Movido para o corpo deste método.
        if not self.lancamento_service.conectar():
            logger.error("Falha ao conectar no Oracle para gerar lançamentos PCLANC")
            return lancamentos_gerados

        try:
            for guia in guias_sem_lancamento:
                try:
                    recnum = self.lancamento_service.inserir_lancamento_difal(
                        guia,
                        autorizar_escrita=autorizar_escrita
                    )
                    lancamentos_gerados.append(recnum)
                    print(f"  Lancamento RECNUM={recnum} para guia {guia.codigo_barras}")
                    logger.info(f"Lançamento RECNUM={recnum} gerado para guia {guia.codigo_barras}")
                    # Fecha a transação local a cada guia: o lock de escrita do
                    # SQLite não fica retido durante as chamadas Oracle das
                    # guias seguintes (evita "database is locked" no mirror
                    # local e durante o backup automático).
                    commit_retry(operacao='gravar o lançamento gerado no espelho local')
                except Exception as e:
                    print(f"  Erro ao gerar lancamento: {str(e)}")
                    logger.error(f"Erro ao gerar lançamento para guia {guia.codigo_barras}: {str(e)}")
        finally:
            self.lancamento_service.fechar()

        return lancamentos_gerados

    @staticmethod
    def _guia_necessita_lancamento(g):
        """True se a guia precisa de lançamento PCLANC (individual por nota).

        - Guia SIMPLES: precisa se NÃO há lançamento ativo.
        - Guia CONSOLIDADA (tipoGnre=1): precisa se ALGUMA nota vinculada ainda
          não tem lançamento ativo (PCLANC individual por nota — 25/08/2026).
        """
        ativos = g.lancamentos.filter(
            LancamentoWinthor.status != 'CANCELADO'
        ).all()
        if not getattr(g, 'is_multi', False):
            # Guia simples: 1 lançamento ativo basta
            return len(ativos) == 0
        # Guia consolidada: TODAS as notas precisam de lançamento individual
        notas = g.notas_vinculadas()
        lancadas = {l.nota_id for l in ativos if l.nota_id}
        return any(n.id not in lancadas for n in notas)

    def _get_filiais_configuradas(self):
        """
        Retorna as filiais usadas na integração.

        A regra (e a precedência) vive em
        ``FiliaisService.get_filiais_ativas()``: seleção salva na tela ->
        ``[filiais] codigos`` do config.toml -> todas as filiais do ERP.
        """
        from app.services.filiais_service import FiliaisService
        return FiliaisService.get_filiais_ativas()

    def _criar_guia_multi_documentos(self, notas, uf, receita):
        """
        Cria uma guia multi-documentos (tipoGnre=1) para um grupo de notas.

        Args:
            notas: lista de NotaFiscal (mesma filial + receita + período)
            uf: UF favorecida (ex.: 'MA')
            receita: código da receita (ex.: '100102')

        Returns:
            GuiaGNRE criada (com is_multi=True e vínculos N:N), ou None se erro.
        """
        from app.services.config_uf_gnre import obter_valor_minimo_guia
        from app.models.guia_gnre import GuiaNotaVinculo

        if not notas:
            return None

        # Validar valor mínimo
        valor_minimo = obter_valor_minimo_guia(uf, receita)
        if not valor_minimo:
            logger.warning(f"UF {uf} não tem valor mínimo configurado para guia multi-documentos")
            return None

        # Calcular valor total
        valor_total = 0
        for nota in notas:
            _, _, total = valores_gnre_para_nota(nota)
            valor_total += float(total or 0)

        if valor_total < valor_minimo:
            logger.warning(
                f"Valor total das notas (R$ {valor_total:.2f}) abaixo do mínimo "
                f"da UF {uf} (R$ {valor_minimo:.2f})"
            )
            return None

        # Nota âncora = maior numnota
        nota_ancora = max(notas, key=lambda n: n.numnota or 0)

        # Valores TOTAIS do grupo (principal/FECP somados de todas as notas) —
        # a guia consolidada exibe a soma; o XML usa os valores individuais
        # por item (valores_gnre_para_nota), mas guia.valor_principal/
        # valor_fecp/valor_total refletem o total do grupo (impressão/PCLANC).
        principal_total = 0.0
        fecp_total = 0.0
        for nota in notas:
            p, f, _ = valores_gnre_para_nota(nota)
            principal_total += float(p or 0)
            fecp_total += float(f or 0)

        # Criar guia
        guia = GuiaGNRE(
            nota_id=nota_ancora.id,
            uf_favorecida=uf,
            codigo_receita=receita,
            valor_principal=principal_total,
            valor_fecp=fecp_total,
            valor_total=valor_total,
            data_vencimento=data_vencimento_gnre(nota_ancora),
            status='EM_PROCESSAMENTO',
            ambiente_integracao=self.modo_service.get_ambiente(),
            is_multi=True
        )
        db.session.add(guia)
        db.session.flush()

        # Criar vínculos N:N
        for nota in notas:
            vinculo = GuiaNotaVinculo(
                guia_id=guia.id,
                nota_id=nota.id
            )
            db.session.add(vinculo)

        logger.info(
            f"Guia multi-documentos criada | guia={guia.id} | "
            f"notas={[n.numnota for n in notas]} | valor_total=R$ {valor_total:.2f}"
        )

        return guia

    def _nota_em_guia_multi_ativa(self, nota):
        """
        Verifica se a nota é (não-âncora) de uma guia multi-documentos ativa.

        Notas não-âncora NÃO possuem ``GuiaGNRE`` própria (o vínculo é N:N em
        ``guias_notas_vinculos``), então não podem ser reintegradas nem
        re-selecionadas — a guia consolidada (is_multi) já cobre a nota.
        """
        from app.models.guia_gnre import GuiaNotaVinculo
        if nota is None:
            return False
        vinculo = GuiaNotaVinculo.query.filter(
            GuiaNotaVinculo.nota_id == nota.id
        ).join(GuiaGNRE, GuiaGNRE.id == GuiaNotaVinculo.guia_id).filter(
            GuiaGNRE.status != 'CANCELADA'
        ).first()
        if not vinculo:
            return False
        # A âncora (guia.nota_id == nota.id) TEM guia própria — não é "não-âncora"
        return vinculo.guia.nota_id != nota.id

    def _nota_tem_guia_ativa(self, nota):
        """True se a nota possui alguma GuiaGNRE não CANCELADA (qualquer status)."""
        if nota is None:
            return False
        return GuiaGNRE.query.filter(
            GuiaGNRE.nota_id == nota.id,
            GuiaGNRE.status != 'CANCELADA'
        ).first() is not None