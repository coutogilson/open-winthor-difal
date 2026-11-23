"""Serviço de agendamento usando APScheduler."""
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from datetime import datetime
import atexit
import pytz

from app.models.guia_gnre import GuiaGNRE
from app.services.modo_operacao import GerenciadorModo
from app.services.winthor_sync import WinthorSyncService
from app.services.gnre_service import GNREService
from app.services.config_runtime import get_int
from app.services.gnre_integracao_service import GNREIntegracaoService
from app.services import backup_service
from config.config import Config

# Instância única do scheduler (acessada pelas rotas e pelo iniciar_sistema)
_scheduler_instance = None


def get_scheduler():
    """Retorna a instância global do SchedulerService (se existir)."""
    return _scheduler_instance


def guias_com_protocolo_pendente():
    """Guias com recibo que ainda podem mudar de situação no portal.

    Fonte única do filtro da reconsulta automática (usada pelo job e pelos
    testes). Ficam FORA as guias com rejeição DEFINITIVA da UF — hoje o motivo
    326 (receita exige mínimo de documentos de origem na emissão via
    webservice; ex.: PE/100102): reconsultar não muda o resultado e, ao
    esgotar o teto, o fluxo cancelava a guia e recriava outra que voltava com
    o mesmo 326 (02/12/2026, NF 4029/PE — três lotes para a mesma nota).
    Essas guias viram "emissão manual no Portal GNRE" (ver
    ``gnre_integracao_service.motivos_exigem_emissao_manual``).

    Requer app context.
    """
    return GuiaGNRE.query.filter(
        GuiaGNRE.recibo_lote.isnot(None),
        GuiaGNRE.recibo_lote != '',
        GuiaGNRE.status.in_(['EM_PROCESSAMENTO', 'ERRO']),
        # ``~...is_(True)`` inclui NULL de bancos antigos em vez de excluir.
        ~GuiaGNRE.exige_emissao_manual.is_(True),
    ).order_by(
        GuiaGNRE.ultima_consulta.asc().nullsfirst()
    ).limit(50).all()


class SchedulerService:
    """
    Serviço de agendamento usando APScheduler

    SEGURANÇA: A emissão de guias via webservice requer autorização explícita.
    O GNREService.emitir_gnre_individual possui guard de segurança
    (autorizar_envio=False por padrão) - jobs NÃO enviam sem autorização.
    """

    def __init__(self, app=None):
        global _scheduler_instance
        self.scheduler = BackgroundScheduler(timezone=pytz.timezone(Config.TIMEZONE))
        self.winthor_service = WinthorSyncService()
        self.modo_service = GerenciadorModo()
        self.gnre_service = GNREService(ambiente=self.modo_service.get_ambiente())
        _scheduler_instance = self

        if app:
            self.init_app(app)

    def init_app(self, app):
        """Inicializa com Flask app"""
        self.app = app

        # Configurar jobs e backup dentro de um app context (necessário
        # porque configurar_jobs usa get_int/ConfiguracaoSistema -> banco).
        with app.app_context():
            self.configurar_jobs()

            # Registrar backup automático (se habilitado nas configurações)
            self.agendar_backup()

        # Iniciar scheduler
        self.scheduler.start()

        # Registrar cleanup
        def _shutdown():
            try:
                if self.scheduler.running:
                    self.scheduler.shutdown()
            except Exception:
                pass
        atexit.register(_shutdown)

    def configurar_jobs(self):
        """Configura todos os jobs agendados"""

        # ------------------------------------------------------------------
        # Job 1: Integração automática RECORRENTE (fluxo completo).
        # ---------------------------------------------------------------
        # A cada `integracao_intervalo_minutos` (padrão 5 min, configurável em
        # /configuracao/parametros com fallback em [scheduler] do config.toml),
        # executa o fluxo COMPLETO via GNREIntegracaoService.processar_dia_atual:
        #   verificar cancelamentos -> reconciliar PCLANC -> sincronizar notas
        #   -> emitir guias GNRE -> gerar lançamentos PCLANC.
        #
        # Este job preserva as regras de integração manuais (que continuam
        # sendo acionadas pelo painel /integracao e botões /notas) — o
        # processar_dia_atual já respeita o modo de operação:
        #   AUTOMATICO_PRODUCAO    -> emissão GNRE + escrita PCLANC autorizadas.
        #   AUTOMATICO_HOMOLOGACAO -> emissão GNRE (homologação), escrita PCLANC bloqueada.
        #   MANUAL_*               -> scheduler não emite e não escreve (guards ativos).
        #
        # A reconsulta de protocolos GNRE tem regra própria (job separado com
        # GNRE_RECONSULTA_* — 30s) e NÃO usa este intervalo.
        # ------------------------------------------------------------------
        integracao_min = max(
            1,
            get_int(
                'integracao_intervalo_minutos',
                Config.INTEGRACAO_INTERVALO_MINUTOS
            )
        )
        self.scheduler.add_job(
            func=self.job_integracao_automatica,
            trigger=IntervalTrigger(minutes=integracao_min),
            id='integracao_automatica',
            name='Integração Automática (fluxo completo)',
            replace_existing=True,
            coalesce=True,
            misfire_grace_time=300,
            max_instances=1,
        )
        print(
            f"Integração automática RECORRENTE | intervalo={integracao_min} min | "
            f"fluxo completo (sync -> GNRE -> PCLANC -> pagamentos)"
        )

        # Job 2: Reconsulta automática de guias com recibo (EM_PROCESSAMENTO/ERRO)
        # --------
        # (Comentário original preservado)
        # A reconsulta consulta o protocolo (GnreResultadoLote) — NÃO envia
        # novo lote, portanto NÃO viola o guard de segurança de emissão.
        #
        # Intervalo em SEGUNDOS (config gnre.reconsulta_intervalo_segundos).
        # Motivo (13/08/2026): a SEFAZ-BA retorna falha de comunicação (situação
        # 3 / lote 404) e pede nova consulta em ~30s. O job respeita também o
        # intervalo mínimo por guia (reconsulta_intervalo_por_guia_segundos),
        # controlado dentro de reconsultar_recibo.
        # -------------------------------------------------------------------
        if Config.GNRE_RECONSULTA_AUTOMATICA:
            self.scheduler.add_job(
                func=self.job_reconsultar_guias_pendentes,
                trigger=IntervalTrigger(
                    seconds=Config.GNRE_RECONSULTA_INTERVALO_SEGUNDOS
                ),
                id='reconsultar_guias',
                name='Reconsulta de Protocolos GNRE',
                replace_existing=True
            )
            print(
                f"Reconsulta automática HABILITADA | intervalo="
                f"{Config.GNRE_RECONSULTA_INTERVALO_SEGUNDOS}s | "
                f"teto={Config.GNRE_RECONSULTA_MAX_TENTATIVAS} tentativas | "
                f"intervalo_por_guia={Config.GNRE_RECONSULTA_INTERVALO_POR_GUIA_SEGUNDOS}s"
            )
        else:
            print("Reconsulta automática DESABILITADA (reconsulta manual disponível em /notas)")

        print("Jobs agendados configurados com sucesso")
        self.listar_jobs()

    def job_integracao_automatica(self):
        """Job recorrente de integração automática (fluxo completo).

        Executa o MESMO fluxo orquestrado usado no painel de integração
        (GNREIntegracaoService.processar_dia_atual), sem duplicar regra.

        Esse método respeita o modo de operação internamente (o
        ``processar_dia_atual`` só executa a emissão/lançamento quando o modo
        for AUTOMATICO). Em modo MANUAL este job não emite nem escreve.

        Retorna o dict de resultado de ``processar_dia_atual`` (para exibição
        no painel /integracao ao acionar o botão "Processar Automaticamente").
        """
        resultado = {'executado': False, 'erro': 'Scheduler sem app context.'}
        with self.app.app_context():
            print(f"\n{'='*50}")
            print(f"[{datetime.now()}] Integração automática (fluxo completo)...")
            try:
                from app.services.gnre_integracao_service import GNREIntegracaoService
                integracao = GNREIntegracaoService()
                resultado = integracao.processar_dia_atual(force=True)
                if resultado.get('executado'):
                    print(
                        f"  Notas: {resultado.get('notas_processadas')} | "
                        f"Guias: {resultado.get('guias_emitidas')} | "
                        f"Lançamentos: {resultado.get('lancamentos_gerados')}"
                    )
                else:
                    # ``ocupado`` = outro fluxo completo já está rodando
                    # (botão manual / outra execução automática). O fluxo
                    # concorrente disputaria o lock do SQLite — a rodada é
                    # simplesmente ignorada e repetida no próximo intervalo.
                    print(f"  (não executado): {resultado.get('motivo') or resultado.get('erro')}")
            except Exception as e:
                print(f"Erro na integração automática: {str(e)}")
                import traceback
                traceback.print_exc()
                resultado = {'executado': False, 'erro': str(e)}

        return resultado

    def job_reconsultar_guias_pendentes(self):
        """
        Job de reconsulta automática de guias com protocolo (recibo).

        Consulta no portal GNRE o resultado dos lotes já enviados cujas
        guias estão em ``EM_PROCESSAMENTO`` ou ``ERRO`` com recibo salvo.
        NÃO envia novos lotes — respeita o guard de segurança de emissão.

        Regras (parametrizadas em config.toml [gnre]):
        - Só executa em modo AUTOMATICO;
        - Respeita ``GNRE_RECONSULTA_INTERVALO_POR_GUIA_SEGUNDOS`` (mínimo
          entre reconsultas da mesma guia — controlado dentro de
          ``reconsultar_recibo``);
        - Respeita ``GNRE_RECONSULTA_MAX_TENTATIVAS`` (teto por guia — após
          atingir, a guia vai para ERRO com mensagem de reconsulta manual).
        """
        with self.app.app_context():
            print(f"\n{'='*50}")
            print(f"[{datetime.now()}] Reconsultando protocolos GNRE pendentes...")

            # SEGURANÇA: apenas em modo AUTOMATICO
            if not self.modo_service.is_automatico():
                print("Modo não é AUTOMATICO - reconsulta automática bloqueada")
                return

            try:
                from app.services.gnre_integracao_service import GNREIntegracaoService

                # Guias com recibo em estado pendente (aguardando processamento
                # ou erro de comunicação/consulta — recibo mantido para reconsulta).
                # O filtro é a fonte única em ``guias_com_protocolo_pendente``
                # (deixa de fora as guias com rejeição definitiva da UF).
                guias_pendentes = guias_com_protocolo_pendente()

                if not guias_pendentes:
                    print("Nenhuma guia com protocolo pendente para reconsultar")
                    return

                print(f"{len(guias_pendentes)} guia(s) com protocolo para reconsultar")

                integracao = GNREIntegracaoService()
                reconsultadas = 0
                emitidas = 0

                for guia in guias_pendentes:
                    try:
                        resultado = integracao.reconsultar_recibo(
                            guia.id,
                            origem='automatica'
                        )
                        if resultado.get('skipped'):
                            continue
                        reconsultadas += 1
                        if resultado.get('sucesso'):
                            emitidas += 1
                            print(
                                f"  Guia {guia.id} agora EMITIDA: "
                                f"{resultado.get('codigo_barras')}"
                            )
                        else:
                            print(
                                f"  Guia {guia.id} status={resultado.get('status')}: "
                                f"{(resultado.get('mensagem') or resultado.get('erro') or '')[:120]}"
                            )
                    except Exception as e:
                        print(f"  Erro ao reconsultar guia {guia.id}: {str(e)}")

                print(
                    f"Reconsulta concluída: {reconsultadas} consultadas | "
                    f"{emitidas} agora EMITIDAS"
                )

            except Exception as e:
                print(f"Erro na reconsulta: {str(e)}")

    # ------------------------------------------------------------------
    # Backup automático (SQLite)
    # ------------------------------------------------------------------
    def agendar_backup(self):
        """Registra/atualiza o job de backup automático conforme a configuração.

        Lê as configurações persistidas em ``configuracoes_sistema`` via
        ``backup_service.obter_configuracao()``. Se desabilitado, remove o job.
        """
        # obter_configuracao() usa modelos SQLAlchemy (requer app context)
        if self.app:
            with self.app.app_context():
                cfg = backup_service.obter_configuracao()
        else:
            cfg = backup_service.obter_configuracao()

        try:
            if self.scheduler.get_job('backup_automatico'):
                self.scheduler.remove_job('backup_automatico')
        except Exception:
            pass

        if not cfg.get('habilitado'):
            print("Backup automático DESABILITADO")
            return

        periodicidade = cfg.get('periodicidade', 'diario')
        hora = cfg.get('hora', '23:00')
        try:
            hora_int, min_int = (int(x) for x in hora.split(':'))
        except (ValueError, AttributeError):
            hora_int, min_int = 23, 0

        if periodicidade == 'hora':
            trigger = IntervalTrigger(minutes=60)
            nome = 'Backup Automático (a cada 1 hora)'
        elif periodicidade == 'semanal':
            dia = cfg.get('dia_semana', 0)
            trigger = CronTrigger(day_of_week=dia, hour=hora_int, minute=min_int)
            nome = f'Backup Automático (semanal, dia {dia}, {hora})'
        elif periodicidade == 'mensal':
            dia_mes = cfg.get('dia_mes', 1)
            trigger = CronTrigger(day=dia_mes, hour=hora_int, minute=min_int)
            nome = f'Backup Automático (mensal, dia {dia_mes}, {hora})'
        else:  # diario
            trigger = CronTrigger(hour=hora_int, minute=min_int)
            nome = f'Backup Automático (diário, {hora})'

        self.scheduler.add_job(
            func=self.job_backup,
            trigger=trigger,
            id='backup_automatico',
            name=nome,
            replace_existing=True,
            misfire_grace_time=3600,
            coalesce=True
        )
        print(f"Backup automático AGENDADO: {nome}")

    def job_backup(self):
        """Executa o backup automático do banco SQLite (consolida WAL)."""
        from app.services.logger_setup import get_logger
        log = get_logger('backup', arquivo='app')

        with self.app.app_context():
            print(f"\n[Backup] Iniciando backup automático do banco...")
            try:
                resultado = backup_service.executar_backup_seguro()
                if resultado.get('sucesso'):
                    mensagem = (
                        f"[Backup] OK: {resultado.get('arquivo')} "
                        f"({resultado.get('tamanho_formatado') or resultado.get('tamanho_bytes', 0)}) "
                        f"em {resultado.get('duracao_segundos', 0)}s"
                    )
                    print(mensagem)
                    log.info(mensagem)
                elif resultado.get('ocupado'):
                    print(f"[Backup] IGNORADO: {resultado.get('erro')}")
                    log.warning(f"Backup automático ignorado: {resultado.get('erro')}")
                else:
                    print(f"[Backup] ERRO: {resultado.get('erro')}")
                    log.error(f"Backup automático falhou: {resultado.get('erro')}")
            except Exception as e:
                print(f"[Backup] ERRO inesperado: {str(e)}")
                log.error(f"Backup automático falhou (exceção): {str(e)}")

    def pausar(self):
        """Pausa o scheduler (usado durante a restauração do banco)."""
        try:
            if self.scheduler.running:
                self.scheduler.pause()
                return True
        except Exception:
            pass
        return False

    def retomar(self):
        """Retoma o scheduler (após restauração do banco)."""
        try:
            if self.scheduler.running:
                self.scheduler.resume()
                return True
        except Exception:
            pass
        return False

    def listar_jobs(self):
        """Lista todos os jobs configurados"""
        jobs = self.scheduler.get_jobs()
        print("\nJobs Agendados:")
        for job in jobs:
            proxima = getattr(job, 'next_run_time', None)
            print(f"  - {job.name} (ID: {job.id})")
            print(f"    Próxima execução: {proxima}")

    def executar_job_manual(self, job_id):
        """Executa um job manualmente"""
        try:
            job = self.scheduler.get_job(job_id)
            if job:
                job.func()
                return True, f"Job {job_id} executado com sucesso"
            return False, f"Job {job_id} não encontrado"
        except Exception as e:
            return False, str(e)